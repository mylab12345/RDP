"""Tests for the SFTP/SCP transfer engine: protocol dispatch, blind-SCP
fallback, cancel-aware retry and transfer-history logging.

The engine is exercised directly (no threads, no network) with stubbed SFTP
and SCP clients.
"""

from __future__ import annotations

import stat as statmod
import time
from types import SimpleNamespace

import pytest

from rdpstudio.core.retry import RetryPolicy
from rdpstudio.protocols.ssh import sftp as sftp_mod
from rdpstudio.protocols.ssh.scp import ScpError, ScpStats
from rdpstudio.protocols.ssh.sftp import SftpEngine, TransferJob, TransferState


class FakeSftp:
    """Minimal SFTP surface used by totals/classification."""

    def __init__(self, entries: dict[str, tuple[bool, int]]):
        # path -> (is_dir, size)
        self.entries = entries

    def stat(self, path: str):
        is_dir, size = self.entries[path]
        mode = statmod.S_IFDIR | 0o755 if is_dir else statmod.S_IFREG | 0o644
        return SimpleNamespace(st_mode=mode, st_size=size)

    def lstat(self, path: str):
        # The engine now walks trees with lstat() so symlinks are never
        # followed; this fake's entries are never symlinks.
        return self.stat(path)

    def listdir(self, path: str):
        prefix = path.rstrip("/") + "/"
        kids = set()
        for p in self.entries:
            if p.startswith(prefix) and "/" not in p[len(prefix):]:
                kids.add(p[len(prefix):])
        return sorted(kids)


