"""Small, durable persistence primitives shared by application stores.

State is written to a private temporary file in the destination directory,
flushed, and atomically replaced.  A failed serialization or replace leaves
the previous destination untouched and removes the temporary file.
"""

from __future__ import annotations

import copy
import hashlib
import os
import tempfile
import time
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from pathlib import Path

PRIVATE_FILE_MODE = 0o600


class ConcurrentWriteError(RuntimeError):
    """A state file changed on disk since this store loaded it."""


class StateFormatError(ValueError):
    """A versioned state document is malformed or cannot be migrated."""


class UnsupportedStateFormatError(StateFormatError):
    """A state document was written by a newer or unknown schema version."""


def state_fingerprint(path: str | os.PathLike[str]) -> str | None:
    """Return a stable content hash, or None when the state file is absent."""
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return None
    return hashlib.sha256(raw).hexdigest()


def backup_state_file(
    path: str | os.PathLike[str], *, suffix: str = ".bak"
) -> Path | None:
    """Atomically preserve the previous state bytes in a private backup."""
    source = Path(path)
    try:
        raw = source.read_bytes()
    except FileNotFoundError:
        return None
    destination = source.with_name(source.name + suffix)
    atomic_write_bytes(destination, raw, prefix=f".{source.name}-backup-")
    return destination


def quarantine_state_file(
    path: str | os.PathLike[str], *, label: str = "corrupt"
) -> Path | None:
    """Move unreadable/unsupported data aside without destroying its bytes."""
    source = Path(path)
    if not source.exists():
        return None
    safe_label = "".join(ch for ch in label if ch.isalnum() or ch in "-_-") or "state"
    destination = source.with_name(f"{source.name}.{safe_label}-{time.time_ns()}")
    os.replace(source, destination)
    if os.name == "posix":
        try:
            destination.chmod(PRIVATE_FILE_MODE)
        except OSError:
            pass
    _sync_directory(source.parent)
    return destination


def migrate_state_document(
    document: object,
    current_format: int,
    migrations: Mapping[int, Callable[[dict], dict]],
    *,
    legacy_format: int = 0,
) -> tuple[dict, bool]:
    """Apply one-step migrations until ``current_format`` is reached.

    ``migrations[n]`` converts format ``n`` to ``n + 1``. Each step receives
    and returns a detached mapping; future versions are rejected rather than
    silently rewritten by an older application.
    """
    if not isinstance(document, dict):
        raise StateFormatError("state document must be an object")
    source_format = document.get("format", legacy_format)
    if type(source_format) is not int or source_format < 0:
        raise StateFormatError("state format must be a non-negative integer")
    if source_format > current_format:
        raise UnsupportedStateFormatError(
            f"state format {source_format} is newer than supported format {current_format}"
        )
    data = copy.deepcopy(document)
    version = source_format
    while version < current_format:
        migrate = migrations.get(version)
        if migrate is None:
            raise UnsupportedStateFormatError(f"no migration registered for state format {version}")
        migrated = migrate(copy.deepcopy(data))
        if not isinstance(migrated, dict):
            raise StateFormatError(f"migration from format {version} returned a non-object")
        version += 1
        migrated["format"] = version
        data = migrated
    return data, source_format != current_format


def _prepare_temp(path: Path, *, mode: int, prefix: str | None, suffix: str) -> tuple[int, Path]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_path = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=prefix or f".{path.name}-",
        suffix=suffix,
    )
    temp_path = Path(raw_path)
    if os.name == "posix":
        # Set permissions before any content is written.  mkstemp already uses
        # 0600, but an explicit mode documents and enforces each caller's
        # policy without a briefly over-permissive window.
        os.fchmod(fd, mode)
    return fd, temp_path


def _sync_directory(directory: Path) -> None:
    """Best-effort fsync of a committed rename on POSIX filesystems."""
    if os.name != "posix" or not hasattr(os, "O_DIRECTORY"):
        return
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        # Some network/synthetic filesystems do not support directory fsync;
        # the file itself was already safely flushed and replaced.
        pass
    finally:
        os.close(fd)


def _commit(temp_path: Path, path: Path) -> None:
    os.replace(temp_path, path)
    _sync_directory(path.parent)


class _StagedWrite:
    """Mutable bookkeeping for one :func:`_staged_write` block."""

    __slots__ = ("committed", "fd", "temp_path")

    def __init__(self, fd: int, temp_path: Path) -> None:
        self.fd = fd
        self.temp_path = temp_path
        self.committed = False

    def release_fd(self) -> int:
        """Hand the descriptor to a file object; we stop owning it."""
        fd, self.fd = self.fd, -1
        return fd

    def close_fd(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


@contextmanager
def _staged_write(path: Path, *, mode: int, prefix: str | None, suffix: str):
    """Yield a :class:`_StagedWrite` for a write that publishes atomically.

    The block writes into ``temp_path``; on a clean exit the caller has
    already committed it and set ``state.committed``. On any exit path the
    descriptor in ``state.fd`` is closed and an uncommitted temporary file is
    removed, so a failed or cancelled write never leaks a descriptor nor
    litters the destination directory.
    """
    state = _StagedWrite(*_prepare_temp(path, mode=mode, prefix=prefix, suffix=suffix))
    try:
        yield state
    finally:
        state.close_fd()
        if not state.committed:
            try:
                state.temp_path.unlink()
            except OSError:
                pass


def atomic_write_bytes(
    path: str | os.PathLike[str],
    data: bytes,
    *,
    mode: int = PRIVATE_FILE_MODE,
    prefix: str | None = None,
    suffix: str = ".tmp",
) -> None:
    """Atomically replace ``path`` with ``data``.

    The destination remains unchanged if writing, flushing, or replacement
    fails.  Temporary files are always cleaned up, including on cancellation
    exceptions derived directly from :class:`BaseException`.
    """
    destination = Path(path)
    with _staged_write(destination, mode=mode, prefix=prefix, suffix=suffix) as staged:
        with os.fdopen(staged.release_fd(), "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _commit(staged.temp_path, destination)
        staged.committed = True


def atomic_write_text(
    path: str | os.PathLike[str],
    text: str,
    *,
    encoding: str = "utf-8",
    mode: int = PRIVATE_FILE_MODE,
    prefix: str | None = None,
    suffix: str = ".tmp",
) -> None:
    """Encode ``text`` and atomically replace ``path``."""
    atomic_write_bytes(
        path,
        text.encode(encoding),
        mode=mode,
        prefix=prefix,
        suffix=suffix,
    )


def atomic_write_via_path(
    path: str | os.PathLike[str],
    writer: Callable[[Path], None],
    *,
    mode: int = PRIVATE_FILE_MODE,
    prefix: str | None = None,
    suffix: str = ".tmp",
) -> None:
    """Atomically write with an API that requires a filename.

    ``writer`` receives a private temporary path in the destination directory.
    This is useful for third-party serializers such as Paramiko's
    ``HostKeys.save`` that cannot write to an already-open file object.
    """
    destination = Path(path)
    with _staged_write(destination, mode=mode, prefix=prefix, suffix=suffix) as staged:
        staged.close_fd()  # the writer opens the path itself
        writer(staged.temp_path)
        # A third-party writer may have replaced the temporary file itself;
        # re-assert privacy and durability before publishing it.
        if os.name == "posix":
            staged.temp_path.chmod(mode)
        with staged.temp_path.open("rb") as handle:
            os.fsync(handle.fileno())
        _commit(staged.temp_path, destination)
        staged.committed = True
