"""RDP session controller — built-in (embedded) and external display modes.

RDP remoting is provided by FreeRDP (Linux) or the native client (mstsc on
Windows):

- **Built-in (embedded)**: the FreeRDP client is launched with
  ``/parent-window:<xid>`` so the remote desktop renders *inside this
  application's window* — no separate RDP window appears, like MobaXterm's
  in-tab RDP. Keyboard and mouse are handled by FreeRDP on its embedded X
  window. On Wayland desktops the app restarts itself through XWayland
  (see :mod:`.embed`) to make this possible.
- **External**: launches ``mstsc.exe`` (Windows) or a normal ``xfreerdp``/
  ``sdl-freerdp`` window; the tab becomes a session monitor.

Display mode is chosen in Settings → Connection → "RDP display":
``auto`` (built-in when possible, default), ``embedded`` or ``external``.
"""

from __future__ import annotations

import html
import os
import re
import shutil  # noqa: F401 - historical monkeypatch/introspection surface
import threading
from pathlib import Path

from PySide6.QtCore import QProcess, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...core.log import get_logger, redact_secret
from ...core.models import Session
from ...core.plugin import (
    Capabilities,
    SessionContext,
    SessionController,
    SessionState,
)
from ...core.reconnect import ReconnectPolicy
from ..base_caps import capability_set
from . import client as _rdp_client
from .client import (
    MAX_RDP_HEIGHT,
    MAX_RDP_WIDTH,
    MIN_RDP_HEIGHT,
    MIN_RDP_WIDTH,
    build_embedded_args,
    build_freerdp_args,
    find_rdp_client,
    write_args_file,
)
from .client import (
    freerdp_supports_args_from_file as _freerdp_supports_args_from_file,
)
from .client import (
    redact_args as _redact_args,
)
from .embed import (
    EMBEDDABLE_CLIENTS,  # noqa: F401  (re-exported for tests/docs)
    embed_blocked_on_wayland,
    embedded_support,  # noqa: F401  (re-exported; historical import path)
    find_embedded_client,
    relaunch_under_x11,
)
from .negotiate import RdpProbeError, probe
from .plugin import RdpPlugin
from .rdpfile import write_rdp_file
from .x11 import (
    child_has_input_focus,
    fit_child_windows,
    focus_child_windows,
    focus_owned_by_another_app,
)

log = get_logger("rdp.session")


def _safe_call(fn, *args, **kwargs):
    """Call a widget/process method, ignoring a deleted C++ object."""
    try:
        return fn(*args, **kwargs)
    except RuntimeError:
        return None


_LOGOFF_MARKERS = ("errinfo_logoff_by_user", "logoff_by_user")

# Public compatibility aliases retained at the historical session.py path.
uses_args_file = _rdp_client.uses_args_file
password_via_stdin = _rdp_client.password_via_stdin

# Backward-compatible private names used by the controller and historical
# imports.  The command-policy implementation itself is isolated in client.py.
_MIN_RDP_W, _MIN_RDP_H = MIN_RDP_WIDTH, MIN_RDP_HEIGHT
_MAX_RDP_W, _MAX_RDP_H = MAX_RDP_WIDTH, MAX_RDP_HEIGHT
# Below this the surface is not laid out yet (widget not mapped); fall back
# to the session's saved resolution instead of launching a tiny desktop.
_MIN_MAPPED_W, _MIN_MAPPED_H = 320, 200
_STARTUP_GRACE_MS = 15000
# A resize only counts once the size has been stable for this long.
_REFIT_SETTLE_MS = 150
# Extra quiet period after the window chrome finishes re-laying out.
_UI_SETTLE_MS = 150
# Coalesce live X11 fits to approximately one request per display frame.
_LIVE_FIT_MS = 16
# While the embedded desktop is on screen and actively used, re-assert its X
# keyboard focus this often so a FocusOut (app/tab/other-window focus change)
# cannot silently stop keyboard input.
_FOCUS_KEEP_MS = 250


