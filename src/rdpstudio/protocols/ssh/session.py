"""SSH session controller: owns the worker thread, terminal, tunnels, SFTP."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QThread, QTimer, Signal
from PySide6.QtWidgets import QWidget

from ...core import paths
from ...core.log import debug_ratelimited, get_logger
from ...core.models import Session
from ...core.plugin import (
    Capabilities,
    SessionContext,
    SessionController,
    SessionState,
)
from ...core.reconnect import ReconnectPolicy
from ..base_caps import capability_set
from .plugin import SshPlugin
from .worker import AuthMaterial, SshWorker

log = get_logger("ssh.session")


class SshSessionController(SessionController):
    """One SSH tab: transport + shell channel, with reconnect support."""

    transportUp = Signal()  # emitted when transport is ready (SFTP/tunnels ok)

    # cross-thread bridges to the worker (auto → queued connections)
    # write/resize now also have direct thread-safe fast paths
    _sigWrite = Signal(bytes)
    _sigResize = Signal(int, int)
    _sigStartForward = Signal(dict)
    _sigStopForward = Signal(int)
    _sigShutdown = Signal(str)

    def __init__(self, definition: Session, ctx: SessionContext, parent=None) -> None:
        super().__init__(definition, ctx, parent)
        self._policy = ReconnectPolicy.from_settings(ctx.settings)
        self._attempt = 0
        self._wanted_stop = False
        # Live forwards: listen_port -> {"kind", "label", "error"}. Started
        # automatically for every enabled definition on each (re)connect.
        self._live_ports: dict[int, dict] = {}

        # Native remote palette: do not apply workbench theme / Settings colors.
        # On Linux the factory selects the native QTermWidget/VTE-style
        # renderer, which keeps Paramiko I/O and the existing session features
        # but moves VT parsing, scrollback and painting into native code.
        from ...ui.terminal import make_terminal_view

        self.term = make_terminal_view(ctx.settings, native_colors=True)
        self.term.dataWritten.connect(self._on_terminal_input)
        self.term.sizeChanged.connect(lambda c, r: (
            None if self._layout_busy else self._worker_call("resize_pty", c, r)
        ))
        self.term.clipboardRequested.connect(self._on_osc52)

        self._thread: QThread | None = None
        self._worker: SshWorker | None = None
        self._shutdown_pending = False
        self._shutdown_reason = ""
        self._reconnect_waiting = False
        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setSingleShot(True)
        self._reconnect_timer.timeout.connect(self._do_reconnect)

        self.set_state(SessionState.CLOSED)

    # ------------------------------------------------------------------
    def capabilities(self) -> Capabilities:
        return capability_set(shell=True, sftp=True, tunnels=True)

    def widget(self) -> QWidget:
        return self.term

    def term_size(self) -> tuple[int, int]:
        return self.term.cols_rows()

    # ------------------------------------------------------------------
    def start(self) -> None:
        self._wanted_stop = False
        self._spawn_worker()
        if self._thread is not None and self._worker is not None:
            # The worker now starts its pump in a Python thread and returns
            # immediately, so the QThread event loop stays alive and queued
            # slots (forwards, shutdown) still work. Input uses a direct
            # thread-safe path for zero-latency typing.
            self._thread.started.connect(self._worker.connect_and_shell)
            self._thread.start()

    def _worker_connect(self) -> None:
        """Legacy hook — kept for tests; prefer thread.started → worker slot."""
        if self._worker is not None:
            self._worker.connect_and_shell()

    def _spawn_worker(self) -> None:
        assert self._thread is None and self._worker is None
        material = self._build_material(self.definition)
        cols, rows = self.term.cols_rows()
        self._worker = SshWorker(
            host=self.definition.host,
            port=self.definition.endpoint()[1],
            material=material,
            known_hosts_path=Path(paths.known_hosts_file()),
            host_key_policy=self.ctx.settings.host_key_policy,
            prompter=self.ctx.prompter,
            keepalive=self.definition.keepalive,
            compression=self.definition.compression,
            timeout=self.definition.timeout,
            term_size=(cols, rows),
            startup_command=self.definition.startup_command,
            x11_forwarding=self.definition.x11_forwarding,
        )
        self._worker.connected.connect(self._on_connected)
        self._worker.disconnected.connect(self._on_disconnected)
        self._worker.failed.connect(self._on_failed)
        self._worker.output.connect(self._on_worker_output)
        self._worker.stateInfo.connect(self._on_worker_state_info)
        self._worker.forwardEvent.connect(self._on_forward_event)
        # bridge signals → worker slots (queued: worker lives on its thread)
        # For typing we now call directly, but keep signals for compat.
        self._sigWrite.connect(self._worker.write_input_slot)
        self._sigResize.connect(self._worker.resize_pty_slot)
        self._sigStartForward.connect(self._worker.start_forward)
        self._sigStopForward.connect(self._worker.stop_forward)
        self._sigShutdown.connect(self._worker.shutdown)
        self._thread = QThread(self)
        self._thread.setObjectName(f"ssh-{self.definition.host}")
        # when the pump ends (any reason), let the thread's event loop exit
        self._worker.disconnected.connect(self._thread.quit)
        self._worker.failed.connect(self._thread.quit)
        self._thread.finished.connect(self._worker.deleteLater)
        self._thread.finished.connect(self._on_thread_finished)
        self._worker.moveToThread(self._thread)

    def _build_material(self, defn: Session, _seen: set[str] | None = None) -> AuthMaterial:
        password = None
        key_path = ""
        passphrase = None
        allow_agent = defn.auth == "agent"
        if defn.auth == "password":
            # plain password saved on the session (simple path, no vault),
            # falling back to a vault credential, else prompt at connect
            password = defn.password or (self._vault_secret(defn.credential_id) or None)
        elif defn.auth == "credential":
            password = self._vault_secret(defn.credential_id)
        elif defn.auth == "key":
            key_path = defn.key_path
            if defn.credential_id:  # key passphrase kept in vault
                passphrase = self._vault_secret(defn.credential_id)
        jump = None
        seen = set(_seen or ())
        if defn.id:
            if defn.id in seen:
                log.warning("jump-host cycle involving %s; ignoring further hops", defn.id)
            else:
                seen.add(defn.id)
        if defn.jump_session_id and defn.jump_session_id not in seen:
            jump_defn = self.ctx.store.get(defn.jump_session_id)
            if jump_defn is not None and jump_defn.protocol == "ssh":
                jump = self._build_material(jump_defn, seen)
            else:
                log.warning("jump session %s not found / not ssh; ignoring", defn.jump_session_id)
        elif defn.jump_session_id and defn.jump_session_id in seen:
            log.warning("jump-host cycle involving %s; ignoring further hops", defn.jump_session_id)
        return AuthMaterial(
            host=defn.host,
            port=defn.endpoint()[1],
            username=defn.username,
            password=password,
            key_path=key_path,
            key_passphrase=passphrase,
            allow_agent=allow_agent,
            forward_agent=bool(defn.agent_forwarding),
            jump=jump,
        )

    def _vault_secret(self, credential_id: str) -> str | None:
        try:
            cred = self.ctx.vault.get(credential_id)
            if cred is not None and cred.secret:
                return cred.secret
        except Exception:  # vault locked etc.
            return None
        return None

    # -- lifecycle events -------------------------------------------------
    def _is_current_worker_signal(self) -> bool:
        """Suppress queued callbacks from a worker replaced by reconnect."""
        try:
            sender = self.sender()
        except RuntimeError:  # QObject is already being torn down
            return False
        return sender is None or sender is self._worker

    def _on_worker_output(self, data: bytes) -> None:
        if self._is_current_worker_signal():
            self.term.feed(data)

    def _on_worker_state_info(self, text: str) -> None:
        if self._is_current_worker_signal():
            self.statusInfo.emit({"status_text": text})

    def _on_connected(self, info: dict) -> None:
        if not self._is_current_worker_signal():
            return
        self._attempt = 0
        self.set_state(SessionState.CONNECTED)
        self.titleChanged.emit(self.definition.display_name())
        self.statusInfo.emit({"connected": info, "status_text": ""})
        self.transportUp.emit()
        self.ctx.publish("session/connected", {"protocol": "ssh", **info})
        # Enabled forwards come up with the session (MobaXterm-style):
        # every (re)connect gets a fresh TunnelManager, so re-arm them all.
        self._live_ports = {}
        self._autostart_forwards()
        # Ensure terminal gets focus after connect — previously focus could
        # stay on the quick-connect box, making it look like typing was broken.
        QTimer.singleShot(0, lambda: self.term.setFocus())

    def _autostart_forwards(self) -> None:
        for fwd in self.definition.forwards:
            if fwd.enabled:
                try:
                    self.start_forward(fwd.to_dict())
                except Exception as exc:  # noqa: BLE001 — one bad forward must not break the tab
                    log.warning("forward autostart failed for %s: %s", fwd.label(), exc)

    def _on_forward_event(self, ev: dict) -> None:
        if not self._is_current_worker_signal():
            return
        kind = ev.get("event")
        port = ev.get("port")
        if kind in ("started", "bound") and isinstance(port, int):
            self._live_ports[port] = {
                "kind": ev.get("kind", "?"),
                "label": ev.get("label", ""),
                "error": ev.get("error", ""),
            }
        elif kind == "stopped" and isinstance(port, int):
            self._live_ports.pop(port, None)
        elif kind == "error" and isinstance(port, int) and port in self._live_ports:
            self._live_ports[port]["error"] = ev.get("error", "")
        self.statusInfo.emit({"forward": ev})

    def live_forwards(self) -> list[dict]:
        """Currently active forwards as ``{"port", "kind", "label", "error"}``."""
        return [
            {"port": port, **info}
            for port, info in sorted(self._live_ports.items())
        ]

    def _on_failed(self, message: str) -> None:
        if not self._is_current_worker_signal():
            return
        self._live_ports = {}
        self.set_state(SessionState.FAILED)
        self.statusInfo.emit({"error": message, "status_text": message})
        self._teardown_thread()
        if self.definition.auto_reconnect and not self._wanted_stop:
            self._schedule_reconnect()
        else:
            self.emit_finished_once(f"connection failed: {message}")

    def _on_disconnected(self, reason: str) -> None:
        if not self._is_current_worker_signal():
            return
        self._live_ports = {}
        if self._wanted_stop or not self.definition.auto_reconnect:
            self._teardown_thread()
            self.emit_finished_once(reason or "closed")
            return
        self.set_state(SessionState.RECONNECTING)
        self._teardown_thread()
        self._schedule_reconnect()

    def _schedule_reconnect(self) -> None:
        self._attempt += 1
        if not self._policy.should_retry(self._attempt):
            self.emit_finished_once("gave up reconnecting")
            return
        delay = self._policy.delay_for_attempt(self._attempt)
        self.reconnectScheduled.emit(self._attempt, delay)
        self.statusInfo.emit({"status_text": f"reconnecting in {delay:.1f}s (attempt {self._attempt})…"})
        self._reconnect_timer.start(int(delay * 1000))

    def _do_reconnect(self) -> None:
        if self._wanted_stop:
            return
        if self._thread is not None:
            if self._thread.isRunning():
                # A previous worker owns the transport until its thread exits.
                # Reconnect only after the finished callback releases it.
                self._reconnect_waiting = True
                return
            self._reconnect_waiting = False
            self._finalize_thread(self._thread, self._worker)
        log.info("reconnecting to %s (attempt %d)", self.definition.host, self._attempt)
        self.set_state(SessionState.RECONNECTING)
        self._spawn_worker()
        if self._thread is not None and self._worker is not None:
            self._thread.started.connect(self._worker.connect_and_shell)
            self._thread.start()

    def request_reconnect(self) -> None:
        self._attempt = 0
        self._wanted_stop = False
        if self._thread is None:
            self._do_reconnect()
        else:
            self.statusInfo.emit({"status_text": "already connecting…"})

    def stop(self, reason: str = "closed by user") -> None:
        self._wanted_stop = True
        self._reconnect_waiting = False
        self._reconnect_timer.stop()
        worker = self._worker
        if worker is not None:
            worker.request_stop()  # unblocks the pump on the worker thread
            self._sigShutdown.emit(reason)  # best-effort graceful shutdown slot
        self._teardown_thread()
        self.emit_finished_once(reason)

    def stop_blocking(self, reason: str = "closed by user") -> bool:
        """Request a graceful stop and wait for a bounded interval.

        Never force-terminate a QThread. If Paramiko is still inside a
        blocking connect or prompt after the join budget, return False and
        retain the worker/controller until ``shutdownComplete`` is emitted.
        """
        self._wanted_stop = True
        self._reconnect_waiting = False
        self._reconnect_timer.stop()
        thread, worker = self._thread, self._worker
        if worker is not None:
            worker.request_stop()
            pump = worker._pump_thread
            if pump is not None and pump.is_alive() and pump is not threading.current_thread():
                pump.join(timeout=1.0)
        if thread is None:
            self._shutdown_pending = False
            self.emit_finished_once(reason)
            self.shutdownComplete.emit()
            return True

        self._shutdown_pending = True
        self._shutdown_reason = reason
        thread.quit()
        if not thread.wait(2500):
            return False
        self._finalize_thread(thread, worker)
        return not thread.isRunning()

    def write(self, data: bytes) -> None:
        """Send user input to the remote shell (broadcast mode, snippets)."""
        if data:
            self._worker_call("write_input", data)

    def send_text(self, text: str) -> None:
        """Send text (with a trailing newline already included by callers)."""
        self.write(text.encode("utf-8"))

    # -- helpers -----------------------------------------------------------
    def _worker_call(self, method: str, *args) -> None:
        """Thread-safe dispatch to worker.

        For input and resize we call directly (no queued delay) so typing
        feels instant even under load. Forwards/shutdown still go via queued
        signals because they touch the TunnelManager which lives on the
        worker's QThread.
        """
        worker = self._worker
        if worker is None:
            return
        if method == "write_input" and args:
            try:
                worker.write_input(bytes(args[0]))
                return
            except Exception as exc:
                debug_ratelimited(log, "direct-write", "direct write failed, queuing: %s", exc)
            # fallback to queued
            self._sigWrite.emit(bytes(args[0]))
        elif method == "resize_pty" and len(args) == 2:
            try:
                worker.resize_pty(int(args[0]), int(args[1]))
                return
            except Exception as exc:
                debug_ratelimited(log, "direct-resize", "direct resize failed, queuing: %s", exc)
            self._sigResize.emit(int(args[0]), int(args[1]))
        elif method == "start_forward" and args:
            self._sigStartForward.emit(dict(args[0]))
        elif method == "stop_forward" and args:
            self._sigStopForward.emit(int(args[0]))
        elif method == "shutdown" and args:
            self._sigShutdown.emit(str(args[0]))
        elif method == "shutdown":
            self._sigShutdown.emit("")

    def _on_terminal_input(self, data: bytes) -> None:
        self._worker_call("write_input", data)

    def _on_osc52(self, text: str) -> None:
        # A remote host asking to write the local clipboard (OSC-52) is a
        # classic pastejacking vector: plant a command in the clipboard and
        # wait for the user to paste it into a shell. Honour it only when
        # the user explicitly opted in (Settings → Copy & Paste).
        if not getattr(self.ctx.settings, "allow_remote_clipboard", False):
            log.debug("ignored remote OSC-52 clipboard write (disabled in settings)")
            return
        from PySide6.QtGui import QGuiApplication

        QGuiApplication.clipboard().setText(text)

    def _finalize_thread(self, thread: QThread, worker: SshWorker | None) -> None:
        """Release a worker only after its QThread has actually stopped."""
        if thread.isRunning():
            return
        thread.wait(0)
        if self._thread is thread:
            self._thread = None
            self._worker = None
        if self._shutdown_pending:
            reason = self._shutdown_reason
            self._shutdown_pending = False
            self.emit_finished_once(reason)
            self.shutdownComplete.emit()
        if self._reconnect_waiting and not self._wanted_stop:
            self._reconnect_waiting = False
            QTimer.singleShot(0, self._do_reconnect)

    def _on_thread_finished(self) -> None:
        thread, worker = self._thread, self._worker
        if thread is not None:
            self._finalize_thread(thread, worker)

    def _teardown_thread(self) -> None:
        thread = self._thread
        if thread is None:
            return
        thread.quit()
        if not thread.isRunning():
            self._finalize_thread(thread, self._worker)

    # -- tunnels & sftp ------------------------------------------------------
    def start_forward(self, forward_dict: dict) -> None:
        self._worker_call("start_forward", forward_dict)

    def stop_forward(self, port: int) -> None:
        self._worker_call("stop_forward", port)

    def exec_command(self, command: str, timeout: float = 8.0) -> str:
        """Run a one-shot command on this session's transport (monitoring)."""
        worker = self._worker
        if worker is None:
            raise RuntimeError("session is not connected")
        return worker.run_command(command, timeout)

    def open_sftp(self) -> None:
        if self._worker is None:
            return
        from ...ui.main_window import get_main_window

        win = get_main_window(self.ctx.parent_widget)
        if win is not None:
            win.open_sftp_for_controller(self)

    def open_tunnels(self) -> None:
        from ...ui.main_window import get_main_window

        win = get_main_window(self.ctx.parent_widget)
        if win is not None:
            win.open_tunnels_for_controller(self)

    def transport_provider(self):
        """Callable for SftpEngine: returns the live transport.

        Resolves ``self._worker`` at call time (not when the provider is
        created) so SFTP keeps working after a reconnect, when the old worker
        object has been replaced.
        """

        def provider():
            worker = self._worker
            return worker.transport() if worker is not None else None

        return provider




__all__ = ['SshSessionController', 'SshPlugin']