class FakeScp:
    """Records download/upload calls and replays scripted outcomes."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.download_impl = None
        self.upload_impl = None

    def download(self, remote, local, **kw):
        self.calls.append(("download", remote, str(local), kw))
        if self.download_impl is not None:
            return self.download_impl(remote, local, **kw)
        return ScpStats(files=1, bytes=7)

    def upload(self, local, remote, **kw):
        self.calls.append(("upload", str(local), remote, kw))
        if self.upload_impl is not None:
            return self.upload_impl(local, remote, **kw)
        return ScpStats(files=1, bytes=9)


def _job(**kw) -> TransferJob:
    base = {"op_id": "op1", "direction": "download", "remote_root": "/r",
            "local_root": "/tmp/l", "sources": ["f"], "dest": "/tmp/l",
            "protocol": "scp", "session": "sess"}
    base.update(kw)
    return TransferJob(**base)


@pytest.fixture()
def engine(monkeypatch):
    eng = SftpEngine(transport_provider=lambda: object(), session_name="sess",
                     transfer_protocol="sftp")
    monkeypatch.setattr(sftp_mod, "TRANSFER_RETRY",
                        RetryPolicy(attempts=2, base_delay=0.0, max_delay=0.0, jitter=0.0))
    return eng


def _open_with(engine, fake: FakeSftp, monkeypatch):
    monkeypatch.setattr(engine, "ensure_open", lambda: setattr(engine, "_sftp", fake))


# ----------------------------------------------------------------------
# download dispatch
# ----------------------------------------------------------------------
def test_scp_download_file_not_recursive(engine, monkeypatch, tmp_path):
    _open_with(engine, FakeSftp({"/r/f.txt": (False, 10)}), monkeypatch)
    fake = FakeScp()
    monkeypatch.setattr(engine, "_scp_client", lambda: fake)
    job = _job()
    engine._download_scp(["/r/f.txt"], str(tmp_path), job)
    assert fake.calls == [("download", "/r/f.txt", str(tmp_path),
                           {"recursive": False, "progress": fake.calls[0][3]["progress"]})]
    assert fake.calls[0][3]["recursive"] is False
    assert (job.total_bytes, job.files_total, job.files_done) == (10, 1, 1)


def test_scp_download_dir_is_recursive(engine, monkeypatch, tmp_path):
    entries = {"/r/d": (True, 0), "/r/d/a": (False, 5), "/r/d/b": (False, 6)}
    _open_with(engine, FakeSftp(entries), monkeypatch)
    fake = FakeScp()
    monkeypatch.setattr(engine, "_scp_client", lambda: fake)
    engine._download_scp(["/r/d"], str(tmp_path), _job())
    assert fake.calls[0][3]["recursive"] is True


def test_scp_blind_fallback_retries_as_directory(engine, monkeypatch, tmp_path):
    def _no_sftp():
        raise OSError("subsystem request failed")

    monkeypatch.setattr(engine, "ensure_open", _no_sftp)
    fake = FakeScp()

    def _dl(remote, local, **kw):
        if not kw.get("recursive"):
            raise ScpError(f"{remote}: not a regular file")
        return ScpStats(files=2, bytes=3)

    fake.download_impl = _dl
    monkeypatch.setattr(engine, "_scp_client", lambda: fake)
    job = _job()
    engine._download_scp(["/r/d"], str(tmp_path), job)
    assert [c[3].get("recursive", False) for c in fake.calls] == [False, True]
    assert job.files_done == 2  # totals stay indeterminate (0) without SFTP
    assert (job.total_bytes, job.files_total) == (0, 0)


def test_scp_blind_fallback_does_not_mask_real_errors(engine, monkeypatch, tmp_path):
    monkeypatch.setattr(engine, "ensure_open", lambda: (_ for _ in ()).throw(OSError("down")))
    fake = FakeScp()
    fake.download_impl = lambda *a, **k: (_ for _ in ()).throw(ScpError("permission denied"))
    monkeypatch.setattr(engine, "_scp_client", lambda: fake)
    with pytest.raises(ScpError, match="permission denied"):
        engine._download_scp(["/r/f"], str(tmp_path), _job())


# ----------------------------------------------------------------------
# upload dispatch
# ----------------------------------------------------------------------
def test_scp_upload_marks_dirs_recursive(engine, monkeypatch, tmp_path):
    f = tmp_path / "f.txt"
    f.write_bytes(b"12345")
    d = tmp_path / "d"
    d.mkdir()
    (d / "g.txt").write_bytes(b"12")
    fake = FakeScp()
    monkeypatch.setattr(engine, "_scp_client", lambda: fake)
    job = _job(direction="upload", local_root=str(tmp_path), sources=["f.txt", "d"], dest="/r")
    engine._upload_scp([str(f), str(d)], "/r", job)
    flags = [c[3]["recursive"] for c in fake.calls]
    assert flags == [False, True]
    assert (job.total_bytes, job.files_total) == (7, 2)


# ----------------------------------------------------------------------
# transfer mode + retry + history
# ----------------------------------------------------------------------
def test_operation_token_can_be_reserved_and_cancelled_from_owner_thread(engine):
    engine.reserve_operation("reserved")
    token = engine._operation_events["reserved"]
    assert not token.is_set()

    engine.cancel("reserved")

    assert token.is_set()


def test_transfer_deadline_is_terminal_and_cancel_aware(engine):
    job = _job(deadline_at=time.monotonic() - 1)

    with pytest.raises(TimeoutError, match="deadline"):
        engine._cancelled(job)

    assert job.state == TransferState.TIMED_OUT
    assert job.cancelled.is_set()


def test_cancel_all_marks_active_jobs_and_cleans_owner_registry(engine):
    engine.reserve_operation("active")
    job = _job(op_id="active")
    engine._begin_job(job)

    engine.cancel_all()
    assert job.state == TransferState.CANCELLING
    assert engine._cancelled(job) is True
    engine._finish(job, False, "cancelled")

    assert job.state == TransferState.CANCELLED
    assert "active" not in engine._jobs
    assert "active" not in engine._operation_events


def test_set_transfer_mode(engine):
    assert engine.transfer_mode == "sftp"
    engine.set_transfer_mode("scp")
    assert engine.transfer_mode == "scp"
    engine.set_transfer_mode("bogus")  # ignored
    assert engine.transfer_mode == "scp"


def test_with_retry_recovers_transient(engine):
    attempts: list[int] = []

    def flaky():
        attempts.append(1)
        if len(attempts) == 1:
            raise ConnectionResetError("reset")
        return "done"

    assert engine._with_retry(_job(), flaky) == "done"
    assert len(attempts) == 2


def test_with_retry_gives_up_and_reraises(engine):
    def down():
        raise TimeoutError("still down")

    with pytest.raises(TimeoutError):
        engine._with_retry(_job(), down)


def test_with_retry_rejects_permanent_immediately(engine):
    calls: list[int] = []

    def bad():
        calls.append(1)
        raise PermissionError("denied")

    with pytest.raises(PermissionError):
        engine._with_retry(_job(), bad)
    assert len(calls) == 1


def test_with_retry_honours_cancel(engine):
    job = _job()
    job.cancelled.set()
    with pytest.raises(RuntimeError, match="cancelled"):
        engine._with_retry(job, lambda: pytest.fail("must not run"))


def test_finish_logs_success_record(engine, monkeypatch):
    seen: list = []
    monkeypatch.setattr(sftp_mod, "log_transfer", seen.append)
    done: list = []
    engine.transferDone.connect(lambda *a: done.append(a))
    job = _job(done_bytes=100, total_bytes=100, files_done=2, files_total=2)
    engine._finish(job, True, "ok")
    assert done == [("op1", True, "ok")]
    (rec,) = seen
    assert rec.protocol == "scp" and rec.direction == "download"
    assert rec.session == "sess" and rec.ok is True and rec.error == ""
    assert (rec.bytes_total, rec.files_total) == (100, 2)
    assert "/r" in rec.source and rec.destination == "/tmp/l"
    assert "op1" not in engine._jobs


def test_finish_logs_failure_with_truncated_error(engine, monkeypatch):
    seen: list = []
    monkeypatch.setattr(sftp_mod, "log_transfer", seen.append)
    job = _job(done_bytes=10, total_bytes=50, files_done=1, files_total=3)
    engine._finish(job, False, "x" * 500)
    (rec,) = seen
    assert rec.ok is False and len(rec.error) == 300
    assert (rec.bytes_total, rec.files_total) == (50, 3)


def test_slots_reject_empty_names_without_history(engine, monkeypatch):
    seen: list = []
    logged: list = []
    engine.transferDone.connect(lambda *a: seen.append(a))
    monkeypatch.setattr(sftp_mod, "log_transfer", logged.append)
    engine.download("op-e", "/r", "   ")
    engine.upload("op-e2", "/tmp", "")
    assert seen == [("op-e", False, "nothing selected"), ("op-e2", False, "nothing selected")]
    assert logged == [] and engine._jobs == {}


def test_editor_read_rejects_oversized_file_without_emitting_partial_content():
    engine = SftpEngine(transport_provider=lambda: object())

    class _Remote:
        opened = False

        def stat(self, _path):
            return SimpleNamespace(st_size=sftp_mod.MAX_EDITABLE_FILE_BYTES + 1)

        def open(self, *_args):
            self.opened = True
            raise AssertionError("oversized files must be rejected before reading")

    remote = _Remote()
    engine._sftp = remote
    failures: list[str] = []
    reads: list[tuple[str, bytes]] = []
    engine.failed.connect(failures.append)
    engine.fileRead.connect(lambda path, data: reads.append((path, data)))

    engine.read_file_content("/remote/large.txt")

    assert not remote.opened
    assert reads == []
    assert failures and "editor limit" in failures[0]


def test_editor_read_rejects_truncated_file_without_emitting_content():
    import io

    engine = SftpEngine(transport_provider=lambda: object())

    class _Remote:
        def stat(self, _path):
            return SimpleNamespace(st_size=5)

        def open(self, _path, _mode):
            return io.BytesIO(b"part")

    engine._sftp = _Remote()
    failures: list[str] = []
    reads: list[tuple[str, bytes]] = []
    engine.failed.connect(failures.append)
    engine.fileRead.connect(lambda path, data: reads.append((path, data)))

    engine.read_file_content("/remote/changing.txt")

    assert reads == []
    assert failures and "changed or was truncated" in failures[0]


def test_editor_read_rejects_file_that_grows_after_stat(monkeypatch):
    import io

    monkeypatch.setattr(sftp_mod, "MAX_EDITABLE_FILE_BYTES", 4)
    engine = SftpEngine(transport_provider=lambda: object())

    class _Remote:
        def stat(self, _path):
            return SimpleNamespace(st_size=2)

        def open(self, _path, _mode):
            return io.BytesIO(b"12345")

    engine._sftp = _Remote()
    failures: list[str] = []
    reads: list[tuple[str, bytes]] = []
    engine.failed.connect(failures.append)
    engine.fileRead.connect(lambda path, data: reads.append((path, data)))

    engine.read_file_content("/remote/growing.txt")

    assert reads == []
    assert failures and "editor limit" in failures[0]


def test_editor_read_accepts_complete_file_when_server_size_is_unknown():
    import io

    engine = SftpEngine(transport_provider=lambda: object())

    class _Remote:
        def stat(self, _path):
            return SimpleNamespace()

        def open(self, _path, _mode):
            return io.BytesIO(b"complete")

    engine._sftp = _Remote()
    failures: list[str] = []
    reads: list[tuple[str, bytes]] = []
    engine.failed.connect(failures.append)
    engine.fileRead.connect(lambda path, data: reads.append((path, data)))

    engine.read_file_content("/remote/unknown-size.txt")

    assert reads == [("/remote/unknown-size.txt", b"complete")]
    assert failures == []


class _RemoteWriteFile:
    def __init__(self, server, path: str):
        self.server = server
        self.path = path
        self.buffer = bytearray()

    def __enter__(self):
        self.server.files[self.path] = b""
        self.server.modes[self.path] = 0o600
        return self

    def write(self, data: bytes) -> None:
        if self.server.fail_write:
            self.buffer.extend(data[:2])
            self.server.files[self.path] = bytes(self.buffer)
            raise PermissionError("read-only")
        self.buffer.extend(data)

    def __exit__(self, exc_type, _exc, _tb):
        self.server.files[self.path] = bytes(self.buffer)
        return False


class _RemoteWriteServer:
    def __init__(self):
        self.files = {"/remote/config.txt": b"original"}
        self.modes = {"/remote/config.txt": 0o640}
        self.opened: list[tuple[str, str]] = []
        self.rename_calls: list[tuple[str, str]] = []
        self.fail_write = False
        self.fail_rename = False

    def lstat(self, path: str):
        if path not in self.files:
            raise FileNotFoundError(path)
        return SimpleNamespace(st_mode=statmod.S_IFREG | self.modes[path])

    def open(self, path: str, mode: str):
        self.opened.append((path, mode))
        if mode != "xb":
            raise AssertionError("editor writes must use an exclusive staging file")
        return _RemoteWriteFile(self, path)

    def chmod(self, path: str, mode: int) -> None:
        self.modes[path] = mode

    def posix_rename(self, source: str, destination: str) -> None:
        self.rename_calls.append((source, destination))
        if self.fail_rename:
            raise PermissionError("rename denied")
        self.files[destination] = self.files.pop(source)
        self.modes[destination] = self.modes.pop(source)

    def remove(self, path: str) -> None:
        self.files.pop(path, None)
        self.modes.pop(path, None)


def test_editor_write_result_is_correlated_and_atomically_replaces_file():
    engine = SftpEngine(transport_provider=lambda: object())
    written: list[tuple[str, str, bool, str]] = []
    legacy_results: list[tuple[str, bool, str]] = []
    engine.fileWriteAcknowledged.connect(lambda *args: written.append(args))
    engine.fileWritten.connect(lambda *args: legacy_results.append(args))
    remote = _RemoteWriteServer()
    engine._sftp = remote

    engine.write_file_content("/remote/config.txt", b"updated", "save-123")

    assert written == [("/remote/config.txt", "save-123", True, "File saved successfully")]
    assert legacy_results == [("/remote/config.txt", True, "File saved successfully")]
    assert remote.files == {"/remote/config.txt": b"updated"}
    assert remote.modes["/remote/config.txt"] == 0o640
    assert len(remote.rename_calls) == 1
    assert remote.rename_calls[0][1] == "/remote/config.txt"
    assert remote.opened[0][1] == "xb"


def test_editor_write_failure_preserves_original_and_correlates_request_id():
    engine = SftpEngine(transport_provider=lambda: object())
    written: list[tuple[str, str, bool, str]] = []
    engine.fileWriteAcknowledged.connect(lambda *args: written.append(args))
    remote = _RemoteWriteServer()
    remote.fail_write = True
    engine._sftp = remote

    engine.write_file_content("/remote/config.txt", b"updated", "save-fail")

    assert written == [("/remote/config.txt", "save-fail", False, "read-only")]
    assert remote.files == {"/remote/config.txt": b"original"}
    assert remote.modes == {"/remote/config.txt": 0o640}
    assert remote.rename_calls == []


def test_editor_atomic_rename_failure_preserves_original_and_cleans_temp():
    engine = SftpEngine(transport_provider=lambda: object())
    written: list[tuple[str, str, bool, str]] = []
    engine.fileWriteAcknowledged.connect(lambda *args: written.append(args))
    remote = _RemoteWriteServer()
    remote.fail_rename = True
    engine._sftp = remote

    engine.write_file_content("/remote/config.txt", b"updated", "save-rename-fail")

    assert written and written[0][:3] == ("/remote/config.txt", "save-rename-fail", False)
    assert "atomic remote replace failed" in written[0][3]
    assert remote.files == {"/remote/config.txt": b"original"}
    assert remote.modes == {"/remote/config.txt": 0o640}
    assert len(remote.rename_calls) == 1


def test_editor_write_refuses_missing_remote_target_instead_of_recreating():
    engine = SftpEngine(transport_provider=lambda: object())
    written: list[tuple[str, str, bool, str]] = []
    engine.fileWriteAcknowledged.connect(lambda *args: written.append(args))
    remote = _RemoteWriteServer()
    remote.files.clear()
    remote.modes.clear()
    engine._sftp = remote

    engine.write_file_content("/remote/config.txt", b"updated", "save-missing")

    assert written and written[0][:3] == ("/remote/config.txt", "save-missing", False)
    assert "no longer exists" in written[0][3]
    assert remote.opened == []
    assert remote.files == {}


def test_editor_write_refuses_server_without_atomic_replace_support():
    class _NoAtomicRenameServer(_RemoteWriteServer):
        posix_rename = None

    engine = SftpEngine(transport_provider=lambda: object())
    written: list[tuple[str, str, bool, str]] = []
    engine.fileWriteAcknowledged.connect(lambda *args: written.append(args))
    remote = _NoAtomicRenameServer()
    engine._sftp = remote

    engine.write_file_content("/remote/config.txt", b"updated", "save-no-atomic")

    assert written and written[0][:3] == ("/remote/config.txt", "save-no-atomic", False)
    assert "lacks atomic replace support" in written[0][3]
    assert remote.files == {"/remote/config.txt": b"original"}
    assert remote.modes == {"/remote/config.txt": 0o640}
    assert len(remote.opened) == 1 and remote.opened[0][1] == "xb"


def test_editor_write_refuses_symlink_targets():
    class _SymlinkServer(_RemoteWriteServer):
        def lstat(self, path: str):
            return SimpleNamespace(st_mode=statmod.S_IFLNK | 0o777)

    engine = SftpEngine(transport_provider=lambda: object())
    written: list[tuple[str, str, bool, str]] = []
    engine.fileWriteAcknowledged.connect(lambda *args: written.append(args))
    remote = _SymlinkServer()
    engine._sftp = remote

    engine.write_file_content("/remote/config.txt", b"updated", "save-symlink")

    assert written and written[0][:3] == ("/remote/config.txt", "save-symlink", False)
    assert "regular remote files" in written[0][3]
    assert remote.files == {"/remote/config.txt": b"original"}
    assert remote.opened == []


def test_editor_write_respects_read_only_mode_bits():
    engine = SftpEngine(transport_provider=lambda: object())
    written: list[tuple[str, str, bool, str]] = []
    engine.fileWriteAcknowledged.connect(lambda *args: written.append(args))
    remote = _RemoteWriteServer()
    remote.modes["/remote/config.txt"] = 0o444
    engine._sftp = remote

    engine.write_file_content("/remote/config.txt", b"updated", "save-read-only")

    assert written and written[0][:3] == ("/remote/config.txt", "save-read-only", False)
    assert "no write permission bits" in written[0][3]
    assert remote.files == {"/remote/config.txt": b"original"}
    assert remote.opened == []