class _EmbeddedSurface(QWidget):
    """Native X11 window that hosts the embedded FreeRDP child window."""

    resized = Signal()  # emitted once the tab settled on a new size

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setStyleSheet("background: #101418;")
        self._launch_size: tuple[int, int] | None = None
        # Coalesces the resize storm a layout change produces (sidebar tween,
        # window drag) into a single notification once the size settles.
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(_REFIT_SETTLE_MS)
        self._settle.timeout.connect(self._notify_settled)
        # Live fit: keep FreeRDP's child X window exactly the size of this
        # widget *while* the size is changing, so the desktop never shows a
        # gap next to the sidebar or gets clipped by it.  X11 does not resize
        # children with their parent, hence the explicit request.
        self._fitter = fit_child_windows
        self._live_fit = QTimer(self)
        self._live_fit.setSingleShot(True)
        self._live_fit.setInterval(_LIVE_FIT_MS)
        self._live_fit.timeout.connect(self.fit_child)
        self._fitted_size: tuple[int, int] | None = None  # last size sent to X
        self.live_fit_enabled = False  # only while a client is embedded
        # Keyboard focus keeper: a reparented FreeRDP window is not window
        # managed, so when the app, another tab or another application takes
        # focus the desktop silently stops receiving keys.  This re-asserts X
        # input focus to the desktop while it is on screen and in use.
        self._focuser = focus_child_windows
        self._focus_check = child_has_input_focus
        self._owner_check = focus_owned_by_another_app
        self._focus_keep = QTimer(self)
        self._focus_keep.setInterval(_FOCUS_KEEP_MS)
        self._focus_keep.timeout.connect(self._keep_focus)
        self._focus_keep.start()

    def set_launch_size(self, size: tuple[int, int]) -> None:
        self._launch_size = size
        self._settle.stop()  # this size is now the reference; nothing pending

    def fit_child(self) -> bool:
        """Resize the embedded child window to fill this widget now.

        Returns True when a child was resized (the desktop follows the tab),
        False when there is nothing to fit yet or live fitting is unavailable
        (no X11) — the caller then relies on the relaunch-based refit.
        """
        if not self.live_fit_enabled:
            return False
        size = (self.width(), self.height())
        if size[0] <= 0 or size[1] <= 0:
            return False
        try:
            xid = int(self.winId())
        except RuntimeError:  # C++ widget already gone
            return False
        if not xid:
            return False
        try:
            ok = bool(self._fitter(xid, size[0], size[1]))
        except Exception:  # noqa: BLE001 - never let X plumbing break the tab
            log.exception("live fit of the embedded desktop failed")
            ok = False
        if ok:
            self._fitted_size = size
        return ok

    # -- keyboard focus -------------------------------------------------
    def _embedded_xid(self) -> int:
        """The surface's X window id, or 0 when it is gone/not created."""
        try:
            return int(self.winId())
        except RuntimeError:  # C++ widget already gone
            return 0

    def focus_child(self) -> bool:
        """Give the embedded FreeRDP window X input (keyboard) focus.

        No-op unless a client is embedded; returns False when there is no X
        connection or the child window does not exist yet.
        """
        if not self.live_fit_enabled:
            return False
        xid = self._embedded_xid()
        if not xid:
            return False
        try:
            return bool(self._focuser(xid))
        except Exception:  # noqa: BLE001 - focus must never break the tab
            log.exception("focusing the embedded desktop failed")
            return False

    def child_focused(self) -> bool:
        """Whether X input focus currently sits in the embedded desktop."""
        xid = self._embedded_xid()
        if not xid:
            return False
        try:
            return bool(self._focus_check(xid))
        except Exception:  # noqa: BLE001
            return False

    def _focus_held_elsewhere(self) -> bool:
        """True when another application owns the keyboard (never steal it)."""
        xid = self._embedded_xid()
        if not xid:
            return True
        try:
            return bool(self._owner_check(xid))
        except Exception:  # noqa: BLE001
            return False

    def _cursor_over_surface(self) -> bool:
        from PySide6.QtGui import QCursor

        try:
            return self.rect().contains(self.mapFromGlobal(QCursor.pos()))
        except RuntimeError:  # C++ widget already gone
            return False

    def _keep_focus(self) -> None:
        """Re-assert the desktop's keyboard focus while it is actively used.

        Deliberately conservative: only while a client is embedded, the tab is
        on screen, the pointer is over the desktop and no *other* application
        owns the keyboard.  This restores typing after an accidental FocusOut
        (clicking the app chrome, switching tabs) without stealing focus from
        the local sidebar/fields or another application.
        """
        if not self.live_fit_enabled or not self.isVisible():
            return
        if not self._cursor_over_surface():
            return
        if self.child_focused():
            return
        if self._focus_held_elsewhere():
            return
        self.focus_child()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        # The desktop child normally swallows clicks, but when it is smaller
        # than the surface (mid-transition) a click lands here: hand focus on.
        super().mousePressEvent(event)
        self.focus_child()

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().focusInEvent(event)
        self.focus_child()

    def fitted_size(self) -> tuple[int, int] | None:
        return self._fitted_size

    def size_changed(self) -> bool:
        """True if the widget moved >=32 px away from the launch size."""
        if self._launch_size is None:
            return False
        dw = abs(self.width() - self._launch_size[0])
        dh = abs(self.height() - self._launch_size[1])
        return dw >= 32 or dh >= 32

    def _notify_settled(self) -> None:
        if self._launch_size is not None and self.size_changed():
            self.resized.emit()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self.live_fit_enabled:
            # Follow the tab frame by frame (coalesced per frame).  This is
            # what keeps the desktop flush with the sidebar during the tween.
            self._live_fit.start()
        if self._launch_size is not None and self.size_changed():
            # (Re)arm the settle timer instead of signalling every frame: a
            # single sidebar toggle otherwise fires this ~10 times in 140 ms.
            self._settle.start()
        if getattr(self, "_hint", None) is not None:
            # keep the hint centred over the desktop
            self._hint.setGeometry(
                0,
                (self.height() - self._hint.height()) // 2,
                self.width(),
                self._hint.height(),
            )


