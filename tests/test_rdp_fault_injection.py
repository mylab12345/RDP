"""Fault-injection regressions: fatal stderr markers, diagnostics, dead-widget stop."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.usefixtures("home")


class _FakeSignal:
    def disconnect(self) -> None:
        pass


class _FakeProc:
    """Minimal QProcess stand-in feeding queued stderr and recording kill()."""

    def __init__(self, stderr: bytes = b"", code: int = 0) -> None:
        from PySide6.QtCore import QProcess

        self._stderr = [stderr]
        self._code = code
        self._status = QProcess.ExitStatus.NormalExit
        self.kills = 0
        self.started = self.finished = self.errorOccurred = _FakeSignal()
        self.readyReadStandardError = self.readyReadStandardOutput = _FakeSignal()

    def readAllStandardError(self) -> bytes:
        return self._stderr.pop(0) if self._stderr else b""

    def readAllStandardOutput(self) -> bytes:
        return b""

    def state(self):
        from PySide6.QtCore import QProcess

        return QProcess.ProcessState.Running

    def kill(self) -> None:
        self.kills += 1

    def exitCode(self) -> int:
        return self._code

    def exitStatus(self):
        return self._status

    def deleteLater(self) -> None:
        pass


def _ctrl(tmp_path, qtapp, password="s3cret-pw"):
    from rdpstudio.core.events import EventBus
    from rdpstudio.core.models import Session
    from rdpstudio.core.plugin import SessionContext
    from rdpstudio.core.settings import Settings
    from rdpstudio.core.store import SessionStore
    from rdpstudio.protocols.rdp.session import RdpSessionController
    from rdpstudio.ui.prompter import HeadlessPromptProvider

    ctx = SessionContext(
        settings=Settings(),
        store=SessionStore(tmp_path / "sessions.json"),
        vault=None,
        bus=EventBus(),
        prompter=HeadlessPromptProvider(),
    )
    ctx.settings.rdp_client = "external"
    return RdpSessionController(
        Session(protocol="rdp", host="w", username="u", password=password, auto_reconnect=True),
        ctx,
        qtapp,
    )


def test_transport_failure_marker_at_startup_sets_error_and_kills(tmp_path, qtapp):
    ctrl = _ctrl(tmp_path, qtapp)
    ctrl._proc = _FakeProc(b"[ERROR][com.freerdp.core] - ERRCONNECT_CONNECT_TRANSPORT_FAILED\n")
    ctrl._on_proc_stderr()
    assert ctrl._startup_error and "ERRCONNECT_CONNECT_TRANSPORT_FAILED" in ctrl._startup_error
    assert ctrl._proc.kills >= 1


def test_logoff_by_user_is_not_auto_retried(tmp_path, qtapp):
    from rdpstudio.core.plugin import SessionState

    ctrl = _ctrl(tmp_path, qtapp)
    ctrl._proc = _FakeProc(b"[ERROR] - ERRINFO_LOGOFF_BY_USER\n", code=0)
    ctrl.set_state(SessionState.CONNECTING)
    reconnects: list = []
    ctrl.reconnectScheduled.connect(lambda *a: reconnects.append(a))
    ctrl._on_proc_finished()
    # Current code classifies logoff as security_failure -> no reconnect loop.
    assert reconnects == []
    assert ctrl.state() != SessionState.RECONNECTING
    assert "ERRINFO_LOGOFF_BY_USER" in ctrl._status.text()
    assert ctrl._proc is None  # retired by _on_proc_finished


def test_diagnostics_text_omits_password(tmp_path, qtapp):
    ctrl = _ctrl(tmp_path, qtapp, password="s3cret-pw")
    fn = getattr(ctrl, "diagnostics_text", None)
    if fn is None:
        pytest.skip("diagnostics_text not present yet")
    ctrl._proc_stderr = "connecting /p:s3cret-pw\ns3cret-pw leaked\n"
    ctrl._proc_stdout = "s3cret-pw\n"
    text = fn()
    assert "s3cret-pw" not in text
    assert "w" in text  # sanity: diagnostics still produced


class _DeadButton:
    def setEnabled(self, *_a) -> None:
        raise RuntimeError("C++ object already deleted")


def test_stop_twice_with_deleted_widget_does_not_raise(tmp_path, qtapp):
    ctrl = _ctrl(tmp_path, qtapp)
    ctrl._proc = _FakeProc()
    ctrl._btn_connect = _DeadButton()
    ctrl._btn_stop = _DeadButton()
    ctrl.stop("closed by user")  # must not propagate RuntimeError
    ctrl.stop("closed by user")  # idempotent on second call