class RdpSessionController(SessionController):
    """Runs the RDP session — built-in (embedded in this app) or external."""

    widgetChanged = Signal()  # display mode switched; tab must swap the widget
    # probe thread → GUI thread (auto connection ⇒ queued)
    _sigProbeResult = Signal(str)

    def __init__(self, definition: Session, ctx: SessionContext, parent=None) -> None:
        super().__init__(definition, ctx, parent)
        self._proc: QProcess | None = None
        self._resized_restart = False
        # A refit kill is in flight: the client is relaunched from
        # _on_proc_finished, never concurrently (two FreeRDP clients on one
        # parent window fight over the X surface).
        self._refit_requested = False
        # Desktop resolution the client was launched with — a resize that
        # would not change it must not disturb the session.
        self._launched_size: tuple[int, int] | None = None
        # True while the window chrome is re-laying out (sidebar tween).
        self._ui_layout_busy = False
        self._stopping = False
        self._probe_thread: threading.Thread | None = None
        self._args_file: Path | None = None  # /args-from:file: (holds the secret)
        # FreeRDP 2 has no private argument-file transport.  It can read the
        # password from stdin, avoiding exposure in argv/ps.
        self._stdin_password: str | None = None
        self._embed_retry: bool = False
        self._proc_stderr: str = ""
        self._proc_stdout: str = ""
        self._last_exit_code: int | None = None
        self._last_exit_status = None
        self._proc_start_time: float = 0.0
        self._startup_complete = False
        self._startup_error: str | None = None
        self._attempt = 0
        self._startup_timer = QTimer(self)
        self._startup_timer.setSingleShot(True)
        self._startup_timer.timeout.connect(self._mark_connected)
        # Keeps resize handling suspended briefly after the chrome settles.
        self._ui_settle_timer = QTimer(self)
        self._ui_settle_timer.setSingleShot(True)
        self._ui_settle_timer.setInterval(_UI_SETTLE_MS)
        self._ui_settle_timer.timeout.connect(self._clear_ui_layout_busy)
        self._policy = ReconnectPolicy.from_settings(ctx.settings)
        self._sigProbeResult.connect(self._on_probe_result)
        self._build_ui()
        # resolved up-front so the tab shows the right page before start()
        self._mode: str = self.resolve_mode()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        # --- external mode: session monitor page --------------------------
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)

        head = QHBoxLayout()
        self._icon_label = QLabel("🖥")
        self._icon_label.setStyleSheet("font-size: 34px;")
        title = QLabel(f"<b>{html.escape(self.definition.display_name())}</b>")
        self._target_label = QLabel(self.definition.target())
        self._target_label.setObjectName("muted")
        box = QVBoxLayout()
        box.setSpacing(2)
        box.addWidget(title)
        box.addWidget(self._target_label)
        head.addWidget(self._icon_label)
        head.addLayout(box)
        head.addStretch(1)
        layout.addLayout(head)

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setObjectName("hairline")
        layout.addWidget(line)

        self._status = QLabel("Not connected")
        self._status.setWordWrap(True)
        self._status.setStyleSheet("font-size: 13px;")
        layout.addWidget(self._status)

        self._probe_label = QLabel("")
        self._probe_label.setObjectName("muted")
        self._probe_label.setWordWrap(True)
        layout.addWidget(self._probe_label)

        buttons = QHBoxLayout()
        self._btn_connect = QPushButton("  Connect")
        self._btn_connect.clicked.connect(self.start)
        self._btn_probe = QPushButton("  Test server")
        self._btn_probe.clicked.connect(self.run_probe)
        self._btn_stop = QPushButton("  Disconnect")
        self._btn_stop.clicked.connect(lambda: self.stop("closed by user"))
        self._btn_stop.setEnabled(False)
        # offered only when Wayland is the sole obstacle to the built-in
        # display — restarting through XWayland enables the in-app desktop
        self._btn_inapp = QPushButton("⧉  Show inside app")
        self._btn_inapp.setToolTip(
            "Restart KB-Remote through XWayland (the X11 compatibility layer)\n"
            "so this remote desktop renders inside the app — no separate window."
        )
        self._btn_inapp.clicked.connect(self._restart_for_embedded)
        self._inapp_possible = embed_blocked_on_wayland()
        self._btn_inapp.setVisible(self._inapp_possible)
        for b in (self._btn_connect, self._btn_probe, self._btn_stop, self._btn_inapp):
            b.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            buttons.addWidget(b)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        if self._inapp_possible:
            note_text = (
                "In-app RDP needs X11. KB-Remote can restart through XWayland\n"
                "(the built-in X11 compatibility layer) so the desktop renders\n"
                "inside this tab — click “Show inside app”."
            )
        else:
            note_text = (
                "The RDP window opens in its own OS window (mstsc / FreeRDP).\n"
                "Clipboard and drive redirection follow the session settings.\n"
                "Use “Share” above to hand local folders to this machine over SFTP."
            )
        note = QLabel(note_text)
        note.setObjectName("muted")
        layout.addWidget(note)
        layout.addStretch(1)
        self._page_ext = page

        # --- built-in mode: the desktop renders in this widget ------------
        emb = QWidget()
        el = QVBoxLayout(emb)
        el.setContentsMargins(0, 0, 0, 0)
        self._surface = _EmbeddedSurface()
        self._surface.resized.connect(self._on_surface_resized)
        self._emb_hint = QLabel("", self._surface)
        self._emb_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._emb_hint.setStyleSheet("color: #9fb2c8; font-size: 13px; background: rgba(16,20,24,180);")
        self._emb_hint.setWordWrap(True)
        self._emb_hint.hide()
        self._surface._hint = self._emb_hint
        el.addWidget(self._surface, 1)
        self._page_emb = emb

        client = find_rdp_client()
        if client is None:
            self._btn_connect.setEnabled(False)
            self._status.setText(
                "No RDP client found.\n"
                "Windows ships mstsc.exe; on Linux install FreeRDP "
                "(e.g. `sudo apt install freerdp3-x11` or freerdp2-x11)."
            )

    def capabilities(self) -> Capabilities:
        # RDP has no file channel of its own; local folders reach the Windows
        # machine through the built-in SFTP share server instead.
        return capability_set(external_window=True, file_sharing=True)

    def widget(self) -> QWidget:
        if self._mode == "embedded":
            return self._page_emb
        return self._page_ext

    # ------------------------------------------------------------------
    # mode
    # ------------------------------------------------------------------
    def resolve_mode(self) -> str:
        pref = getattr(self.ctx.settings, "rdp_client", "auto")
        if pref == "external":
            return "external"
        ok, reason = embedded_support(find_client=find_rdp_client)
        if not ok:
            log.warning(
                "built-in RDP display unavailable (%s) — %s",
                reason,
                "falling back to the external window",
            )
        return "embedded" if ok else "external"

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def start(self) -> None:
        self._stopping = False
        # Keep any saved plain-text password out of logs/error text.
        if self.definition.password:
            redact_secret(self.definition.password)

        # ------------------------------------------------------------------
        # Credential guard — require username AND password before launching
        # the RDP client.  A bare IP / hostname with no saved credentials
        # must not silently pass through to FreeRDP / mstsc: it would either
        # pop the Windows logon screen (mstsc) or fail with an NLA error
        # (FreeRDP), giving the false impression that any machine is
        # reachable without authentication.
        #
        # The GUI-level guard in open_session (main_window.py) handles the
        # very first connect; this guard catches every subsequent start()
        # call (reconnect, refit, restart) so credentials can never be
        # stripped away between the dialog and the launch.
        # ------------------------------------------------------------------
        if not self.definition.username or not (
            self.definition.password or self.definition.credential_id
        ):
            # Prompt via the session-context prompter so the call is
            # thread-safe and testable (HeadlessPromptProvider in tests).
            if not self.definition.username:
                user = self.ctx.prompter.ask_secret(
                    "Credentials required",
                    f"Username for {self.definition.host}:",
                    secret=False,
                    preset=self.definition.username,
                )
                if not user:
                    self.set_state(SessionState.FAILED)
                    self._status.setText(
                        "Connection cancelled — username is required to connect."
                    )
                    if self._mode == "embedded":
                        self._set_emb_hint(
                            "Connection cancelled — username is required to connect."
                        )
                    return
                self.definition.username = user

            if not self.definition.password and not self.definition.credential_id:
                pw = self.ctx.prompter.ask_secret(
                    "Credentials required",
                    f"Password for {self.definition.username}@{self.definition.host}:",
                    secret=True,
                )
                if pw is None:
                    self.set_state(SessionState.FAILED)
                    self._status.setText(
                        "Connection cancelled — password is required to connect."
                    )
                    if self._mode == "embedded":
                        self._set_emb_hint(
                            "Connection cancelled — password is required to connect."
                        )
                    return
                self.definition.password = pw
                if pw:
                    redact_secret(pw)

        # Hand this machine its own shared folders (and bring the listener up
        # if the user asked for that) before the desktop opens.
        self._publish_shares()

        new_mode = self.resolve_mode()
        if new_mode != self._mode:
            self._mode = new_mode
            self.widgetChanged.emit()  # the tab must show the other page
        if self._mode == "embedded":
            self._start_embedded()
        else:
            self._start_external()

    def _start_external(self) -> None:
        client = find_rdp_client()
        if client is None:
            self.set_state(SessionState.FAILED)
            self._status.setText("No RDP client executable found on this machine.")
            return
        path, kind = client
        self.set_state(SessionState.CONNECTING)
        self._status.setText(f"Launching {os.path.basename(path)}…")
        self._status_info({"client": os.path.basename(path)})
        try:
            if kind == "mstsc":
                rdp_file = write_rdp_file(self.definition)
                log.info("launching mstsc: %s %s", path, rdp_file)
                self._launch_client(path, direct_argv=[
                    str(rdp_file),
                    f"/w:{self.definition.rdp_width}",
                    f"/h:{self.definition.rdp_height}",
                ])
            else:
                args = build_freerdp_args(self.definition, self._resolve_secret())
                log.info("launching freerdp: %s %s", path, _redact_args(args))
                self._launch_client(path, args)
        except Exception as exc:  # noqa: BLE001
            self._on_error_text(str(exc))
            return

    def _fall_back_to_external(self, why: str) -> None:
        log.warning("built-in RDP unavailable at start (%s) — using external window", why)
        self._mode = "external"
        self.widgetChanged.emit()
        self._start_external()

    def _restart_for_embedded(self) -> None:
        """Restart the whole app via XWayland so this session can embed."""
        from PySide6.QtWidgets import QMessageBox


        parent = getattr(self.ctx, "parent_widget", None)
        answer = QMessageBox.question(
            parent,
            "Show RDP inside the app",
            "KB-Remote will restart through XWayland (the X11 compatibility\n"
            "layer of your desktop) so remote desktops render inside the app\n"
            "tab — no separate window, like MobaXterm.\n\n"
            "Open sessions will be closed. Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        relaunch_under_x11()

    def _start_embedded(self) -> None:
        path = find_embedded_client()
        if path is None:
            self._fall_back_to_external("no X11 FreeRDP client (need xfreerdp for /parent-window)")
            return
        # Ensure the surface has a native window; defer if not yet mapped.
        xid = int(self._surface.winId())
        if not xid:
            # Widget not yet native (e.g. not shown) — retry once after event loop.
            if not self._embed_retry:
                self._embed_retry = True

                def _retry() -> None:
                    self._embed_retry = False
                    self._start_embedded()

                QTimer.singleShot(100, _retry)
            else:
                self._fall_back_to_external("no native X11 window id")
            return
        self._surface.set_launch_size((self._surface.width(), self._surface.height()))
        self.set_state(SessionState.CONNECTING)
        self._set_emb_hint("Connecting…")
        self._status_info({"client": os.path.basename(path), "embedded": True})
        try:
            # Fit the remote desktop to the detected display area of the tab
            # so the entire screen is visible inside the app.
            size = self._detected_size()
            self._launched_size = size  # a resize to the same size is a no-op
            args = build_embedded_args(self.definition, self._resolve_secret(), xid, size=size)
            log.info(
                "launching embedded freerdp (Remmina-style X11 reparent): %s %s (xid=%s, size=%dx%d)",
                path, _redact_args(args), xid, size[0], size[1],
            )
            self._launch_client(path, args)
        except Exception as exc:  # noqa: BLE001
            self._on_error_text(str(exc))
            return
        # From now on the child window follows the surface.  The client's
        # window only exists a little later, so also fit it once it should be
        # there (covers a tab that changed size during the handshake).
        self._surface.live_fit_enabled = True
        for delay in (300, 1000, 2500):
            QTimer.singleShot(delay, self._fit_embedded_window)

    def _fit_embedded_window(self) -> bool:
        """Snap the FreeRDP child window to the surface (no-op when idle)."""
        if self._mode != "embedded" or self._stopping:
            return False
        if self._proc is None or self._proc.state() != QProcess.ProcessState.Running:
            return False
        ok = self._surface.fit_child()
        # Hand the desktop the keyboard again — a relaunch/refit creates a new
        # X window that starts without input focus.
        self._surface.focus_child()
        return ok

    def focus_embedded(self) -> bool:
        """Move keyboard focus onto the embedded FreeRDP window (if any).

        Called when the tab is activated so returning to an in-app desktop
        never leaves the keyboard dead; a no-op in external mode.
        """
        if self._mode != "embedded":
            return False
        return self._surface.focus_child()

    def _launch_client(self, path: str, args: list[str], direct_argv: list[str] | None = None) -> None:
        """Wire up and start the RDP client process.

        Password delivery strategy:
        - FreeRDP 3.x: ``/args-from:file:<f>`` — the full argument list
          (including ``/p:<secret>``) is written to a 0600 file so nothing
          sensitive appears in the process list.
        - FreeRDP 2.x: ``/p:<secret>`` on the command line — the only
          supported path (``/args-from`` does not exist).
        - ``rdp_pass_on_cmdline`` opt-in: ``/p:`` lands on argv directly
          (visible in ``ps`` — a documented opt-in, CWE-214).
        - mstsc (.rdp file): passed directly.
        """
        import time as _time

        self._cleanup_args_file()
        self._retire_proc()
        self._proc = QProcess(self)
        self._proc_stderr = ""
        self._proc_stdout = ""
        self._proc_start_time = _time.monotonic()
        self._startup_complete = False
        self._startup_error = None
        # capture client output for diagnostics (exit code 145 etc.)
        self._proc.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        self._proc.readyReadStandardError.connect(self._on_proc_stderr)
        self._proc.readyReadStandardOutput.connect(self._on_proc_stdout)
        self._proc.started.connect(self._on_proc_started)
        self._proc.finished.connect(self._on_proc_finished)
        self._proc.errorOccurred.connect(self._on_proc_error)
        try:
            if direct_argv is not None or self.definition.rdp_pass_on_cmdline:
                # mstsc (.rdp file) or explicit ps-visible opt-in
                self._proc.start(path, direct_argv if direct_argv is not None else args)
            else:
                password = self._resolve_secret()
                if password and _freerdp_supports_args_from_file(path):
                    # FreeRDP 3.x: deliver password via private args file
                    full_args = list(args)
                    full_args.append(f"/p:{password}")
                    self._args_file = write_args_file(full_args)
                    log.info("client launched via private args file (%s)", self._args_file.name)
                    self._proc.start(path, ["/args-from:file:" + str(self._args_file)])
                elif password:
                    # FreeRDP 2.x supports /from-stdin:force.  Sending the
                    # secret after the process starts keeps it out of argv and
                    # also works when the password contains spaces or shell
                    # metacharacters.  /from-stdin:force is intentionally used
                    # instead of /p: so the client cannot fall back to a
                    # visible command-line credential.
                    log.info("FreeRDP 2.x detected — password delivered via stdin")
                    self._stdin_password = password
                    self._proc.start(path, list(args) + ["/from-stdin:force"])
                else:
                    # No password — launch without credentials (server may prompt)
                    self._proc.start(path, args)
        except Exception as exc:  # noqa: BLE001
            self._on_error_text(str(exc))
            return

    def _cleanup_args_file(self) -> None:
        """Remove the private args file (secret) as soon as it's consumed."""
        f = self._args_file
        self._args_file = None
        if f is not None:
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass

    # ------------------------------------------------------------------
    # UI layout changes (sidebar toggle, density switch, …)
    # ------------------------------------------------------------------
    def set_ui_layout_busy(self, busy: bool) -> None:
        """Chrome is re-laying out — the session must not be disturbed.

        Collapsing/expanding the sidebar resizes every tab, and the embedded
        desktop can only change resolution by relaunching FreeRDP.  Acting on
        every intermediate resize killed healthy sessions, so resizes *during*
        the relayout are ignored — but once the chrome has settled,
        :meth:`_clear_ui_layout_busy` takes one final look and refits if the
        tab ended up a different size (otherwise the desktop would sit small
        with black borders until the next manual resize).
        """
        self._ui_settle_timer.stop()
        if busy:
            self._ui_layout_busy = True
        elif self._ui_layout_busy:
            # Keep ignoring resizes for a short settle window so the final
            # layout pass after the chrome came to rest is absorbed too.
            self._ui_settle_timer.start()

    def _clear_ui_layout_busy(self) -> None:
        self._ui_layout_busy = False
        if self._mode != "embedded":
            return
        # The chrome came to rest (sidebar hidden/shown, density switch).  The
        # tab is now its final size and the remote desktop must fill it
        # exactly — no black strip where the sidebar used to be, no clipped
        # edge where it reappeared.
        self._refit_after_layout()

    def _refit_after_layout(self) -> None:
        """Make the desktop match the settled surface size.

        Preferred path: resize FreeRDP's child window in place — with
        ``/dynamic-resolution`` the server re-renders at the new size and the
        session is never interrupted.  Fallback (no X11 helper reachable):
        the relaunch-based refit, which still ends with a desktop that fills
        the tab.
        """
        if not self._surface.size_changed():
            # Within the dead-zone: just make sure the child is flush.
            self._fit_embedded_window()
            return
        if self._fit_embedded_window():
            # The desktop follows the tab; this size is the new reference so
            # the settle timer does not treat it as a fresh user resize.
            self._surface.set_launch_size((self._surface.width(), self._surface.height()))
            self._launched_size = self._detected_size()
            return
        self._on_surface_resized()

    def _retire_proc(self) -> None:
        """Detach the current client process object.

        A superseded client's late signals must not be mistaken for the live
        session's (that is how a deliberate refit kill used to be reported as
        "client crashed" *after* the new client had already started), and the
        QProcess object is released once the OS process is gone.
        """
        proc = self._proc
        if proc is None:
            return
        self._proc = None
        for sig in (
            proc.started,
            proc.finished,
            proc.errorOccurred,
            proc.readyReadStandardError,
            proc.readyReadStandardOutput,
        ):
            try:
                sig.disconnect()
            except (RuntimeError, TypeError):  # already disconnected / deleted
                pass
        try:
            if proc.state() == QProcess.ProcessState.NotRunning:
                proc.deleteLater()
        except RuntimeError:  # C++ object already deleted
            pass

    def _on_surface_resized(self) -> None:
        """Refit the remote desktop after a *settled user* resize of the tab.

        Deliberately conservative: relaunching the client drops the session,
        so this only runs for a real resize of the display area — never for a
        chrome relayout (sidebar toggle), never while a refit is already in
        flight, and never when the resulting desktop resolution would be the
        same anyway.
        """
        if self._mode != "embedded":
            return
        if self._ui_layout_busy or self._stopping:
            log.debug("ignoring resize: %s", "chrome relayout" if self._ui_layout_busy else "stopping")
            return
        if self._refit_requested or self._resized_restart:
            return  # a refit is already in flight
        if self._proc is None or self._proc.state() != QProcess.ProcessState.Running:
            return
        # Layout changes during the initial handshake are expected while the
        # tab becomes visible; restarting then can kill the only connection
        # attempt and leave a blank embedded surface.
        if self._state != SessionState.CONNECTED:
            return
        size = self._detected_size()
        if size == self._launched_size:
            self._fit_embedded_window()  # same resolution — just stay flush
            return  # nothing would change — no reason to disturb the session
        if self._fit_embedded_window():
            # Dynamic resolution: FreeRDP already asked the server for the new
            # size when its window was resized.  Nothing to relaunch.
            log.info("RDP tab resized — desktop follows the tab at %dx%d", size[0], size[1])
            self._surface.set_launch_size((self._surface.width(), self._surface.height()))
            self._launched_size = size
            return
        log.info("RDP tab resized — refitting the embedded desktop to %dx%d", size[0], size[1])
        self._surface.set_launch_size((self._surface.width(), self._surface.height()))
        self._resized_restart = True
        self._refit_requested = True
        self._set_emb_hint("Refitting the desktop…")
        # Deliberate kill: _on_proc_finished relaunches at the new size once
        # this client has released the parent window.
        self._proc.kill()

    def _safe_call(self, fn, *args, **kwargs):
        return _safe_call(fn, *args, **kwargs)

    def diagnostics_text(self) -> str:
        secret = None
        try:
            secret = self._resolve_secret()
        except Exception:  # noqa: BLE001 - diagnostics must never fail
            secret = None

        def _clean(text: str) -> str:
            text = text[-2000:]
            if secret:
                text = text.replace(secret, "***")
            return re.sub(r"/p:[^\s]+", "/p:***", text)

        lines = [
            f"mode: {getattr(self, '_mode', 'unknown')}",
            f"host: {self.definition.host}",
            f"state: {self._state}",
            f"exit_code: {self._last_exit_code}",
            f"exit_status: {self._last_exit_status}",
            f"startup_error: {self._startup_error}",
            "--- stderr (last 2000 chars) ---",
            _clean(self._proc_stderr or ""),
            "--- stdout (last 2000 chars) ---",
            _clean(self._proc_stdout or ""),
        ]
        return "\n".join(lines)

    def _set_emb_hint(self, text: str) -> None:
        _safe_call(self._emb_hint.setText, text)
        _safe_call(self._emb_hint.setVisible, bool(text))

    def _detected_size(self) -> tuple[int, int]:
        """Size of the embedded surface (the tab's display area).

        The remote desktop is launched at this resolution so the whole screen
        fits the tab.  Falls back to the session's saved resolution while the
        widget is not laid out yet (tiny/unmapped), and clamps to the range
        Windows/FreeRDP accept.
        """
        w, h = self._surface.width(), self._surface.height()
        if w < _MIN_MAPPED_W or h < _MIN_MAPPED_H:
            w, h = self.definition.rdp_width, self.definition.rdp_height
        return (
            min(max(w, _MIN_RDP_W), _MAX_RDP_W),
            min(max(h, _MIN_RDP_H), _MAX_RDP_H),
        )

    def _on_proc_stderr(self) -> None:
        if self._proc is None:
            return
        try:
            data = bytes(self._proc.readAllStandardError()).decode(errors="ignore")
            self._proc_stderr += data
            # keep buffer bounded
            if len(self._proc_stderr) > 8000:
                self._proc_stderr = self._proc_stderr[-8000:]
            if not self._startup_complete and self._startup_error is None:
                failure_markers = (
                    "errconnect_",
                    "authentication failed",
                    "logon failure",
                    "connection refused",
                    "unable to connect",
                    "transport error",
                    "host key",
                    "host key verification failed",
                    "verification failed",
                    *_LOGOFF_MARKERS,
                    "remote host identification has changed",
                )
                for line in reversed(data.splitlines()):
                    if any(marker in line.lower() for marker in failure_markers):
                        self._startup_error = line.strip()[:300]
                        log.warning("RDP startup failed: %s", self._startup_error)
                        self._proc.kill()
                        break
        except Exception as exc:  # noqa: BLE001
            log.debug("error reading RDP stderr: %s", exc)

    def _on_proc_stdout(self) -> None:
        if self._proc is None:
            return
        try:
            data = bytes(self._proc.readAllStandardOutput()).decode(errors="ignore")
            self._proc_stdout += data
            if len(self._proc_stdout) > 8000:
                self._proc_stdout = self._proc_stdout[-8000:]
        except Exception as exc:  # noqa: BLE001
            log.debug("error reading RDP stdout: %s", exc)

    def _on_proc_started(self) -> None:
        # FreeRDP 2 reads one password line from stdin.  Write it only after
        # the child exists, then close the channel so it cannot wait for more
        # input.  QProcess.write is safe here because this slot runs in the
        # controller's GUI thread.
        password = self._stdin_password
        self._stdin_password = None
        if password and self._proc is not None:
            try:
                self._proc.write((password + "\n").encode("utf-8"))
                self._proc.closeWriteChannel()
            except Exception as exc:  # noqa: BLE001
                log.warning("could not deliver FreeRDP password via stdin: %s", exc)
        # Give the client a moment to parse /args-from, then shred the file.
        QTimer.singleShot(4000, self._cleanup_args_file)
        # QProcess.started only means the local executable spawned. Keep the
        # session in CONNECTING until FreeRDP survives its handshake window.
        self._startup_timer.start(_STARTUP_GRACE_MS)
        self._status.setText("RDP client started; negotiating with server…")
        if self._mode == "embedded":
            self._set_emb_hint("Negotiating with server…")
        self._btn_connect.setEnabled(False)
        self._btn_stop.setEnabled(True)

    def _mark_connected(self) -> None:
        if (
            self._startup_error is not None
            or self._proc is None
            or self._proc.state() != QProcess.ProcessState.Running
        ):
            return
        self._startup_complete = True
        self._attempt = 0
        self.set_state(SessionState.CONNECTED)
        self._set_emb_hint("")
        if self._mode == "embedded":
            self._status.setText("Built-in RDP window active.")
            self._fit_embedded_window()
        else:
            self._status.setText(
                "RDP session window is open (external client). "
                "This tab monitors the connection."
            )
        self.titleChanged.emit(self.definition.display_name())
        self.ctx.publish("session/connected", {"protocol": "rdp", "host": self.definition.host})

    def _on_proc_finished(self) -> None:
        # drain any remaining output; shred the args file if still around
        self._on_proc_stderr()
        self._on_proc_stdout()
        self._cleanup_args_file()
        self._startup_timer.stop()
        refit = self._refit_requested
        self._refit_requested = False
        startup_failure = not self._startup_complete and not self._resized_restart
        code = self._safe_call(self._proc.exitCode) if self._proc else 0
        code = 0 if code is None else code
        status = self._safe_call(self._proc.exitStatus) if self._proc else QProcess.ExitStatus.NormalExit
        status = QProcess.ExitStatus.NormalExit if status is None else status
        self._last_exit_code = code
        self._last_exit_status = status
        # QProcess reports crash separately
        import time as _time

        elapsed = _time.monotonic() - self._proc_start_time if self._proc_start_time else 999
        resized = self._resized_restart
        self._resized_restart = False
        _safe_call(self._btn_connect.setEnabled, True)
        _safe_call(self._btn_stop.setEnabled, False)
        if refit and not self._stopping:
            # Deliberate refit after a settled user resize: the session is not
            # over, so no state churn and no error for the tab. Relaunch only
            # now that the old client has released the parent window — two
            # FreeRDP clients on one X window fight over the same surface.
            log.info("refit: relaunching the embedded client at the new size")
            self._retire_proc()
            self._start_embedded()
            return
        self._retire_proc()
        _safe_call(setattr, self._surface, "live_fit_enabled", False)  # nothing embedded any more
        # build diagnostic tail (first error line or last 500 chars)
        diag = (self._proc_stderr or self._proc_stdout).strip()
        # pick most relevant line
        diag_line = ""
        if diag:
            for line in reversed(diag.splitlines()):
                low = line.lower()
                if "error" in low or "fail" in low or "errno" in low or "could not" in low or "unable" in low:
                    diag_line = line.strip()[:300]
                    break
            if not diag_line:
                # fallback to last non-empty line
                for line in reversed(diag.splitlines()):
                    if line.strip():
                        diag_line = line.strip()[:300]
                        break
        _combined = f"{self._startup_error or ''}\n{self._proc_stderr}\n{self._proc_stdout}".lower()
        logoff_by_user = any(m in _combined for m in _LOGOFF_MARKERS)
        if logoff_by_user:
            reason = "RDP session logged off by user/server (ERRINFO_LOGOFF_BY_USER)"
        elif self._startup_error is not None:
            reason = f"RDP startup failed: {self._startup_error}"
        elif resized:
            reason = "refitting to new window size"
        else:
            # map known FreeRDP quirks
            if status == QProcess.ExitStatus.CrashExit:
                reason = f"RDP client crashed (code {code})"
                if diag_line:
                    reason += f": {diag_line}"
            elif code == 0 and diag and "error" in diag.lower():
                reason = f"RDP failed: {diag_line or diag[:300]}"
            elif code == 145:
                # 145 is a generic FreeRDP early-exit (bad args, missing X display, bad parent-window)
                reason = "RDP client exited (code 145)"
                if diag_line:
                    reason += f": {diag_line}"
                else:
                    reason += " — FreeRDP could not start (often: invalid /parent-window or no X display, or bad /size). Try Settings → Connection → RDP display = External, or run `xfreerdp /help` to check args."
                log.warning("freerdp 145 failure: args may be invalid; stderr=%r stdout=%r", self._proc_stderr[:2000], self._proc_stdout[:500])
                # auto-fallback from embedded → external on 145 if it happened quickly
                if self._mode == "embedded" and elapsed < 3.0:
                    log.warning("embedded RDP failed quickly (%.1fs) with 145 — falling back to external window", elapsed)
                    self._fall_back_to_external("embedded client exited 145 (likely bad parent-window/X display)")
                    return
            elif code != 0:
                reason = f"RDP client exited (code {code})"
                if diag_line:
                    reason += f": {diag_line}"
                # rapid failure = likely config error, don't spam reconnect
                if elapsed < 2.0 and diag_line:
                    reason += " — check host/port and FreeRDP args"
            else:
                reason = f"RDP client exited (code {code})"
                if diag_line and "error" in diag_line.lower():
                    reason += f": {diag_line}"
        # log full diagnostics
        if diag:
            log.warning("RDP client finished code=%s status=%s elapsed=%.1fs stderr=%r", code, status, elapsed, self._proc_stderr[-2000:])
        # rapid non-zero exit should NOT auto-reconnect (would loop); treat as FAILED
        rapid_failure = (not resized) and code != 0 and elapsed < 2.0 and self._mode == "embedded" and code == 145
        security_failure = logoff_by_user or (startup_failure and self._startup_error is not None and any(
            marker in self._startup_error.lower()
            for marker in ("host key", "verification failed")
        ))
        should_reconnect = (
            self._state in (SessionState.CONNECTING, SessionState.CONNECTED, SessionState.RECONNECTING)
            and self.definition.auto_reconnect
            and (startup_failure or not rapid_failure)
            and not security_failure
            and not (code != 0 and elapsed < 1.5)  # don't loop on instant config errors
        )
        if self._stopping:
            # The user closed the session; the kill below is ours and must
            # never be turned into an auto-reconnect.
            should_reconnect = False
        elif startup_failure and self.definition.auto_reconnect and not security_failure:
            # Early exits are commonly transient NLA/network startup failures.
            should_reconnect = self._policy.should_retry(self._attempt + 1)
        if should_reconnect:
            self.set_state(SessionState.RECONNECTING)
            if self._mode == "embedded":
                self._set_emb_hint(reason + " — reconnecting…")
            else:
                _safe_call(self._status.setText, reason + " — auto-reconnecting…")
            if startup_failure:
                self._attempt += 1
                delay_seconds = self._policy.delay_for_attempt(self._attempt)
            else:
                delay_seconds = 1.0 if resized else 3.0
            self.reconnectScheduled.emit(self._attempt or 1, delay_seconds)
            delay = int(delay_seconds * 1000)
            QTimer.singleShot(delay, lambda: self.start() if self._state == SessionState.RECONNECTING else None)
        else:
            if code != 0 and not resized and not self._stopping:
                # A kill we asked for (user stop) exits non-zero by design —
                # that is a clean close, not a failure.
                self.set_state(SessionState.FAILED)
                self.statusInfo.emit({"error": reason})
            if self._mode == "embedded":
                self._set_emb_hint(reason)
            _safe_call(self._status.setText, reason)
            self.emit_finished_once(reason)

    def _on_proc_error(self, error) -> None:
        from PySide6.QtCore import QProcess

        names = {
            QProcess.ProcessError.FailedToStart: "client failed to start",
            QProcess.ProcessError.Crashed: "client crashed",
            QProcess.ProcessError.Timedout: "timeout",
            QProcess.ProcessError.WriteError: "write error",
            QProcess.ProcessError.ReadError: "read error",
            QProcess.ProcessError.UnknownError: "unknown error",
        }
        if error == QProcess.ProcessError.Crashed and (
            self._refit_requested or self._stopping or not self._startup_complete
        ):
            # QProcess reports our own kill() (refit / user stop) as Crashed
            # before finished; treat it as expected instead of tearing a
            # healthy session down with "client crashed". Startup failures are
            # left to finished as well, so they stay retryable.
            return
        self._on_error_text(names.get(error, "error"))

    def _on_error_text(self, message: str) -> None:
        self._cleanup_args_file()
        self.set_state(SessionState.FAILED)
        _safe_call(self._status.setText, message)
        if self._mode == "embedded":
            self._set_emb_hint(message)
        _safe_call(self._btn_connect.setEnabled, True)
        _safe_call(self._btn_stop.setEnabled, False)
        self.statusInfo.emit({"error": message})

    def stop(self, reason: str = "closed by user") -> None:
        self._unpublish_shares()
        self._cleanup_args_file()
        # The kill below is ours: neither a refit relaunch nor a "client
        # crashed" report may follow it.
        self._stopping = True
        self._refit_requested = False
        self._resized_restart = False
        _safe_call(self._ui_settle_timer.stop)
        _safe_call(lambda: self._surface._settle.stop())
        _safe_call(lambda: self._surface._live_fit.stop())
        try:
            self._surface.live_fit_enabled = False
        except RuntimeError:
            pass
        if self._proc is not None:
            _safe_call(self._proc.kill)
        _safe_call(self._btn_connect.setEnabled, True)
        _safe_call(self._btn_stop.setEnabled, False)
        self.emit_finished_once(reason)

    def request_reconnect(self) -> None:
        self.start()

    # ------------------------------------------------------------------
    # Local folder shares (built-in SFTP share server)
    # ------------------------------------------------------------------
    def _publish_shares(self) -> None:
        """Offer this session's folders, and start the listener if configured.

        Windows machines have no SSH daemon to serve files back to us, so the
        folders are served from here: the remote box connects with its own SFTP
        client and sees one directory per share.  A share server that cannot
        bind must never stop the desktop from opening, so this only logs.
        """
        service = getattr(self.ctx, "share_service", None)
        if service is None:
            return
        shares = list(getattr(self.definition, "rdp_shares", []) or [])
        try:
            service.publish_session(self.definition.id, self.definition.display_name(), shares)
            if shares or service.registry.entries():
                service.ensure_running()
        except Exception as exc:  # noqa: BLE001 - the desktop comes first
            log.warning("share server unavailable for %s: %s", self.definition.id, exc)

    def _unpublish_shares(self) -> None:
        service = getattr(self.ctx, "share_service", None)
        if service is None:
            return
        try:
            service.forget_session(self.definition.id)
        except Exception as exc:  # noqa: BLE001
            log.debug("could not forget shares for %s: %s", self.definition.id, exc)

    # ------------------------------------------------------------------
    def _resolve_secret(self) -> str | None:
        defn = self.definition
        if defn.password:
            return defn.password  # plain password saved on the session (no vault)
        if defn.credential_id:
            try:
                cred = self.ctx.vault.get(defn.credential_id)
                if cred and cred.secret:
                    return cred.secret
            except Exception:  # vault locked
                return None
        return None

    # -- probe -------------------------------------------------------------
    def run_probe(self) -> None:
        host, port = self.definition.endpoint()
        if self._probe_thread is not None and self._probe_thread.is_alive():
            return  # a probe is already running
        self._probe_label.setText(f"Probing {host}:{port}…")
        self._btn_probe.setEnabled(False)

        def work() -> None:
            # Runs on a plain daemon thread: probe() does blocking socket I/O
            # for up to 5 s, which used to freeze the entire GUI because
            # QTimer.singleShot(0, ...) still executes on the GUI thread.
            try:
                result = probe(host, port, timeout=5.0)
            except RdpProbeError as exc:
                self._sigProbeResult.emit(f"✗ {exc}")
                return
            except Exception as exc:  # noqa: BLE001 - never kill the thread
                self._sigProbeResult.emit(f"✗ {exc}")
                return
            if result.failure_code is not None:
                self._sigProbeResult.emit(
                    f"RDP server answered; refused requested security: {result.failure_name}"
                )
            else:
                self._sigProbeResult.emit(
                    f"✓ RDP server OK — security: {result.selected_protocol_name}, "
                    f"{result.latency_ms:.0f} ms"
                )

        self._probe_thread = threading.Thread(
            target=work, daemon=True, name=f"rdp-probe-{host}"
        )
        self._probe_thread.start()

    def _on_probe_result(self, text: str) -> None:
        """Queued back onto the GUI thread by ``_sigProbeResult``."""
        self._probe_label.setText(text)
        self._btn_probe.setEnabled(True)

    def _status_info(self, info: dict) -> None:
        self.statusInfo.emit(info)




__all__ = ['EMBEDDABLE_CLIENTS', 'RdpPlugin', 'RdpSessionController', 'build_embedded_args', 'build_freerdp_args', 'embedded_support', 'password_via_stdin', 'uses_args_file']
