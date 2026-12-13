"""Main window: tabbed sessions, sidebar, toolbar, quick connect, tools & command palette."""

from __future__ import annotations

import copy
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDockWidget,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStatusBar,
    QSystemTrayIcon,
    QTabBar,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, __version__
from ..core import paths
from ..core.log import get_logger
from ..core.models import Session, default_port_for
from ..core.plugin import (
    SessionContext,
    SessionController,
    SessionState,
    registry,
)
from ..core.session_check import SessionCheckResult, check_session_connectivity
from . import theme
from .command_palette import CommandPaletteDialog
from .dashboard import DashboardMixin
from .docking import DockDragFilter
from .main_actions import MainActionsMixin
from .monitor_bar import MonitorBar
from .sidebar import SessionTree
from .theme import icon, palette, protocol_badge
from .widgets import STATE_COLORS, ElidedLabel, StateChip, animate_in, pulse, toast

log = get_logger("ui.main")

_MAX_IMPORT_BYTES = 32 * 1024 * 1024

# Session tab strip edges: "top" is the classic horizontal strip, "left" and
# "right" turn it into a vertical rail like MobaXterm's side panels.
_TAB_STRIP_POSITIONS = {
    "top": QTabWidget.TabPosition.North,
    "left": QTabWidget.TabPosition.West,
    "right": QTabWidget.TabPosition.East,
}
_TAB_STRIP_LABELS = {
    "top": "Tabs on top",
    "left": "Tabs on the left edge",
    "right": "Tabs on the right edge",
}

_MAIN = None


class _NotificationRelay(QObject):
    """Marshal worker-thread event-bus notifications onto the GUI thread."""

    notification = Signal(str, object)


class _ConnectionCheckRelay(QObject):
    """Deliver a background reachability result to the active window."""

    completed = Signal(str, int, object)


def get_main_window(widget=None) -> MainWindow | None:
    global _MAIN
    if _MAIN is not None:
        return _MAIN
    app = QApplication.instance()
    if app is not None:
        for w in app.topLevelWidgets():
            if isinstance(w, MainWindow):
                _MAIN = w
                return w
    return None


class _ResponsiveBar(QWidget):
    """A bar that reports its own width to a callback on every resize."""

    on_resize = None

    def resizeEvent(self, event) -> None:  # noqa: N802 — Qt naming
        super().resizeEvent(event)
        if callable(self.on_resize):
            self.on_resize(event.size().width())


class ConnectionConfigPanel(QWidget):
    """Compact, read-only connection inspector with the existing full editor."""

    connectRequested = Signal(str)
    editRequested = Signal(str)
    checkRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("configPanel")
        self.setMinimumWidth(220)
        self.setMaximumWidth(360)
        self._classic_mode = False
        self._session_id = ""
        self._check_supported = False
        self._fields: dict[str, QLineEdit] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QWidget()
        header.setObjectName("configHeader")
        header_layout = QVBoxLayout(header)
        self._header_layout = header_layout
        header_layout.setContentsMargins(11, 11, 11, 9)
        header_layout.setSpacing(3)

        self._eyebrow = QLabel("CONNECTION CONFIG")
        self._eyebrow.setObjectName("configEyebrow")
        header_layout.addWidget(self._eyebrow)

        self._title = QLabel("No connection selected")
        self._title.setObjectName("configTitle")
        self._title.setWordWrap(True)
        self._title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        header_layout.addWidget(self._title)

        self._summary = QLabel("Select a saved connection from the tree.")
        self._summary.setObjectName("configSummary")
        self._summary.setWordWrap(True)
        header_layout.addWidget(self._summary)
        root.addWidget(header)

        divider = QFrame()
        divider.setObjectName("configDivider")
        divider.setFrameShape(QFrame.Shape.HLine)
        root.addWidget(divider)

        self._ping_row = QWidget()
        self._ping_row.setObjectName("configReachability")
        ping_layout = QHBoxLayout(self._ping_row)
        ping_layout.setContentsMargins(8, 5, 6, 5)
        ping_layout.setSpacing(6)
        ping_label = QLabel("Status")
        ping_label.setObjectName("configPingLabel")
        ping_layout.addWidget(ping_label)
        self._ping_chip = StateChip("Not checked", "fg_dim")
        self._ping_chip.setAccessibleName("Connection reachability status")
        self._ping_chip.setToolTip("Run a lightweight SSH or RDP protocol check; no credentials are sent.")
        ping_layout.addWidget(self._ping_chip, 1)
        self._ping_button = QPushButton("Check")
        self._ping_button.setObjectName("configPingButton")
        self._ping_button.setIcon(icon("connect"))
        self._ping_button.setIconSize(QSize(13, 13))
        self._ping_button.setFixedHeight(24)
        self._ping_button.setToolTip("Run an SSH banner or RDP negotiation check; no credentials are sent.")
        self._ping_button.setAccessibleName("Check connection reachability")
        self._ping_button.clicked.connect(self._check_selected)
        ping_layout.addWidget(self._ping_button)
        root.addWidget(self._ping_row)

        fields_widget = QWidget()
        fields_widget.setObjectName("configForm")
        form = QFormLayout(fields_widget)
        self._form_layout = form
        form.setContentsMargins(10, 11, 10, 8)
        form.setHorizontalSpacing(8)
        form.setVerticalSpacing(7)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        for key, label_text in (
            ("name", "Name"),
            ("host", "Host"),
            ("port", "Port"),
            ("user", "Username"),
            ("password", "Password protected"),
            ("protocol", "Protocol"),
            ("display", "Display"),
        ):
            label = QLabel(label_text)
            label.setObjectName("configFieldLabel")
            label.setMinimumWidth(56)
            field = QLineEdit()
            field.setObjectName("configValue")
            field.setReadOnly(True)
            field.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            field.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
            field.setMinimumHeight(26)
            field.setAccessibleName(label_text)
            if key == "password":
                field.setEchoMode(QLineEdit.EchoMode.Password)
            form.addRow(label, field)
            self._fields[key] = field
        root.addWidget(fields_widget)
        root.addStretch(1)

        actions = QWidget()
        actions.setObjectName("configActions")
        actions_layout = QHBoxLayout(actions)
        self._actions_layout = actions_layout
        actions_layout.setContentsMargins(10, 8, 10, 8)
        actions_layout.setSpacing(6)

        self._connect_button = QPushButton("Connect")
        self._connect_button.setObjectName("configConnect")
        self._connect_button.setIcon(icon("connect"))
        self._connect_button.setToolTip("Open this connection in a new session tab")
        self._connect_button.clicked.connect(self._connect_selected)
        actions_layout.addWidget(self._connect_button, 1)

        self._edit_button = QPushButton("Edit…")
        self._edit_button.setObjectName("configEdit")
        self._edit_button.setIcon(icon("edit"))
        self._edit_button.setToolTip("Edit advanced connection settings")
        self._edit_button.clicked.connect(self._edit_selected)
        actions_layout.addWidget(self._edit_button)
        root.addWidget(actions)

        self._hint = QLabel("Double-click a connection to open it in a new tab.")
        self._hint.setObjectName("configHint")
        self._hint.setWordWrap(True)
        self._hint.setContentsMargins(10, 0, 10, 10)
        root.addWidget(self._hint)
        self.set_session(None)

    def set_session(self, session: Session | None) -> None:
        """Show properties without duplicating or bypassing session-edit logic."""
        self._session_id = session.id if session is not None else ""
        if session is None:
            self._title.setText("No connection selected")
            self._summary.setText("Select a saved connection from the tree.")
            values = {key: "" for key in self._fields}
            password_placeholder = "Not saved"
            password_tip = "No saved connection is selected."
        else:
            protocol = (session.protocol or "ssh").lower()
            self._title.setText(session.display_name())
            self._summary.setText(f"{protocol.upper()}  ·  {session.target()}")
            if session.group:
                self._summary.setText(f"{self._summary.text()}  ·  {session.group}")
            local = protocol == "local"
            port = str(session.port or default_port_for(protocol)) if not local else ""
            if protocol == "rdp":
                if session.rdp_fullscreen:
                    display = "Fullscreen"
                elif session.rdp_fit_screen:
                    display = "Fit to window"
                else:
                    display = f"{session.rdp_width} × {session.rdp_height}"
            elif local:
                display = "Local terminal"
            else:
                display = "SSH terminal"
            values = {
                "name": session.display_name(),
                "host": session.host if not local else "Local machine",
                "port": port,
                "user": session.username if not local else "Current user",
                # Never place the saved secret itself in this read-only inspector.
                "password": "password" if session.password and not local else "",
                "protocol": protocol.upper(),
                "display": display,
            }
            password_placeholder = "Not applicable" if local else "Prompt at connect"
            password_tip = (
                "A password is saved for this connection. Edit the session to change it."
                if session.password and not local
                else "No password is saved; authentication is handled when connecting."
            )

        for key, field in self._fields.items():
            field.setText(values.get(key, ""))
            field.setPlaceholderText("—")
            field.setToolTip(field.text())
        self._fields["password"].setPlaceholderText(password_placeholder)
        self._fields["password"].setToolTip(password_tip)
        self._connect_button.setEnabled(session is not None)
        self._edit_button.setEnabled(session is not None)
        protocol = (session.protocol or "ssh").lower() if session is not None else ""
        self._check_supported = session is not None and protocol in {"ssh", "rdp"}
        self._ping_button.setEnabled(self._check_supported)
        self._ping_button.setText("Check")
        self._ping_chip.set_color("fg_dim")
        if session is None:
            self._ping_button.setToolTip("Select a saved SSH or RDP connection to check reachability.")
        elif protocol == "local":
            self._ping_button.setToolTip("Local sessions do not have a remote endpoint to check.")
        elif self._check_supported:
            self._ping_button.setToolTip(
                f"Probe the {protocol.upper()} endpoint; no credentials are sent."
            )
        else:
            self._ping_button.setToolTip(
                f"Reachability checks are not available for {protocol.upper()} sessions."
            )

        if session is None:
            self._ping_chip.setText("Not checked")
            self._ping_chip.setToolTip("Select a saved SSH or RDP connection to check reachability.")
        elif protocol == "local":
            self._ping_chip.setText("Local")
            self._ping_chip.setToolTip("Local sessions do not have a remote endpoint to check.")
        elif not self._check_supported:
            self._ping_chip.setText("Unsupported")
            self._ping_chip.setToolTip(f"Reachability checks are not available for {protocol.upper()} sessions.")
        else:
            self._ping_chip.setText("Not checked")
            self._ping_chip.setToolTip(
                f"Check {session.host}:{session.port or default_port_for(protocol)}; no credentials are sent."
            )

    def set_checking(self) -> None:
        """Show an in-flight reachability check without blocking the window."""
        self._ping_chip.set_color("info")
        self._ping_chip.setText("Checking…")
        self._ping_chip.setToolTip("Testing the SSH or RDP endpoint in the background.")
        self._ping_button.setText("Checking…")
        self._ping_button.setEnabled(False)

    def set_check_result(self, result: SessionCheckResult) -> None:
        """Present a protocol-aware latency/reachability result."""
        self._ping_button.setText("Check")
        self._ping_button.setEnabled(self._check_supported)
        if result.ok:
            latency = result.summary.rsplit("—", 1)[-1].strip() if "—" in result.summary else ""
            self._ping_chip.set_color("good")
            self._ping_chip.setText(f"Reachable · {latency}" if "ms" in latency else "Available")
        else:
            self._ping_chip.set_color("bad")
            self._ping_chip.setText("Check failed")
        self._ping_chip.setToolTip("\n".join(part for part in (result.summary, result.details) if part))

    def _check_selected(self) -> None:
        if self._session_id and self._check_supported and self._ping_button.isEnabled():
            self.checkRequested.emit(self._session_id)

    def set_classic_mode(self, classic: bool) -> None:
        """Use compact property-grid spacing with mRemoteNG-style chrome."""
        classic = bool(classic)
        if classic == self._classic_mode:
            return
        self._classic_mode = classic
        self.setMinimumWidth(220)
        self.setMaximumWidth(360)
        self._eyebrow.setText("Config" if classic else "CONNECTION CONFIG")
        self._title.setVisible(True)
        self._summary.setVisible(True)
        self.setProperty("classic", classic)
        if classic:
            self._header_layout.setContentsMargins(7, 4, 7, 3)
            self._ping_row.layout().setContentsMargins(6, 3, 6, 3)
            self._form_layout.setContentsMargins(6, 4, 6, 4)
            self._form_layout.setVerticalSpacing(2)
            self._actions_layout.setContentsMargins(6, 4, 6, 4)
            self._hint.setContentsMargins(6, 0, 6, 5)
            for field in self._fields.values():
                field.setMinimumHeight(19)
        else:
            self._header_layout.setContentsMargins(11, 11, 11, 9)
            self._ping_row.layout().setContentsMargins(8, 5, 6, 5)
            self._form_layout.setContentsMargins(10, 11, 10, 8)
            self._form_layout.setVerticalSpacing(7)
            self._actions_layout.setContentsMargins(10, 8, 10, 8)
            self._hint.setContentsMargins(10, 0, 10, 10)
            for field in self._fields.values():
                field.setMinimumHeight(26)
        style = self.style()
        style.unpolish(self)
        style.polish(self)
        self.update()

    def refresh_theme(self) -> None:
        """Refresh icons after a live palette change."""
        self._connect_button.setIcon(icon("connect"))
        self._edit_button.setIcon(icon("edit"))
        self._ping_button.setIcon(icon("connect"))
        self._ping_chip.refresh_theme()

    def _connect_selected(self) -> None:
        if self._session_id:
            self.connectRequested.emit(self._session_id)

    def _edit_selected(self) -> None:
        if self._session_id:
            self.editRequested.emit(self._session_id)


class SessionTab(QWidget):
    """One tab: hosts a SessionController with a modern, distinct header.

    Design goals (beyond theme colours):
    - Header and all controls live in a distinct surface (panel) that never
      uses terminal colours, so the terminal area is visually isolated.
    - Each tab has a clearly visible, labelled Close button that fully clears
      session state on click.
    - Professional spacing, rounded controls, and clear visual hierarchy.
    """

    def __init__(self, controller: SessionController, main: MainWindow) -> None:
        super().__init__()
        self.controller = controller
        self.main = main
        self._custom_title: str | None = None
        self._toolbar_visible = True
        self._is_closing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # ── Modern session header — distinct surface from terminal ──
        header = _ResponsiveBar()
        self._session_header = header
        header.setObjectName("sessionHeader")
        header.setMinimumHeight(46)
        header.setMaximumHeight(46)
        h = QHBoxLayout(header)
        h.setContentsMargins(14, 6, 12, 6)
        h.setSpacing(10)

        # Left: status + session identity
        left_wrap = QWidget()
        left_wrap.setObjectName("sessionHeaderLeft")
        left_l = QHBoxLayout(left_wrap)
        left_l.setContentsMargins(0, 0, 0, 0)
        left_l.setSpacing(8)

        defn_obj = getattr(controller, "definition", None) or getattr(controller, "defn", None)
        proto_str = (getattr(defn_obj, "protocol", "") or "ssh").upper()
        self.proto_chip = QLabel(proto_str)
        self.proto_chip.setObjectName("protoChip")
        left_l.addWidget(self.proto_chip)

        self.chip = StateChip("connecting", "info")
        left_l.addWidget(self.chip)

        self.btn_chip_close = QToolButton()
        self.btn_chip_close.setObjectName("chipCloseBtn")
        self.btn_chip_close.setText("✕")
        self.btn_chip_close.setAutoRaise(True)
        self.btn_chip_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_chip_close.setToolTip("Close / stop this connection")
        self.btn_chip_close.clicked.connect(lambda: self.controller.stop("stopped by user"))
        left_l.addWidget(self.btn_chip_close)

        self.rec_chip = StateChip("● REC", "bad")
        self.rec_chip.setVisible(False)
        self.rec_chip.setToolTip("Logging active session output to file")
        left_l.addWidget(self.rec_chip)

        self.multi_chip = StateChip("BROADCAST", "warn")
        self.multi_chip.setVisible(False)
        self.multi_chip.setToolTip("Typing here is sent to every connected shell tab")
        left_l.addWidget(self.multi_chip)

        sep_left = QFrame()
        sep_left.setObjectName("sessionSep")
        sep_left.setFrameShape(QFrame.Shape.VLine)
        sep_left.setFixedWidth(1)
        sep_left.setFixedHeight(16)
        left_l.addWidget(sep_left)

        # Elides rather than widening the header: the action buttons keep
        # their full labels at every window width.
        self.info = ElidedLabel("")
        self.info.setObjectName("sessionInfo")
        left_l.addWidget(self.info, 1)

        grp_str = getattr(defn_obj, "group", "") or ""
        if grp_str:
            grp_lbl = QLabel(grp_str)
            grp_lbl.setObjectName("protoChip")
            grp_lbl.setToolTip(f"Folder: {grp_str}")
            left_l.addWidget(grp_lbl)
        else:
            grp_lbl = None
        self._grp_chip = grp_lbl

        h.addWidget(left_wrap, 1)

        # Right: actions + clearly visible Close
        actions_wrap = QWidget()
        actions_wrap.setObjectName("sessionActions")
        ah = QHBoxLayout(actions_wrap)
        ah.setContentsMargins(0, 0, 0, 0)
        ah.setSpacing(8)

        self._themed_buttons: list[tuple[QPushButton, str, str | None]] = []

        def make_action_btn(text, icon_name, tip, cb, primary=False):
            b = QPushButton(text)
            if icon_name:
                b.setIcon(icon(icon_name, palette()["fg_dim"] if not primary else palette()["accent_text"]))
                self._themed_buttons.append((b, icon_name, None))
            b.setObjectName("sessionActionPrimary" if primary else "sessionAction")
            b.setToolTip(tip)
            b.clicked.connect(cb)
            b.setFixedHeight(30)
            b.setIconSize(QSize(16, 16))
            # Size to content: a fixed floor narrower than the label clips
            # ("Monito…"), which reads as a bug.
            b.setMinimumWidth(b.sizeHint().width())
            return b

        # State-aware Stop / Reconnect — primary action
        self.btn_reconnect = QPushButton("Stop")
        self.btn_reconnect.setIcon(icon("stop", palette()["accent_text"]))
        self.btn_reconnect.setObjectName("sessionActionPrimary")
        self.btn_reconnect.clicked.connect(self._on_action_btn)
        self.btn_reconnect.setVisible(False)
        self.btn_reconnect.setFixedHeight(30)
        self.btn_reconnect.setMinimumWidth(84)
        self.btn_reconnect.setIconSize(QSize(14, 14))
        ah.addWidget(self.btn_reconnect)

        caps = controller.capabilities()

        if caps.sftp:
            b = make_action_btn("Files", "folder", "Browse remote files (SFTP)", controller.open_sftp)
            ah.addWidget(b)

        # SSH sessions expose live host stats from the tab header, where the
        # user already looks for Files/Tunnels.
        if hasattr(controller, "exec_command"):
            b = make_action_btn(
                "Monitor", "server",
                "Live CPU, memory, disk and network of this host (Ctrl+Shift+M)",
                self._open_monitor,
            )
            ah.addWidget(b)

        # Separator between actions and Close — visual grouping
        sep = QFrame()
        sep.setObjectName("sessionSep")
        sep.setFrameShape(QFrame.Shape.VLine)
        sep.setFixedWidth(1)
        sep.setFixedHeight(22)
        ah.addWidget(sep)

        # Clearly visible Close — labelled, not just an icon (modern professional)
        close_btn = QPushButton("Close")
        close_btn.setIcon(icon("close"))
        self._themed_buttons.append((close_btn, "close", None))
        close_btn.setObjectName("sessionClose")
        close_btn.setToolTip("Close this session and clear all related data")
        close_btn.setAccessibleName("Close session")
        close_btn.setAccessibleDescription("Close this session tab and clear all related data")
        close_btn.setStatusTip("Close this session and clear all related data")
        close_btn.setFixedHeight(30)
        close_btn.setIconSize(QSize(14, 14))
        close_btn.clicked.connect(self._request_close)
        ah.addWidget(close_btn)
        self._close_btn = close_btn

        h.addWidget(actions_wrap)

        # Narrow windows drop the optional folder chip first, then the long
        # connection metadata — the identity and the actions never move.
        header.on_resize = lambda width: (
            self._grp_chip is not None and self._grp_chip.setVisible(width >= 720)
        ) or self.info.setVisible(width >= 420)
        header.setMinimumWidth(320)

        layout.addWidget(header)

        # Divider — crisp separation between controls and terminal
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setObjectName("sessionDivider")
        line.setFixedHeight(1)
        self._session_divider = line
        layout.addWidget(line)

        # Terminal container — distinct, isolated surface
        self._term_container = QWidget()
        self._term_container.setObjectName("terminalContainer")
        tc_l = QVBoxLayout(self._term_container)
        tc_l.setContentsMargins(0, 0, 0, 0)
        tc_l.setSpacing(0)
        self._content = controller.widget()
        self._content.setObjectName("terminalContent")
        tc_l.addWidget(self._content, 1)
        layout.addWidget(self._term_container, 1)

        widget_changed = getattr(controller, "widgetChanged", None)
        if widget_changed is not None:
            widget_changed.connect(self._swap_content)

        controller.stateChanged.connect(self._on_state)
        controller.statusInfo.connect(self._on_status)
        controller.finished.connect(self._on_finished)
        controller.reconnectScheduled.connect(self._on_reconnect_scheduled)
        self._apply_visual_mode()

    def _apply_visual_mode(self) -> None:
        """Use native compact tabs in the mRemoteNG workspace."""
        classic = theme.is_classic_theme()
        self._session_header.setVisible(not classic)
        self._session_divider.setVisible(not classic)

    def set_broadcast(self, enabled: bool) -> None:
        """Show/hide the broadcast badge for MultiExec mode."""
        self.multi_chip.setVisible(bool(enabled))

    def _request_close(self) -> None:
        """User pressed the prominent Close button in the header."""
        if self._is_closing:
            return
        idx = self.main.tabs.indexOf(self)
        if idx >= 0:
            self.main.close_tab(idx)

    def cleanup_session_state(self) -> None:
        """Fully clear all session-related data to prevent mixing or leaks.

        Called during tab close to ensure no terminal colours, buffers,
        or state leak into other sessions.
        """
        if self._is_closing:
            return
        self._is_closing = True
        try:
            # Stop logging
            term = getattr(self.controller, "term", None)
            if term is not None:
                if hasattr(term, "stop_logging"):
                    try:
                        term.stop_logging()
                    except Exception:
                        pass
                if hasattr(term, "clear_scrollback"):
                    try:
                        term.clear_scrollback()
                    except Exception:
                        pass
            # Clear info label to remove any terminal-influenced text
            if hasattr(self, "info"):
                self.info.clear()
            # Hide chips
            if hasattr(self, "rec_chip"):
                self.rec_chip.setVisible(False)
        except Exception:
            pass

    def _swap_content(self) -> None:
        old = self._content
        if old is None:
            return
        # Content lives inside the terminal container for visual isolation
        container_layout = self._term_container.layout()
        if container_layout is not None:
            container_layout.removeWidget(old)
        old.hide()
        old.setParent(None)
        self._content = self.controller.widget()
        self._content.setObjectName("terminalContent")
        if container_layout is not None:
            container_layout.addWidget(self._content, 1)
        self._content.show()

    def _open_monitor(self) -> None:
        self.main.open_remote_monitor_for(self.controller)

    def _on_action_btn(self) -> None:
        if self.controller.state() == SessionState.CONNECTED:
            self.controller.stop("stopped by user")
        else:
            self.controller.request_reconnect()

    def _refresh_theme(self) -> None:
        """Re-tint header icons/chips after a live theme switch."""
        pal = palette()
        self.chip.refresh_theme()
        self.rec_chip.refresh_theme()
        self.multi_chip.refresh_theme()
        for btn, icon_name, tint_key in self._themed_buttons:
            tint = pal.get(tint_key) if tint_key else None
            btn.setIcon(icon(icon_name, tint))
        # Re-runs chip colour, button icon and visibility — idempotent.
        self._on_state(self.controller.state())
        self._apply_visual_mode()

    def _on_state(self, state: str) -> None:
        pal = palette()
        self.chip.setText((state or "").upper())
        self.chip.set_color(STATE_COLORS.get(state, "fg_dim"))
        self.btn_chip_close.setVisible(
            state in (SessionState.CONNECTING, SessionState.CONNECTED, SessionState.RECONNECTING)
        )
        visible = state in (SessionState.CONNECTED, SessionState.CLOSED, SessionState.FAILED)
        if visible and not self.btn_reconnect.isVisible():
            # first live connection: pulse the state chip once
            if state == SessionState.CONNECTED:
                pulse(self.chip)
        self.btn_reconnect.setVisible(visible)
        if state == SessionState.CONNECTED:
            self.btn_reconnect.setText("Stop")
            self.btn_reconnect.setIcon(icon("stop", pal["accent_text"]))
            self.btn_reconnect.setToolTip("Stop this session")
        else:
            self.btn_reconnect.setText("Reconnect")
            self.btn_reconnect.setIcon(icon("connect", pal["accent_text"]))
            self.btn_reconnect.setToolTip("Reconnect this session")

    def _on_status(self, info: dict) -> None:
        if "connected" in info:
            c = info["connected"]
            user = c.get("username", "")
            host = c.get("host", "")
            cipher = c.get("cipher", "")
            ver = c.get("remote_version", "").split("\n")[0] if c.get("remote_version") else ""
            parts = []
            if user and host:
                parts.append(f"{user}@{host}")
            elif host:
                parts.append(host)
            if cipher:
                parts.append(cipher)
            if ver:
                parts.append(ver[:32])
            self.info.setText("  ·  ".join(parts))
        if "status_text" in info and info["status_text"]:
            self.chip.setText(info["status_text"][:40])
        if info.get("error"):
            self.info.setText(str(info["error"]))

    def _on_reconnect_scheduled(self, attempt: int, delay: float) -> None:
        self.chip.setText(f"reconnecting #{attempt} in {delay:.1f}s")
        self.chip.set_color("warn")

    def _on_finished(self, reason: str) -> None:
        self.chip.setText("closed")
        self.chip.set_color("fg_dim")
        self.btn_reconnect.setVisible(True)
        if reason and "user" not in reason:
            self.info.setText(reason)


class MainWindow(DashboardMixin, MainActionsMixin, QMainWindow):
    def __init__(self, ctx: SessionContext) -> None:
        super().__init__()
        global _MAIN
        _MAIN = self
        self.ctx = ctx
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(icon("logo"))
        self.resize(1380, 880)
        # Small enough for half-screen / laptop-split use; the dashboard
        # tiles flow-wrap and the sidebar can be dragged narrower.
        self.setMinimumSize(880, 540)
        self.controllers: dict[int, SessionTab] = {}
        # MultiExec: broadcast input from any shell tab to all connected ones.
        self._broadcast_input = False
        # Last "connected" info per controller, for the status-bar summary.
        self._last_connected_info: dict[int, dict] = {}
        self._connection_check_generation = 0
        self._connection_check_relay = _ConnectionCheckRelay(self)
        self._connection_check_relay.completed.connect(self._on_connection_check_result)
        geometry = ctx.settings.geometry if isinstance(ctx.settings.geometry, dict) else {}
        try:
            saved_config_width = int(geometry.get("config_panel_width", 280))
        except (TypeError, ValueError):
            saved_config_width = 280
        self._config_panel_width = max(220, min(360, saved_config_width))
        # Preferred visibility (View toggle / saved setting). While a session
        # tab is open the panel auto-hides so the VM gets the full width; the
        # preference is restored when the last tab closes.
        self._config_panel_preferred_visible = bool(geometry.get("config_panel_visible", True))
        self._config_panel_auto_hidden = False
        # Open (non-modal) tool dialogs keyed by controller id — reuse instead
        # of stacking a new window on every click.
        self._tool_dialogs: dict[tuple[int, str], QWidget] = {}
        self._deferred_close_tabs: set[int] = set()
        self._shutdown_retry_pending = False

        self._build_menu()
        self._build_toolbar()
        self._build_body()
        self._build_status_bar()
        self._bind_shortcuts()
        self._setup_tray()
        # Live theme switches re-tint icons and palette-baked chrome.
        theme.add_theme_changed_callback(self._refresh_theme)
        # The window can be deleted without closeEvent (deleteLater, tests,
        # teardown).  Drop the global callback with the C++ object, otherwise a
        # later theme switch fires it on a deleted window and raises.
        self.destroyed.connect(self._on_destroyed_remove_theme_callback)

        self._lock_timer = QTimer(self)
        self._lock_timer.setInterval(30_000)
        self._lock_timer.timeout.connect(self._autolock)
        self._lock_timer.start()

        geo = ctx.settings.geometry
        if isinstance(geo, dict) and geo.get("size"):
            try:
                w, h = int(geo["size"][0]), int(geo["size"][1])
                if w >= 400 and h >= 300:
                    self.resize(QSize(w, h))
                if geo.get("pos"):
                    self.move(QPoint(int(geo["pos"][0]), int(geo["pos"][1])))
                if geo.get("maximized"):
                    self.showMaximized()
            except (TypeError, ValueError, KeyError, IndexError):
                pass

    # ------------------------------------------------------------------


    def _build_body(self) -> None:
        self.main_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.main_splitter.setHandleWidth(4)

        self.sidebar = SessionTree(self.ctx.store, settings=self.ctx.settings)
        self.sidebar_dock = QWidget()
        self.sidebar_dock.setObjectName("sidebarDock")
        sidebar_layout = QVBoxLayout(self.sidebar_dock)
        sidebar_layout.setContentsMargins(0, 0, 0, 0)
        sidebar_layout.setSpacing(0)
        self.sidebar_splitter = QSplitter(Qt.Orientation.Vertical, self.sidebar_dock)
        self.sidebar_splitter.setObjectName("sidebarStack")
        self.sidebar_splitter.setHandleWidth(4)
        self.sidebar_splitter.addWidget(self.sidebar)
        self.sidebar_splitter.setStretchFactor(0, 3)
        sidebar_layout.addWidget(self.sidebar_splitter)
        self.main_splitter.addWidget(self.sidebar_dock)

        # Center tabbed container
        tabs_wrap = QWidget()
        tabs_wrap.setObjectName("workArea")
        tl = QVBoxLayout(tabs_wrap)
        tl.setContentsMargins(0, 2, 4, 4)
        tl.setSpacing(0)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("sessionTabs")
        self.tabs.setTabPosition(QTabWidget.TabPosition.North)
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        # Framed session tabs keep the workspace's active connection distinct.
        self.tabs.setDocumentMode(False)
        # Content-sized tabs, not stretched to fill the strip:
        # besides looking right, the leftover strip space is what you grab to
        # drag the whole tab strip to another edge (see _setup_docking).
        # NB: setDocumentMode() above re-enables expanding, so this must stay
        # *after* it.
        self.tabs.tabBar().setExpanding(False)
        # Keep Qt's overflow scroller enabled: tab labels remain readable when
        # a power user has many sessions open instead of shrinking indefinitely.
        self.tabs.tabBar().setUsesScrollButtons(True)
        self.tabs.tabBar().setAccessibleName("Open session tabs")
        self.tabs.setAccessibleName("Session workspace")
        self.tabs.setElideMode(Qt.TextElideMode.ElideRight)
        # Protocol badges render on a 16px tile
        self.tabs.setIconSize(QSize(16, 16))

        # Tab bar context menu
        self.tabs.tabBar().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabs.tabBar().customContextMenuRequested.connect(self._tab_context_menu)
        # Double-click a tab to rename it (matches the context-menu action)
        self.tabs.tabBarDoubleClicked.connect(
            lambda idx: (self.tabs.setCurrentIndex(idx), self._rename_current_tab())
        )

        # Corner buttons — session count + quick actions (modern, distinct)
        corner = QWidget()
        corner.setObjectName("tabCorner")
        cl = QHBoxLayout(corner)
        cl.setContentsMargins(6, 4, 6, 2)
        cl.setSpacing(4)

        # Session count indicator
        self._tab_count_label = QLabel("0")
        self._tab_count_label.setObjectName("tabCount")
        self._tab_count_label.setFixedHeight(18)
        self._tab_count_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._tab_count_label.setToolTip("Number of open sessions")
        self._tab_count_label.setAccessibleName("Open session count")
        cl.addWidget(self._tab_count_label)

        self._themed_corner_buttons: list[tuple[QPushButton, str]] = []

        def corner_button(icon_name: str, tip: str, cb) -> QPushButton:
            b = QPushButton()
            b.setIcon(icon(icon_name))
            self._themed_corner_buttons.append((b, icon_name))
            b.setObjectName("ghost")
            b.setProperty("iconOnly", True)  # square variant: no min-width
            b.setStyleSheet("min-width: 0px; max-width: 26px; min-height: 0px; padding: 0px;")
            b.setToolTip(tip)
            b.setAccessibleName(tip.split(" (")[0])
            b.setStatusTip(tip)
            b.setFixedSize(26, 26)
            b.setIconSize(QSize(16, 16))
            b.clicked.connect(cb)
            return b

        cl.addWidget(corner_button("plus", "New session (Ctrl+N)", self.new_session))
        cl.addWidget(corner_button("console", "Local terminal (Ctrl+Shift+T)", self.open_local_terminal))
        cl.addWidget(corner_button("gear", "Settings (Ctrl+,)", self.open_settings))

        # Dock grip for the session tab strip — drag it to the top, left or
        # right edge (main_window wires the drag). The empty part of the tab
        # bar works too.
        self._tabs_grip = QPushButton()
        self._tabs_grip.setObjectName("dockGrip")
        self._tabs_grip.setProperty("iconOnly", True)
        self._tabs_grip.setStyleSheet("min-width: 0px; max-width: 24px; min-height: 0px; padding: 0px;")
        self._tabs_grip.setIcon(icon("grip"))
        self._tabs_grip.setIconSize(QSize(14, 14))
        self._tabs_grip.setFixedSize(24, 24)
        self._tabs_grip.setCursor(Qt.CursorShape.OpenHandCursor)
        self._tabs_grip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._tabs_grip.setToolTip(
            "Drag to move the session tab strip to the top, left or right edge"
        )
        cl.addWidget(self._tabs_grip)

        # The corner widget is the session counter + quick action buttons.
        # QTabWidget only paints a corner for a horizontal strip, so when the
        # strip docks to a side the same widget moves onto a one-row bar above
        # it (see _relayout_tab_corner) instead of disappearing.
        self._tab_corner = corner
        self._corner_row = QWidget()
        self._corner_row.setObjectName("tabCornerBar")
        self._corner_layout = QHBoxLayout(self._corner_row)
        self._corner_layout.setContentsMargins(4, 2, 4, 2)
        self._corner_layout.setSpacing(2)
        self._corner_row.setVisible(False)

        self.tabs.setCornerWidget(corner, Qt.Corner.TopRightCorner)

        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(self._tab_changed)

        # Dashboard — compact welcome: quick connect, actions, recents
        self._empty = self._build_dashboard()

        self._tabs_container = QWidget()
        tcl = QVBoxLayout(self._tabs_container)
        tcl.setContentsMargins(0, 0, 0, 0)
        tcl.setSpacing(0)
        tcl.addWidget(self._corner_row, 0)
        tcl.addWidget(self.tabs, 1)

        self._center_stack = QWidget()
        csl = QVBoxLayout(self._center_stack)
        csl.setContentsMargins(0, 0, 0, 0)
        csl.setSpacing(0)
        csl.addWidget(self._empty, 1)
        self._blank_workspace = QWidget()
        self._blank_workspace.setObjectName("blankWorkspace")
        csl.addWidget(self._blank_workspace, 1)
        csl.addWidget(self._tabs_container, 1)
        self._center_layout = csl
        self._empty.setVisible(True)
        self._blank_workspace.setVisible(False)
        self._tabs_container.setVisible(False)

        tl.addWidget(self._center_stack, 1)
        # MobaXterm-style live monitoring strip, visible for SSH sessions only.
        self.monitor_bar = MonitorBar()
        self.monitor_bar.openDetails.connect(
            lambda: self.open_remote_monitor_for(self.monitor_bar.controller())
        )
        tl.addWidget(self.monitor_bar, 0)

        # Right-side mRemoteNG-style property inspector. Nesting the work
        # area keeps the existing left/right Connections docking behavior
        # intact while presenting the requested three-column workbench.
        self.content_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.content_splitter.setObjectName("contentSplitter")
        self.content_splitter.setHandleWidth(4)
        self.content_splitter.setChildrenCollapsible(False)
        self.content_splitter.setCollapsible(0, False)
        self.content_splitter.setCollapsible(1, False)
        self.content_splitter.addWidget(tabs_wrap)
        self.config_panel = ConnectionConfigPanel()
        self.content_splitter.addWidget(self.config_panel)
        self.content_splitter.setStretchFactor(0, 1)
        self.content_splitter.setStretchFactor(1, 0)
        self.content_splitter.setSizes([840, self._config_panel_width])
        self.content_splitter.splitterMoved.connect(self._on_content_splitter_moved)
        self.main_splitter.addWidget(self.content_splitter)

        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setSizes([240, 1100])

        self.setCentralWidget(self.main_splitter)
        self.notifications_dock = self._build_notifications_dock()
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.notifications_dock)
        self.resizeDocks([self.notifications_dock], [150], Qt.Orientation.Vertical)
        saved_notifications_height = self.ctx.settings.geometry.get("notifications_height")
        if isinstance(saved_notifications_height, int) and 90 <= saved_notifications_height <= 600:
            self.resizeDocks(
                [self.notifications_dock], [saved_notifications_height], Qt.Orientation.Vertical
            )
        self._notification_relay = _NotificationRelay(self)
        self._notification_relay.notification.connect(
            self._append_notification, Qt.ConnectionType.QueuedConnection
        )
        self._unsubscribe_notifications = self.ctx.bus.subscribe(
            "session/connected",
            lambda payload: self._notification_relay.notification.emit("Connected", dict(payload)),
        )
        self._notifications_preferred_visible = self._act_notifications.isChecked()
        self.notifications_dock.visibilityChanged.connect(self._sync_notifications_action)
        self._notifications_pin_btn.clicked.connect(
            lambda docked: self.notifications_dock.setFloating(not docked)
        )
        self.notifications_dock.topLevelChanged.connect(
            lambda floating: self._notifications_pin_btn.setChecked(not floating)
        )
        self._notifications_close_btn.clicked.connect(self._close_notifications)
        self._act_notifications.toggled.connect(self._on_notifications_toggled)
        self._act_config_panel.toggled.connect(self._toggle_config_panel)
        if not self._act_config_panel.isChecked():
            self._toggle_config_panel(False)

        # Sidebar events
        self.sidebar.connectRequested.connect(self.connect_session)
        self.sidebar.selectionChanged.connect(self._connection_selected)
        self.config_panel.connectRequested.connect(self.connect_session)
        self.config_panel.editRequested.connect(self.edit_session)
        self.config_panel.checkRequested.connect(self._start_connection_check)
        self.sidebar.editRequested.connect(self.edit_session)
        self.sidebar.duplicateRequested.connect(lambda sid: (self.ctx.store.duplicate(sid), self.sidebar.reload()))
        self.sidebar.deleteRequested.connect(self._delete_session)
        self.sidebar.sftpRequested.connect(self._connect_and_sftp)
        self.sidebar.newSessionRequested.connect(self.new_session)
        self.sidebar.newFolderRequested.connect(self.sidebar.prompt_new_folder)
        self.sidebar.localTerminalRequested.connect(self.open_local_terminal)
        # MobaXterm sidebar chrome: rail chevron collapses the panel (the
        # Ctrl+B path — pass False explicitly so the signal never *toggles*);
        # the top-of-panel quick-connect box shares the toolbar's parse path.
        self.sidebar.collapseRequested.connect(lambda: self._toggle_sidebar(False))
        self.sidebar.quickConnectRequested.connect(
            lambda: self._quick_connect_from(self.sidebar.side_quick)
        )
        # Tools page — the pane mirrors the Tools menu (MobaXterm's Tools tab).
        self.sidebar.networkToolsRequested.connect(self.open_network_tools)
        self.sidebar.keyUtilityRequested.connect(self.open_key_utility)
        self.sidebar.rdpServerRequested.connect(self.open_rdp_server_manager)
        self.sidebar.paletteRequested.connect(self.open_command_palette)
        self.sidebar.settingsRequested.connect(self.open_settings)

        # Track manual splitter drag so the sidebar width survives a
        # hide/show toggle and persists across restarts.
        self.main_splitter.splitterMoved.connect(self._on_splitter_moved)

        # Restore sidebar state (persistence) then sync the checkable actions.
        # "checked" on the toggle actions means the sidebar is *visible*.
        self._last_sidebar_width = 260
        saved_w = self.ctx.settings.geometry.get("sidebar_width")
        if isinstance(saved_w, int) and 150 <= saved_w <= 480:
            self._last_sidebar_width = saved_w
        self._sidebar_collapsed = bool(self.ctx.settings.geometry.get("sidebar_collapsed", False))
        self._sidebar_side = (
            "right"
            if str(self.ctx.settings.geometry.get("sidebar_side", "left")).lower().startswith("r")
            else "left"
        )
        self.main_splitter.setSizes(
            [0 if self._sidebar_collapsed else self._last_sidebar_width, 1200]
        )
        self._sync_sidebar_actions()

        # Keep the workbench as a resizable three-column layout in every theme;
        # themes adjust chrome density and colour, not where core controls live.
        self._apply_workspace_layout()

        # Mouse-driven docking (edges + grips) and the saved tab strip edge.
        self._setup_docking()

    def _build_notifications_dock(self) -> QDockWidget:
        """Build the resizable bottom Notifications panel from the reference UI."""
        dock = QDockWidget("Notifications", self)
        dock.setObjectName("notificationsDock")
        dock.setAllowedAreas(Qt.DockWidgetArea.BottomDockWidgetArea)
        dock.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetClosable
            | QDockWidget.DockWidgetFeature.DockWidgetFloatable
            | QDockWidget.DockWidgetFeature.DockWidgetMovable
        )
        dock.setMinimumHeight(90)

        title_bar = QWidget(dock)
        title_bar.setObjectName("notificationTitleBar")
        title_layout = QHBoxLayout(title_bar)
        title_layout.setContentsMargins(7, 1, 4, 1)
        title_layout.setSpacing(4)
        title = QLabel("Notifications")
        title.setObjectName("notificationTitle")
        title_layout.addWidget(title)
        title_layout.addStretch(1)

        self._notifications_pin_btn = QToolButton(title_bar)
        self._notifications_pin_btn.setObjectName("notificationPin")
        self._notifications_pin_btn.setText("⌖")
        self._notifications_pin_btn.setCheckable(True)
        self._notifications_pin_btn.setChecked(True)
        self._notifications_pin_btn.setAccessibleName("Float or dock Notifications")
        self._notifications_pin_btn.setToolTip("Float or dock the Notifications panel")
        self._notifications_pin_btn.setFixedSize(22, 20)
        title_layout.addWidget(self._notifications_pin_btn)

        self._notifications_close_btn = QToolButton(title_bar)
        self._notifications_close_btn.setObjectName("notificationClose")
        self._notifications_close_btn.setText("×")
        self._notifications_close_btn.setAccessibleName("Close Notifications panel")
        self._notifications_close_btn.setToolTip("Hide Notifications")
        self._notifications_close_btn.setFixedSize(22, 20)
        title_layout.addWidget(self._notifications_close_btn)
        dock.setTitleBarWidget(title_bar)

        body = QWidget(dock)
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(1, 0, 1, 1)
        body_layout.setSpacing(0)
        self._notifications_list = QListWidget(body)
        self._notifications_list.setObjectName("notificationList")
        self._notifications_list.setAccessibleName("Application notifications")
        self._notifications_list.setAlternatingRowColors(False)
        self._notifications_list.setFrameShape(QFrame.Shape.NoFrame)
        body_layout.addWidget(self._notifications_list)
        dock.setWidget(body)
        return dock

    def _append_notification(self, event_name: str, payload: object) -> None:
        """Append safe session metadata; never surface credentials in the dock."""
        if not hasattr(self, "_notifications_list") or not isinstance(payload, dict):
            return
        protocol = str(payload.get("protocol") or "session").upper()
        host = str(payload.get("host") or "")
        username = str(payload.get("username") or "")
        identity = f"{username}@{host}" if username and host else (host or username)
        detail = f"{protocol} connected" if event_name == "Connected" else event_name
        if identity:
            detail = f"{detail} — {identity}"
        item = QListWidgetItem(f"{time.strftime('%H:%M:%S')}  {detail}")
        item.setToolTip(detail)
        self._notifications_list.insertItem(0, item)
        while self._notifications_list.count() > 200:
            self._notifications_list.takeItem(self._notifications_list.count() - 1)

    def _sync_notifications_action(self, visible: bool) -> None:
        action = getattr(self, "_act_notifications", None)
        if action is not None:
            action.blockSignals(True)
            action.setChecked(bool(visible))
            action.blockSignals(False)

    def _on_notifications_toggled(self, visible: bool) -> None:
        self._notifications_preferred_visible = bool(visible)
        self.notifications_dock.setVisible(bool(visible))

    def _close_notifications(self) -> None:
        self._notifications_preferred_visible = False
        self._sync_notifications_action(False)
        self.notifications_dock.hide()

    def _set_config_panel_visible(self, visible: bool) -> None:
        if not visible and not self.config_panel.isHidden():
            self._on_content_splitter_moved(0, 1)
        self.config_panel.setVisible(visible)
        if visible:
            sizes = self.content_splitter.sizes()
            minimum = self.config_panel.minimumWidth()
            if len(sizes) == 2 and sizes[1] < minimum:
                panel_width = max(minimum, min(self.config_panel.maximumWidth(), self._config_panel_width))
                self.content_splitter.setSizes(
                    [max(320, sum(sizes) - panel_width), panel_width]
                )
        if hasattr(self, "_act_config_panel"):
            self._act_config_panel.blockSignals(True)
            self._act_config_panel.setChecked(visible)
            self._act_config_panel.blockSignals(False)

    def _toggle_config_panel(self, visible: bool) -> None:
        """Show/hide the right inspector without forgetting its last width."""
        # Explicit user toggle wins over the session auto-hide.
        self._config_panel_preferred_visible = bool(visible)
        self._config_panel_auto_hidden = False
        self._set_config_panel_visible(bool(visible))

    def _sync_config_panel_for_tabs(self) -> None:
        """Auto-hide the inspector while a session is open (full-width VM)."""
        if not hasattr(self, "config_panel"):
            return
        if self.tabs.count() > 0:
            if not self.config_panel.isHidden() and not self._config_panel_auto_hidden:
                self._config_panel_preferred_visible = True
                self._config_panel_auto_hidden = True
                self._set_config_panel_visible(False)
        elif self._config_panel_auto_hidden:
            self._config_panel_auto_hidden = False
            self._set_config_panel_visible(self._config_panel_preferred_visible)

    def _apply_workspace_layout(self) -> None:
        """Keep tree, workspace, inspector and status in a stable 3-column shell."""
        compact = theme.is_classic_theme()
        self.config_panel.set_classic_mode(compact)
        self.content_splitter.setHandleWidth(4)
        self.sidebar_dock.setProperty("classic", compact)
        self.sidebar_dock.setProperty("side", self.sidebar_side())
        self.tabs.setProperty("classic", compact)
        for widget in (self.sidebar_dock, self.tabs, self.config_panel):
            style = widget.style()
            style.unpolish(widget)
            style.polish(widget)
            widget.update()
        self.monitor_bar.setVisible(not compact)
        self.notifications_dock.setVisible(
            bool(getattr(self, "_notifications_preferred_visible", False))
        )
        self._act_notifications.setVisible(True)
        self._act_config_panel.blockSignals(True)
        self._act_config_panel.setChecked(not self.config_panel.isHidden())
        self._act_config_panel.blockSignals(False)
        if hasattr(self, "status_label"):
            self.statusBar().setVisible(True)
        self._update_empty_state()
        if hasattr(self, "_toolbar"):
            self._apply_responsive_chrome(self.width() or 1380)

    def _sidebar_index(self) -> int:
        """Splitter slot the Sessions panel currently occupies (0 or 1).

        The panel can be docked to the right edge, in which case the *work
        area* is the leading widget — every width calculation has to ask
        rather than assume slot 0.
        """
        if not hasattr(self, "main_splitter") or not hasattr(self, "sidebar"):
            return 0
        return max(0, self.main_splitter.indexOf(self.sidebar_dock))

    def _sidebar_width(self) -> int:
        if not hasattr(self, "main_splitter"):
            return 240
        sizes = self.main_splitter.sizes()
        index = self._sidebar_index()
        return sizes[index] if index < len(sizes) else 240

    def _on_splitter_moved(self, pos: int, index: int) -> None:
        """Record the sidebar width after the user drags the splitter handle."""
        w = self._sidebar_width()
        self._sidebar_collapsed = w <= 0
        if w > 0:
            self._last_sidebar_width = w

    def _on_content_splitter_moved(self, pos: int = 0, index: int = 1) -> None:
        """Remember the right inspector width after a user resize."""
        sizes = self.content_splitter.sizes() if hasattr(self, "content_splitter") else []
        config_index = self.content_splitter.indexOf(self.config_panel) if len(sizes) > 1 else -1
        if 0 <= config_index < len(sizes) and sizes[config_index] >= self.config_panel.minimumWidth():
            self._config_panel_width = min(self.config_panel.maximumWidth(), sizes[config_index])

    def _set_sidebar_width(self, width: int) -> None:
        # Never record the width here: this runs on every tween frame, so a
        # hide animation would clobber the user's width with the last partial
        # frame (~5 px). Only _on_splitter_moved records (real user drags —
        # programmatic setSizes never emits splitterMoved).
        sizes = self.main_splitter.sizes()
        total = sum(sizes)
        index = self._sidebar_index()
        self._sidebar_collapsed = width <= 0
        if index < len(sizes) and sizes[index] == width:
            return  # nothing to do — skip the layout pass entirely
        other = max(320, total - width)
        self.main_splitter.setSizes([width, other] if index == 0 else [other, width])

    # ------------------------------------------------------------------
    # Docking — every edge of the window is a valid home
    # ------------------------------------------------------------------
    def _setup_docking(self) -> None:
        """Wire the drag gestures, the splitter handle and the saved layout."""
        # Sessions panel: ⠿ grip drags it to either side edge, and the splitter
        # handle flips it on a double-click (dragging the handle still resizes).
        self._sidebar_drag = DockDragFilter(
            self.sidebar.dock_grip,
            self,
            ("left", "right"),
            {
                "left": "Sessions panel → left edge",
                "right": "Sessions panel → right edge",
            },
        )
        self._sidebar_drag.dockRequested.connect(self.move_sidebar)
        self.sidebar.sideFlipRequested.connect(self.flip_sidebar_side)

        # Session tab strip: drag it by any empty part of the tab bar — a
        # press on a tab itself still means "reorder this tab".
        self._tab_drag = DockDragFilter(
            self.tabs.tabBar(),
            self,
            ("top", "left", "right"),
            _TAB_STRIP_LABELS,
            can_start=lambda pos: pos is not None and self.tabs.tabBar().tabAt(pos) < 0,
        )
        self._tab_drag.dockRequested.connect(self.set_tabs_position)

        # ...and the corner-bar grip does the same, for when the strip is full
        # of tabs and has no empty space left to press on.
        self._tabs_grip_drag = DockDragFilter(
            self._tabs_grip, self, ("top", "left", "right"), _TAB_STRIP_LABELS
        )
        self._tabs_grip_drag.dockRequested.connect(self.set_tabs_position)

        # The leftover strip space past the last tab belongs to the QTabWidget
        # itself (the bar only spans its own size hint), so that surface needs
        # its own filter — restricted to the strip row, never the session pane.
        self._tabs_row_drag = DockDragFilter(
            self.tabs,
            self,
            ("top", "left", "right"),
            _TAB_STRIP_LABELS,
            can_start=self._in_tab_strip_band,
        )
        self._tabs_row_drag.dockRequested.connect(self.set_tabs_position)

        self._apply_sidebar_side()
        self.set_tabs_position(
            str(self.ctx.settings.geometry.get("tabs_position", "top")).lower()
        )
        self._bind_splitter_handle()
        # Startup restore is done — dock moves from here on get a toast.
        self._layout_ready = True
        # Watch our own activation so an in-app RDP desktop gets its keyboard
        # back the moment the application is brought to the front.
        self.installEventFilter(self)

    def _bind_splitter_handle(self) -> None:
        """Double-clicking the divider moves the panel to the other side."""
        handle = self.main_splitter.handle(1)
        if handle is None:
            return
        self._splitter_handle = handle
        handle.installEventFilter(self)
        handle.setToolTip(
            "Drag to resize the Sessions panel\n"
            "Double-click to move it to the other side"
        )

    def sidebar_side(self) -> str:
        """``"left"`` or ``"right"`` — edge the Sessions panel is docked to."""
        return getattr(self, "_sidebar_side", "left")

    def _apply_sidebar_side(self) -> None:
        """Put the panel in the splitter slot its side asks for.

        ``QSplitter.insertWidget`` *moves* a widget that is already a child, so
        this only reorders — it never duplicates the panel or its state.
        """
        side = self.sidebar_side()
        index = 0 if side == "left" else 1
        self.main_splitter.insertWidget(index, self.sidebar_dock)
        self.main_splitter.setStretchFactor(0, 0 if side == "left" else 1)
        self.main_splitter.setStretchFactor(1, 1 if side == "left" else 0)
        self.sidebar_dock.setProperty("side", side)
        self.sidebar.set_side(side)
        width = 0 if getattr(self, "_sidebar_collapsed", False) else max(220, self._last_sidebar_width)
        self._set_sidebar_width(width)

    def move_sidebar(self, side: str) -> None:
        """Dock the Sessions panel to ``side`` — drag, menu or command palette."""
        side = "right" if str(side).strip().lower().startswith("r") else "left"
        if side == self.sidebar_side():
            return
        # Reordering resizes every open tab once; an embedded desktop (RDP)
        # must not read that as the user dragging the splitter.
        self._set_ui_layout_busy(True)
        try:
            self._sidebar_side = side
            self._apply_sidebar_side()
            self._bind_splitter_handle()
        finally:
            self._set_ui_layout_busy(False)
        self.ctx.settings.geometry["sidebar_side"] = side
        self._sync_sidebar_actions()
        toast(self, f"Sessions panel docked {side}")

    def flip_sidebar_side(self) -> None:
        """Move the Sessions panel to the opposite edge (Ctrl+Shift+B)."""
        self.move_sidebar("right" if self.sidebar_side() == "left" else "left")

    # -- session tab strip ---------------------------------------------
    def _in_tab_strip_band(self, pos) -> bool:
        """Is ``pos`` (tab-widget coords) in the tab strip's own row/column?

        Keeps the strip drag off the session pane: only the thin band the tabs
        actually live in starts a dock drag.
        """
        if pos is None:
            return False
        bar = self.tabs.tabBar()
        # isHidden(), not isVisible(): Qt hides the bar when no session is
        # open, and that is the only case with no strip to grab — a window
        # that simply has not been shown yet must still count as draggable.
        if bar.isHidden():
            return False
        rect = bar.geometry()
        key = self.tabs_position()
        if key == "left":
            return 0 <= pos.x() <= rect.right()
        if key == "right":
            return rect.left() <= pos.x() < self.tabs.width()
        return 0 <= pos.y() <= rect.bottom()

    def tabs_position(self) -> str:
        """``"top"``, ``"left"`` or ``"right"`` — where the session tabs live."""
        return getattr(self, "_tabs_dock", "top")

    def set_tabs_position(self, position: str) -> None:
        """Dock the session tab strip to the top, left or right edge."""
        key = str(position or "").strip().lower()
        if key not in _TAB_STRIP_POSITIONS:
            key = "top"
        previous = getattr(self, "_tabs_dock", key)
        self._set_ui_layout_busy(True)
        try:
            self._tabs_dock = key
            vertical = key in ("left", "right")
            self.tabs.setTabPosition(_TAB_STRIP_POSITIONS[key])
            # Right-elide in both orientations: a middle-elided *rotated*
            # label ("ro-apo…@prod") reads as noise, while "root@prod-web-01…"
            # stays recognisable.
            self.tabs.setElideMode(Qt.TextElideMode.ElideRight)
            for widget in (self.tabs, self.tabs.tabBar()):
                widget.setProperty("dock", key)
                style = widget.style()
                style.unpolish(widget)
                style.polish(widget)
            self._relayout_tab_corner(vertical)
        finally:
            self._set_ui_layout_busy(False)
        self.ctx.settings.geometry["tabs_position"] = key
        self._sync_tabs_position_actions()
        # Feedback for the move — but not for the startup restore.
        if getattr(self, "_layout_ready", False) and key != previous:
            toast(self, f"Session tabs docked {key}", "info")

    def _relayout_tab_corner(self, vertical: bool) -> None:
        """Keep the session counter and quick buttons with the tab strip."""
        if not hasattr(self, "_corner_row"):
            return
        if vertical:
            self.tabs.setCornerWidget(None, Qt.Corner.TopRightCorner)
            self._corner_layout.addWidget(self._tab_corner)
            self._tab_corner.show()
            self._corner_row.setVisible(True)
        else:
            self._corner_row.setVisible(False)
            self.tabs.setCornerWidget(self._tab_corner, Qt.Corner.TopRightCorner)
            self._tab_corner.show()

    def _sync_tabs_position_actions(self) -> None:
        current = self.tabs_position()
        for key, act in getattr(self, "_tabs_pos_actions", {}).items():
            act.blockSignals(True)
            act.setChecked(key == current)
            act.blockSignals(False)

    def cycle_tabs_position(self) -> None:
        """Walk top → left → right → top (View menu / keyboard)."""
        order = ("top", "left", "right")
        current = self.tabs_position()
        nxt = order[(order.index(current) + 1) % len(order)] if current in order else "top"
        self.set_tabs_position(nxt)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 — Qt naming
        """Double-clicking the splitter divider flips the Sessions panel."""
        if obj is self and event.type() == QEvent.Type.WindowActivate:
            # Brought to the front (Alt+Tab, taskbar): the embedded RDP child
            # is not window-managed, so nothing else would give it the
            # keyboard back — do it here.
            self._refocus_current_embedded()
        if obj is getattr(self, "_splitter_handle", None) and event.type() == QEvent.Type.MouseButtonDblClick:
            self.flip_sidebar_side()
            return True
        return super().eventFilter(obj, event)

    def _toggle_sidebar(self, checked: bool | None = None) -> None:
        """checked=True shows the sidebar, checked=False collapses it.

        Called with the action's new state; if None (plain trigger), invert.
        """
        if not hasattr(self, "main_splitter"):
            return
        if checked is None:
            checked = self._sidebar_collapsed  # invert the current state
        self._sync_sidebar_actions(checked)
        # The tween resizes every open tab ~10 times in 140 ms. Sessions with
        # an embedded native surface (RDP) must not read that as the user
        # resizing the tab — that tore down a healthy remote desktop and left
        # it disconnected. Mark the chrome busy for the duration.
        self._set_ui_layout_busy(True)
        target = max(220, self._last_sidebar_width) if checked else 0
        self._animate_splitter(self._sidebar_width(), target)

    def _animate_splitter(self, start: int, end: int) -> None:
        from PySide6.QtCore import QVariantAnimation

        # One tween at a time: overlapping animations fight over the splitter
        # sizes and multiply the layout churn (rapid Ctrl+B presses).
        prev = getattr(self, "_sidebar_anim", None)
        if prev is not None:
            try:
                prev.stop()
                prev.deleteLater()
            except RuntimeError:  # C++ object already deleted
                pass
            self._sidebar_anim = None

        if not theme.MOTIONS_ENABLED or start == end:
            self._set_sidebar_width(end)
            self._set_ui_layout_busy(False)
            return
        anim = QVariantAnimation(self)
        anim.setDuration(140)
        anim.setStartValue(start)
        anim.setEndValue(end)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(lambda v: self._set_sidebar_width(int(v)))
        self._sidebar_anim = anim  # keep alive across the event loop
        anim.finished.connect(lambda: self._set_ui_layout_busy(False))
        anim.finished.connect(anim.deleteLater)
        anim.start()

    def _set_ui_layout_busy(self, busy: bool) -> None:
        """Tell every open session that the window chrome is re-laying out.

        Protocol-agnostic: controllers that care (RDP's embedded desktop)
        implement the optional hook and keep their session untouched, the rest
        ignore it.
        """
        if not hasattr(self, "tabs"):
            return
        for i in range(self.tabs.count()):
            tab = self.tabs.widget(i)
            if not isinstance(tab, SessionTab):
                continue
            hook = getattr(tab.controller, "set_ui_layout_busy", None)
            if hook is None:
                continue
            try:
                hook(busy)
            except Exception:  # never let a session break the chrome
                log.exception("set_ui_layout_busy failed")

    def _sync_sidebar_actions(self, visible: bool | None = None) -> None:
        if visible is None:
            visible = not self._sidebar_collapsed
        flip = getattr(self, "_act_flip_sidebar", None)
        if flip is not None:
            other = "left" if self.sidebar_side() == "right" else "right"
            flip.setText(f"Move Sessions Panel to the &{other.capitalize()}")
        for act in (
            getattr(self, "_act_sidebar_toolbar", None),
            getattr(self, "_act_sidebar_menu", None),
        ):
            if act is not None:
                act.blockSignals(True)
                act.setChecked(visible)
                act.blockSignals(False)

    def _apply_ui_prefs(self) -> None:
        """Apply density / toolbar-labels / animation settings to the chrome."""
        s = self.ctx.settings
        theme.apply_theme(
            QApplication.instance(),
            s.theme,
            density=s.density,
            animations=s.animations,
            accent_color=getattr(s, "accent_color", ""),
        )
        if hasattr(self, "_toolbar"):
            # The *preference* is stored; the effective label mode also
            # depends on the window width (see _apply_responsive_chrome).
            self._toolbar_labels_wanted = bool(s.toolbar_labels)
            self._toolbar.setIconSize(QSize(18, 18))
            self._apply_responsive_chrome(self.width() or 1380)
        # Dashboard title sizing (comfortable/compact) lives in the global
        # QSS (#dashTitle) — no inline overrides.

    def resizeEvent(self, event) -> None:  # noqa: N802 — Qt naming
        """Keep the chrome usable at laptop-split and narrow widths."""
        super().resizeEvent(event)
        self._apply_responsive_chrome(event.size().width())

    def _on_destroyed_remove_theme_callback(self, *_args) -> None:
        """Drop the global theme callback when the C++ window is deleted."""
        theme.remove_theme_changed_callback(self._refresh_theme)

    def _refresh_theme(self) -> None:
        """Re-tint every palette-baked icon after a live theme switch.

        Called by ``theme.apply_theme`` via the change-callback registry.
        """
        for act, icon_name in getattr(self, "_themed_actions", []):
            act.setIcon(theme.toolbar_icon(icon_name))
        for action in (
            getattr(self, "_act_config_panel", None),
            getattr(self, "_act_notifications", None),
        ):
            if action is not None:
                action.setIcon(theme.toolbar_icon("panel"))
        sidebar = getattr(self, "sidebar", None)
        if sidebar is not None:
            sidebar.refresh_theme()
        config_panel = getattr(self, "config_panel", None)
        if config_panel is not None:
            config_panel.refresh_theme()
        for btn, icon_name in getattr(self, "_themed_corner_buttons", []):
            btn.setIcon(icon(icon_name))
        tabs_grip = getattr(self, "_tabs_grip", None)
        if tabs_grip is not None:
            tabs_grip.setIcon(icon("grip"))
        for lbl, icon_name in getattr(self, "_dash_action_icons", []):
            lbl.setPixmap(theme.toolbar_icon(icon_name).pixmap(QSize(20, 20)))
        logo_tile = getattr(self, "_dash_logo_tile", None)
        if logo_tile is not None:
            p = palette()
            logo_tile.setStyleSheet(
                f"background: {theme.solid_on(p['accent_subtle'], p['bg'])}; "
                f"border: 1px solid {p['border_subtle']}; "
                f"border-radius: 10px;"
            )
        for lbl, mode, arg in getattr(self, "_dash_recent_rows", []):
            if mode == "proto":
                lbl.setPixmap(protocol_badge(str(arg), self._proto_icon(str(arg))).pixmap(QSize(20, 20)))
            else:
                name, tint_key = arg
                lbl.setPixmap(icon(name, palette()[tint_key]).pixmap(QSize(14, 14)))
        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            if isinstance(w, SessionTab):
                w._refresh_theme()
        self._apply_workspace_layout()
        self._update_state_chip(self.current_controller())

    def _bind_shortcuts(self) -> None:
        # Tab navigation shortcuts (Ctrl+Tab / Ctrl+Shift+Backtab live on the
        # Tabs-menu actions — duplicating them here would fire twice).
        QShortcut(QKeySequence("Ctrl+K"), self, self.open_command_palette)
        QShortcut(QKeySequence("Ctrl+Shift+K"), self, self._focus_quick_connect)
        QShortcut(QKeySequence("Ctrl+Alt+F"), self, self.sidebar.toggle_favorites)
        # Ctrl+W and Ctrl+Shift+W are terminal editing keys (backward-word
        # delete).  They deliberately have no tab-closing binding.

        for i in range(1, 10):
            QShortcut(QKeySequence(f"Ctrl+{i}"), self, lambda idx=i-1: self.switch_to_tab(idx))

    def _focus_quick_connect(self) -> None:
        """Ctrl+Shift+K — jump to the toolbar quick-connect input."""
        self.quick.setFocus()
        self.quick.selectAll()

    def _update_empty_state(self) -> None:
        has_tabs = self.tabs.count() > 0
        self._sync_config_panel_for_tabs()
        classic = theme.is_classic_theme()
        self._empty.setVisible(not has_tabs and not classic)
        self._blank_workspace.setVisible(not has_tabs and classic)
        self._tabs_container.setVisible(has_tabs)
        # Update the tab count badge in the corner widget
        if hasattr(self, "_tab_count_label"):
            count = self.tabs.count()
            self._tab_count_label.setText(str(count))
            self._tab_count_label.setVisible(count > 0)
        # Show/hide the "Close All" toolbar button
        if hasattr(self, "_close_all_btn"):
            self._close_all_btn.setVisible(has_tabs and not classic)
        if not has_tabs and not classic:
            # The welcome page goes back on screen — refresh its recents so
            # recently saved/removed sessions are current.
            self._refresh_dashboard()

    def _refresh_dashboard(self) -> None:
        """Rebuild the welcome dashboard (recents, tiles) — only visible
        when no tabs are open, so this is cheap and side-effect free."""
        if self.tabs.count() > 0:
            return
        if theme.is_classic_theme():
            self._empty.setVisible(False)
            return
        lay = self._center_layout
        lay.removeWidget(self._empty)
        self._empty.deleteLater()
        self._empty = self._build_dashboard()
        lay.insertWidget(0, self._empty)
        self._empty.setVisible(True)

    # ------------------------------------------------------------------
    # Tab actions & Context menu
    # ------------------------------------------------------------------
    def switch_to_tab(self, index: int) -> None:
        if 0 <= index < self.tabs.count():
            self.tabs.setCurrentIndex(index)

    def next_tab(self) -> None:
        count = self.tabs.count()
        if count > 1:
            self.tabs.setCurrentIndex((self.tabs.currentIndex() + 1) % count)

    def prev_tab(self) -> None:
        count = self.tabs.count()
        if count > 1:
            self.tabs.setCurrentIndex((self.tabs.currentIndex() - 1 + count) % count)

    def close_current_tab(self) -> None:
        idx = self.tabs.currentIndex()
        if idx >= 0:
            self.close_tab(idx)

    def duplicate_current_tab(self) -> None:
        widget = self.tabs.currentWidget()
        if isinstance(widget, SessionTab):
            self.open_session(widget.controller.definition)

    # -- Tabs-menu helpers (operate on the current tab) -------------------
    def _current_tab(self) -> SessionTab | None:
        widget = self.tabs.currentWidget()
        return widget if isinstance(widget, SessionTab) else None

    def _close_others_current(self) -> None:
        idx = self.tabs.currentIndex()
        if idx >= 0:
            self._close_other_tabs(idx)

    def _close_right_current(self) -> None:
        idx = self.tabs.currentIndex()
        if idx >= 0:
            self._close_tabs_right(idx)

    def _close_all_tabs(self) -> None:
        """Close all open tabs."""
        if self.tabs.count() == 0:
            return
        box = QMessageBox(self)
        box.setWindowTitle(APP_NAME)
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(f"Close all {self.tabs.count()} tabs?")
        box.setInformativeText("Active sessions will be stopped.")
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.button(QMessageBox.StandardButton.Yes).setText("Close All")
        box.button(QMessageBox.StandardButton.No).setText("Cancel")
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        # Close tabs from last to first to avoid index shifting
        for i in range(self.tabs.count() - 1, -1, -1):
            self.close_tab(i)

    def _rename_current_tab(self) -> None:
        idx = self.tabs.currentIndex()
        if idx >= 0:
            self._rename_tab(idx, self.tabs.widget(idx))

    def _safe_to_close(self, tab: SessionTab) -> bool:
        """Ask before losing a session that is actively writing a log."""
        term = getattr(tab.controller, "term", None)
        if term is not None and hasattr(term, "is_logging") and term.is_logging():
            box = QMessageBox(self)
            box.setWindowTitle(APP_NAME)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setText(f"Close “{self.tabs.tabText(self.tabs.indexOf(tab))}”?")
            box.setInformativeText("Terminal logging is running — the capture will stop.")
            box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            box.button(QMessageBox.StandardButton.Yes).setText("Stop & Close")
            box.button(QMessageBox.StandardButton.No).setText("Keep Session")
            box.setDefaultButton(QMessageBox.StandardButton.No)
            return box.exec() == QMessageBox.StandardButton.Yes
        return True

    def _reconnect_current(self) -> None:
        tab = self._current_tab()
        if tab is not None:
            tab.controller.request_reconnect()

    def _toggle_current_session(self) -> None:
        """Stop or reconnect the active controller from the classic Session menu."""
        controller = self.current_controller()
        if controller is None:
            return
        if controller.state() == SessionState.CONNECTED:
            controller.stop("stopped by user")
        else:
            controller.request_reconnect()

    def _sftp_current(self) -> None:
        tab = self._current_tab()
        if tab is not None and tab.controller.capabilities().sftp:
            tab.controller.open_sftp()
        else:
            toast(self, "Open an SSH session first — SFTP rides on SSH.", "warn")

    # ------------------------------------------------------------------
    # MultiExec (broadcast input) and remote monitoring
    # ------------------------------------------------------------------
    def set_broadcast_input(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self._broadcast_input = enabled
        for action in (
            getattr(self, "_act_broadcast", None),
            getattr(self, "_act_broadcast_toolbar", None),
        ):
            if action is not None and action.isChecked() != enabled:
                action.blockSignals(True)
                action.setChecked(enabled)
                action.blockSignals(False)
        for i in range(self.tabs.count()):
            widget = self.tabs.widget(i)
            if isinstance(widget, SessionTab):
                widget.set_broadcast(enabled)
        if enabled:
            toast(
                self,
                "MultiExec ON — keystrokes and commands go to every connected shell tab.",
                "warn",
            )
        if hasattr(self, "status_label"):
            self.status_label.setText("MULTIEXEC ON" if enabled else "")

    def _broadcast_bytes(self, source, data: bytes) -> None:
        if not self._broadcast_input or not data:
            return
        for i in range(self.tabs.count()):
            widget = self.tabs.widget(i)
            if not isinstance(widget, SessionTab):
                continue
            controller = widget.controller
            if controller is source:
                continue
            if not controller.capabilities().shell:
                continue
            if controller.state() != SessionState.CONNECTED:
                continue
            try:
                controller.write(data)
            except Exception:  # noqa: BLE001 - one dead tab must not stop the rest
                log.debug("broadcast write failed", exc_info=True)

    def open_remote_monitor(self) -> None:
        self.open_remote_monitor_for(self.current_controller())

    def open_remote_monitor_for(self, controller) -> None:
        from .monitor_dialog import RemoteMonitorDialog

        if controller is None or not hasattr(controller, "exec_command"):
            toast(self, "Remote monitoring needs an SSH session.", "warn")
            return
        if controller.state() != SessionState.CONNECTED:
            toast(self, "Connect the session first, then open monitoring.", "warn")
            return
        key = (id(controller), "monitor")
        dialog = self._tool_dialogs.get(key)
        if isinstance(dialog, RemoteMonitorDialog):
            dialog.show()
            dialog.raise_()
            return
        dialog = RemoteMonitorDialog(controller, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._register_tool_dialog(controller, "monitor", dialog)
        dialog.show()

    def _tab_context_menu(self, pos: QPoint) -> None:
        tab_bar = self.tabs.tabBar()
        index = tab_bar.tabAt(pos)
        if index < 0:
            return
        widget = self.tabs.widget(index)
        if not isinstance(widget, SessionTab):
            return

        menu = QMenu(self)
        menu.addAction("Close Tab", lambda: self.close_tab(index))
        menu.addAction("Close Other Tabs", lambda: self._close_other_tabs(index))
        menu.addAction("Close Tabs to the Right", lambda: self._close_tabs_right(index))
        menu.addAction("Close All Tabs", self._close_all_tabs)
        menu.addSeparator()
        menu.addAction("Duplicate Tab\tCtrl+Shift+D", lambda: self.open_session(widget.controller.definition))
        menu.addAction("Rename Tab…", lambda: self._rename_tab(index, widget))
        menu.addAction("Reconnect Session", lambda: widget.controller.request_reconnect())
        menu.addSeparator()

        # Logging action
        is_logging = False
        term = getattr(widget.controller, "term", None)
        if term and hasattr(term, "is_logging"):
            is_logging = term.is_logging()
        act_log = menu.addAction("Stop Session Logging" if is_logging else "Start Session Logging…")
        act_log.triggered.connect(lambda: self._toggle_tab_logging(widget))

        caps = widget.controller.capabilities()
        if caps.sftp:
            menu.addSeparator()
            menu.addAction("Browse Files (SFTP)", widget.controller.open_sftp)

        menu.exec(tab_bar.mapToGlobal(pos))

    def _close_other_tabs(self, keep_index: int) -> None:
        for i in range(self.tabs.count() - 1, -1, -1):
            if i != keep_index:
                self.close_tab(i)

    def _close_tabs_right(self, index: int) -> None:
        for i in range(self.tabs.count() - 1, index, -1):
            self.close_tab(i)

    def _rename_tab(self, index: int, tab: SessionTab) -> None:
        current = self.tabs.tabText(index)
        name, ok = QInputDialog.getText(self, "Rename Tab", "Tab title:", text=current)
        if ok and name:
            tab._custom_title = name
            self.tabs.setTabText(index, name)
            self._update_tab_tooltip(tab)

    def _update_tab_tooltip(self, tab: SessionTab) -> None:
        """Tab hover tooltip: full title + protocol/target (user feedback).

        Long session names elide in the strip — the tooltip always shows
        the whole identity, and screen readers announce it too.
        """
        idx = self.tabs.indexOf(tab)
        if idx < 0:
            return
        title = tab._custom_title or self.tabs.tabText(idx)
        base = getattr(tab, "_tooltip_base", "")
        tip = f"{title}\n{base}" if base else title
        self.tabs.setTabToolTip(idx, tip)

    def _toggle_tab_logging(self, tab: SessionTab) -> None:
        term = getattr(tab.controller, "term", None)
        if not term or not hasattr(term, "start_logging"):
            return
        if term.is_logging():
            term.stop_logging()
            tab.rec_chip.setVisible(False)
            toast(self, "Session logging stopped", "info")
        else:
            default_name = f"session-{tab.controller.definition.display_name()}-{time.strftime('%Y%m%d-%H%M%S')}.log"
            dest, _ = QFileDialog.getSaveFileName(self, "Log Session Output", str(paths.logs_dir() / default_name), "Log Files (*.log *.txt)")
            if dest:
                term.start_logging(dest)
                tab.rec_chip.setVisible(True)
                toast(self, f"Logging session to {Path(dest).name}", "good")

    def toggle_session_logging(self) -> None:
        widget = self.tabs.currentWidget()
        if isinstance(widget, SessionTab):
            self._toggle_tab_logging(widget)
        else:
            toast(self, "Open a terminal session first to start logging", "warn")

    # ------------------------------------------------------------------
    # Session snapshots
    # ------------------------------------------------------------------
    def _active_saved_session_ids(self) -> list[str]:
        """Saved, non-local session ids currently open, de-duplicated in tab order."""
        ids: list[str] = []
        seen: set[str] = set()
        for i in range(self.tabs.count()):
            tab = self.tabs.widget(i)
            if not isinstance(tab, SessionTab):
                continue
            defn = tab.controller.definition
            if defn.protocol == "local" or not defn.id or defn.id in seen:
                continue
            if self.ctx.store.get(defn.id) is None:
                continue
            seen.add(defn.id)
            ids.append(defn.id)
        return ids

    def _save_session_snapshot_named(self, name: str) -> bool:
        """Persist a named snapshot; public UI wraps this with a prompt."""
        session_ids = self._active_saved_session_ids()
        if not session_ids:
            toast(self, "Open at least one saved SSH or RDP session before saving a snapshot.", "warn")
            return False
        name = (name or "").strip()
        if not name:
            return False
        entries = [
            e for e in (getattr(self.ctx.settings, "session_snapshots", []) or [])
            if isinstance(e, dict) and e.get("name") != name
        ]
        entries.insert(
            0,
            {
                "name": name[:80],
                "session_ids": session_ids,
                "created_at": time.time(),
            },
        )
        self.ctx.settings.session_snapshots = entries[:12]
        self.ctx.settings.save(paths.settings_file())
        toast(self, f"Saved snapshot “{name}” ({len(session_ids)} session{'s' if len(session_ids) != 1 else ''})", "good")
        return True

    def save_session_snapshot(self) -> None:
        session_ids = self._active_saved_session_ids()
        if not session_ids:
            toast(self, "Open at least one saved SSH or RDP session before saving a snapshot.", "warn")
            return
        default = f"Workspace {time.strftime('%Y-%m-%d %H:%M')}"
        name, ok = QInputDialog.getText(self, "Save session snapshot", "Snapshot name:", text=default)
        if ok:
            self._save_session_snapshot_named(name)

    def _snapshot_entries(self) -> list[dict]:
        entries = getattr(self.ctx.settings, "session_snapshots", []) or []
        return [e for e in entries if isinstance(e, dict) and e.get("session_ids")]

    def _populate_snapshot_menu(self) -> None:
        menu = getattr(self, "_snapshot_restore_menu", None)
        if menu is None:
            return
        menu.clear()
        entries = self._snapshot_entries()
        if not entries:
            empty = menu.addAction("No snapshots yet")
            empty.setEnabled(False)
            return
        for idx, entry in enumerate(entries):
            ids = [sid for sid in entry.get("session_ids", []) if isinstance(sid, str)]
            label = f"{entry.get('name', 'Snapshot')}  ({len(ids)} session{'s' if len(ids) != 1 else ''})"
            act = menu.addAction(icon("connect"), label, lambda _=False, i=idx: self.restore_session_snapshot(i))
            created = entry.get("created_at")
            if created:
                act.setToolTip(time.strftime("Saved %Y-%m-%d %H:%M", time.localtime(float(created))))
        menu.addSeparator()
        menu.addAction(icon("trash"), "Clear snapshots", self.clear_session_snapshots)

    def restore_session_snapshot(self, index: int) -> None:
        entries = self._snapshot_entries()
        if not (0 <= index < len(entries)):
            return
        entry = entries[index]
        opened = 0
        missing = 0
        for sid in entry.get("session_ids", []):
            if not isinstance(sid, str):
                continue
            if self.ctx.store.get(sid) is None:
                missing += 1
                continue
            if self.connect_session(sid) is not None:
                opened += 1
        name = entry.get("name", "Snapshot")
        if opened:
            msg = f"Restored “{name}” ({opened} session{'s' if opened != 1 else ''})"
            if missing:
                msg += f" · {missing} missing"
            toast(self, msg, "good" if not missing else "warn")
        elif missing:
            toast(self, f"No sessions from “{name}” still exist.", "warn")

    def clear_session_snapshots(self) -> None:
        if not self._snapshot_entries():
            return
        box = QMessageBox(self)
        box.setWindowTitle("Clear session snapshots")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText("Delete all saved session snapshots?")
        box.setInformativeText("Saved sessions themselves will not be changed.")
        yes = box.addButton("Clear Snapshots", QMessageBox.ButtonRole.YesRole)
        box.addButton("Cancel", QMessageBox.ButtonRole.NoRole)
        box.setDefaultButton(yes)
        box.exec()
        if box.clickedButton() is yes:
            self.ctx.settings.session_snapshots = []
            self.ctx.settings.save(paths.settings_file())
            toast(self, "Session snapshots cleared", "info")

    # ------------------------------------------------------------------
    # Command Palette
    # ------------------------------------------------------------------
    def open_command_palette(self) -> None:
        dlg = CommandPaletteDialog(self)
        dlg.exec()

    # ------------------------------------------------------------------
    # Standalone Tools Openers
    # ------------------------------------------------------------------
    def open_network_tools(self) -> None:
        from .network_tools_dialog import NetworkToolsDialog

        NetworkToolsDialog(self).show()

    def open_cluster_runner(self) -> None:
        from .cluster_dialog import ClusterDialog

        ClusterDialog(self.ctx, self).show()

    def open_key_utility(self) -> None:
        from .key_utility_dialog import KeyUtilityDialog

        KeyUtilityDialog(self.ctx, self).show()

    def save_settings(self) -> None:
        """Persist settings now (used by tool dialogs that edit them live)."""
        self.ctx.settings.save(paths.settings_file())

    # ------------------------------------------------------------------
    # Session lifecycle
    # ------------------------------------------------------------------
    def connect_session(self, session_id: str) -> SessionTab | None:
        """Open a saved session by id; returns its tab (or None on failure).

        The return value lets callers chain follow-up actions on the new tab
        (e.g. *Connect & SFTP* opens the browser once the transport is up);
        every other caller (sidebar double-click, palette, dashboard) simply
        ignores it.
        """
        defn = self.ctx.store.get(session_id)
        if defn is None:
            return None
        return self.open_session(defn)

    def open_session(self, defn: Session) -> SessionTab | None:
        defn = copy.deepcopy(defn)
        try:
            plugin = registry().require(defn.protocol)
        except KeyError as exc:
            QMessageBox.warning(self, "Unknown protocol", str(exc))
            return None

        # ------------------------------------------------------------------
        # Credential guard — prompt for username / password whenever the
        # session has no saved credentials and is not a local shell.
        # This stops a bare IP (quick-connect or saved session with no auth)
        # from connecting silently without credentials.
        # ------------------------------------------------------------------
        from .credential_dialog import CredentialDialog, needs_credential_prompt
        if needs_credential_prompt(defn):
            dlg = CredentialDialog(defn, self)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                # User cancelled — abort the connection entirely
                return None
            # defn.username / defn.password are now filled in by the dialog

        controller = plugin.create_session(defn, self.ctx)
        controller.setParent(self)
        tab = SessionTab(controller, self)
        tab._tooltip_base = f"{defn.protocol.upper()} · {defn.target()}"
        idx = self.tabs.addTab(tab, defn.display_name())
        close_btn = QToolButton()
        close_btn.setObjectName("tabCloseBtn")
        close_btn.setText("✕")
        close_btn.setAutoRaise(True)
        close_btn.setFixedSize(18, 18)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setToolTip("Close tab")
        close_btn.clicked.connect(lambda _=False, w=tab: self.close_tab(self.tabs.indexOf(w)))
        self.tabs.tabBar().setTabButton(idx, QTabBar.ButtonPosition.RightSide, close_btn)
        self.tabs.setCurrentWidget(tab)
        # Protocol mini-badge — colour-coded (SSH/RDP/local) tab identity
        self.tabs.setTabIcon(self.tabs.indexOf(tab), protocol_badge(defn.protocol, plugin.icon_name))
        self._update_tab_tooltip(tab)

        def _set_title(t, _tab=tab):
            if _tab._custom_title:
                return
            idx = self.tabs.indexOf(_tab)
            if idx >= 0:
                self.tabs.setTabText(idx, t)
                self._update_tab_tooltip(_tab)

        controller.titleChanged.connect(_set_title)
        # Status-bar summary follows the session.
        controller.statusInfo.connect(
            lambda info, c=controller: self._on_controller_status(info, c)
        )
        # Live state chip + window title follow the current tab's session.
        controller.stateChanged.connect(
            lambda state, c=controller: self._on_tab_state_changed(state, c)
        )
        # MultiExec input bridge: controller.write() does not re-emit
        # dataWritten, so echoing to the other tabs cannot loop back.
        term = getattr(controller, "term", None)
        if controller.capabilities().shell and term is not None:
            term.dataWritten.connect(
                lambda data, c=controller: self._broadcast_bytes(c, data)
            )
        tab.set_broadcast(self._broadcast_input)
        controller.start()
        self._update_empty_state()
        # Recently-connected sessions power the sidebar's Recent section.
        if defn.id and defn.protocol != "local":
            try:
                self.ctx.settings.touch_recent_session(defn.id)
                self.ctx.settings.save(paths.settings_file())
                if hasattr(self, "sidebar"):
                    self.sidebar.reload()
            except Exception:  # noqa: BLE001 — recents must not break connects
                log.debug("recent-session tracking failed", exc_info=True)
        return tab

    def _defer_tab_close(self, tab: SessionTab, finished_signal) -> None:
        """Retain a tab until its owned dialog/worker reports shutdown."""
        key = id(tab)
        if key in self._deferred_close_tabs:
            return
        self._deferred_close_tabs.add(key)
        finished_signal.connect(
            lambda *_args, target=tab: QTimer.singleShot(
                0, lambda: self._resume_deferred_tab_close(target)
            )
        )

    def _resume_deferred_tab_close(self, tab: SessionTab) -> None:
        self._deferred_close_tabs.discard(id(tab))
        index = self.tabs.indexOf(tab)
        if index >= 0:
            self.close_tab(index)

    def _defer_app_close(self, finished_signal) -> None:
        """Retry application exit after the outstanding owner has stopped."""
        if self._shutdown_retry_pending:
            return
        self._shutdown_retry_pending = True
        finished_signal.connect(self._resume_app_close)

    def _resume_app_close(self, *_args) -> None:
        self._shutdown_retry_pending = False
        QTimer.singleShot(0, self.close)

    def close_tab(self, index: int) -> None:
        """Close a session tab and fully clear all related state.

        Guarantees:
        - No terminal colours or buffers leak into other sessions
        - All controls remain visually distinct and stable
        - Associated dialogs (SFTP, tunnels) are closed
        - Controller, term, logging and tracking dicts are cleaned
        - No exception during cleanup disrupts tool stability
        """
        if index < 0 or index >= self.tabs.count():
            return
        widget = self.tabs.widget(index)
        if isinstance(widget, SessionTab) and not self._safe_to_close(widget):
            return

        # ── Full session state cleanup ──
        if isinstance(widget, SessionTab):
            try:
                widget.cleanup_session_state()
            except Exception:
                log.exception("pre-cleanup failed")

            controller = widget.controller
            cid = id(controller)

            # Close every tool dialog associated with this session controller.
            try:
                for key, other_dlg in list(self._tool_dialogs.items()):
                    try:
                        d_ctrl = getattr(other_dlg, "controller", None) or getattr(other_dlg, "_controller", None)
                        if key[0] == cid or d_ctrl is controller or id(d_ctrl) == cid:
                            if not other_dlg.close():
                                finished = getattr(other_dlg, "shutdownComplete", None)
                                if finished is None:
                                    finished = getattr(other_dlg, "finished", None)
                                if finished is not None:
                                    self._defer_tab_close(widget, finished)
                                return
                            self._tool_dialogs.pop(key, None)
                            other_dlg.deleteLater()
                    except Exception:
                        continue
            except Exception:
                log.exception("tool-dialog cleanup failed")

            # Stop logging and clear terminal buffer to avoid colour mixing
            try:
                term = getattr(controller, "term", None)
                if term is not None:
                    if hasattr(term, "stop_logging"):
                        try:
                            term.stop_logging()
                        except Exception:
                            pass
                    if hasattr(term, "clear_scrollback"):
                        try:
                            term.clear_scrollback()
                        except Exception:
                            pass
            except Exception:
                log.debug("terminal cleanup failed", exc_info=True)

            # Stop the controller — blocking stop for thorough teardown
            stopped = True
            try:
                if hasattr(controller, "stop_blocking"):
                    stopped = controller.stop_blocking("closed by user")
                else:
                    controller.stop("closed by user")
            except Exception:
                log.exception("error stopping session controller")
            if stopped is False:
                self._defer_tab_close(widget, controller.shutdownComplete)
                return
            # Clear tracking only after every owned worker has exited.
            self._last_connected_info.pop(cid, None)
            self.controllers.pop(cid, None)

            # Disconnect signals to prevent post-deletion callbacks
            for sig_name in ("stateChanged", "statusInfo", "finished", "reconnectScheduled", "widgetChanged", "transportUp", "titleChanged"):
                try:
                    sig = getattr(controller, sig_name, None)
                    if sig is not None:
                        sig.disconnect()
                except Exception:
                    pass

            try:
                controller.setParent(None)
            except Exception:
                pass

            # Remove tab from UI before deleting the widget to avoid flicker
            try:
                self.tabs.removeTab(index)
            except Exception:
                log.exception("removeTab failed")

            try:
                controller.deleteLater()
            except Exception:
                pass
            try:
                widget.deleteLater()
            except Exception:
                pass
        else:
            # Non-session widget (should not happen, but be safe)
            try:
                self.tabs.removeTab(index)
            except Exception:
                pass
            if widget is not None:
                try:
                    widget.deleteLater()
                except Exception:
                    pass

        self._update_empty_state()
        self._update_session_status(self.current_controller())

    def current_controller(self) -> SessionController | None:
        widget = self.tabs.currentWidget()
        if isinstance(widget, SessionTab):
            return widget.controller
        return None

    def _build_status_bar(self) -> None:
        """Status bar: session identity left, live state chip + summary right."""
        status = QStatusBar()
        status.setSizeGripEnabled(False)
        self.setStatusBar(status)

        self.session_info_label = QLabel("")
        self.session_info_label.setObjectName("statusSession")
        self.session_info_label.setAccessibleName("Current session")
        status.addWidget(self.session_info_label, 1)

        # Live connection state of the *current* tab (CONNECTING/CONNECTED/
        # RECONNECTING/CLOSED/FAILED) — the at-a-glance health indicator.
        self.state_chip = StateChip("STANDBY", "fg_dim")
        self.state_chip.setAccessibleName("Session state")
        status.addPermanentWidget(self.state_chip)

        self.status_label = QLabel("")
        self.status_label.setObjectName("caption")
        status.addPermanentWidget(self.status_label)
        status.setVisible(True)

    def _tab_changed(self, index: int) -> None:
        widget = self.tabs.widget(index)
        if isinstance(widget, SessionTab):
            caps = widget.controller.capabilities()
            if caps.shell:
                QTimer.singleShot(0, lambda: widget.controller.widget().setFocus())
            # An embedded (in-app) RDP desktop is a reparented X11 window that
            # is not window-managed: activating its tab must hand it keyboard
            # focus again, otherwise the keyboard stays dead after switching
            # tabs (or back from another application).
            focus_embedded = getattr(widget.controller, "focus_embedded", None)
            if callable(focus_embedded):
                QTimer.singleShot(0, focus_embedded)
        controller = self.current_controller()
        self._update_session_status(controller)
        self._update_state_chip(controller)
        self.monitor_bar.bind(controller)

    def _connection_selected(self, session_id: str) -> None:
        """Mirror the current Connections-tree selection in the inspector."""
        if not hasattr(self, "config_panel"):
            return
        self._connection_check_generation += 1
        session = self.ctx.store.get(session_id) if session_id else None
        self.config_panel.set_session(session)

    def _start_connection_check(self, session_id: str) -> None:
        """Check SSH/RDP reachability in a daemon worker; the UI never blocks."""
        session = self.ctx.store.get(session_id)
        protocol = (session.protocol or "").lower() if session is not None else ""
        if (
            session is None
            or self.config_panel._session_id != session_id
            or protocol not in {"ssh", "rdp"}
        ):
            return
        self._connection_check_generation += 1
        generation = self._connection_check_generation
        self.config_panel.set_checking()
        snapshot = copy.deepcopy(session)
        snapshot.protocol = protocol
        relay = self._connection_check_relay

        def run_check() -> None:
            try:
                result = check_session_connectivity(snapshot, timeout=2.5)
            except Exception as exc:  # noqa: BLE001 — diagnostics must never crash the UI
                log.debug("connection reachability check failed", exc_info=True)
                result = SessionCheckResult(False, f"Reachability check failed: {exc}")
            try:
                relay.completed.emit(session_id, generation, result)
            except RuntimeError:  # the window closed while the daemon probe was running
                pass

        threading.Thread(
            target=run_check,
            daemon=True,
            name=f"connection-check-{protocol}-{generation}",
        ).start()

    def _on_connection_check_result(
        self, session_id: str, generation: int, result: object
    ) -> None:
        if (
            generation != self._connection_check_generation
            or self.config_panel._session_id != session_id
            or not isinstance(result, SessionCheckResult)
        ):
            return
        self.config_panel.set_check_result(result)

    def _refocus_current_embedded(self) -> None:
        """Give the current tab's in-app RDP desktop keyboard focus again."""
        focus_embedded = getattr(self.current_controller(), "focus_embedded", None)
        if callable(focus_embedded):
            focus_embedded()

    # ------------------------------------------------------------------
    # Status-bar session summary
    # ------------------------------------------------------------------
    def _update_session_status(self, controller: SessionController | None) -> None:
        if controller is None:
            self.session_info_label.setText("")
            return
        defn = controller.definition
        caps = controller.capabilities()
        proto = defn.protocol.upper()
        host = defn.host or ""
        user = defn.username or ""
        port = defn.endpoint()[1]
        if host:
            ident = f"{user}@{host}:{port}" if user else f"{host}:{port}"
        elif user:
            ident = user
        else:
            ident = "local"
        parts = [f"{proto}: {ident}"]
        info = getattr(self, "_last_connected_info", {}).get(id(controller), {})
        if info.get("cipher"):
            parts.append(info["cipher"])
        ver = (info.get("remote_version") or "").split("\n")[0]
        if ver:
            parts.append(ver[:28])
        feats = []
        if caps.sftp:
            feats.append("SFTP")
        if feats:
            parts.append(" · " + "  ".join(feats))
        self.session_info_label.setText("   ".join(parts))

    def _on_controller_status(self, info: dict, controller: SessionController) -> None:
        if "connected" in info:
            self._last_connected_info[id(controller)] = info["connected"]
        if self.current_controller() is controller:
            self._update_session_status(controller)

    # ------------------------------------------------------------------
    # Live state chip (status bar)
    # ------------------------------------------------------------------
    def _update_state_chip(self, controller: SessionController | None) -> None:
        """Mirror the current tab's state in the status bar and Session menu."""
        session_action = getattr(self, "_act_session_control", None)
        if controller is None:
            self.state_chip.set_color("fg_dim")
            self.state_chip.setText("STANDBY")
            self.setWindowTitle(APP_NAME)
            if session_action is not None:
                session_action.setEnabled(False)
            return
        state = controller.state()
        self.state_chip.set_color(STATE_COLORS.get(state, "fg_dim"))
        self.state_chip.setText((state or "").upper())
        if session_action is not None:
            session_action.setEnabled(True)
            session_action.setIcon(icon("stop" if state == SessionState.CONNECTED else "connect"))
            session_action.setText(
                "Stop Session" if state == SessionState.CONNECTED else "Reconnect Session"
            )

    def _on_tab_state_changed(self, state: str, controller: SessionController) -> None:
        if self.current_controller() is not controller:
            return
        self._update_state_chip(controller)
        self.monitor_bar.bind(controller)
        if state and controller.definition.protocol != "local":
            self.setWindowTitle(f"{state.upper()} · {APP_NAME}")

    # -- dialogs -------------------------------------------------------------
    def new_session(self, *args) -> None:
        from .session_dialog import SessionDialog

        group = self.sidebar.selected_group()
        dlg = SessionDialog(self.ctx, Session(group=group), self)
        if dlg.exec():
            self.sidebar.reload()
            self._refresh_dashboard()
            if dlg.connect_requested and dlg.session.id:
                self.connect_session(dlg.session.id)

    def open_local_terminal(self, *args) -> SessionTab | None:
        from ..core.models import PROTOCOL_LOCAL

        defn = Session(protocol=PROTOCOL_LOCAL, name="Terminal")
        return self.open_session(defn)

    def edit_session(self, session_id: str) -> None:
        from .session_dialog import SessionDialog

        defn = self.ctx.store.get(session_id)
        if defn is None:
            return
        dlg = SessionDialog(self.ctx, defn, self)
        if dlg.exec():
            self.sidebar.reload()
            self._refresh_dashboard()
            if dlg.connect_requested and dlg.session.id:
                self.connect_session(dlg.session.id)

    def _delete_session(self, session_id: str) -> None:
        defn = self.ctx.store.get(session_id)
        if defn is None:
            return
        box = QMessageBox(self)
        box.setWindowTitle("Delete session")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(f"Delete “{defn.display_name()}”?")
        box.setInformativeText("The saved session and its settings will be removed. Open tabs are not affected.")
        yes = box.addButton("Delete", QMessageBox.ButtonRole.YesRole)
        box.addButton("Cancel", QMessageBox.ButtonRole.NoRole)
        box.setDefaultButton(yes)
        box.exec()
        if box.clickedButton() is yes:
            self.ctx.store.delete(session_id)
            self.sidebar.reload()
            self._refresh_dashboard()

    def quick_connect(self) -> None:
        self._quick_connect_from(self.quick)

    def _quick_connect_from(self, source: QLineEdit) -> None:
        text = source.text().strip()
        if not text:
            return
        selected_protocol = getattr(self, "_quick_protocol", None)
        selected_protocol = selected_protocol.currentData() if selected_protocol is not None else "auto"
        defn = None
        if selected_protocol in {"ssh", "rdp"}:
            from ..protocols.ssh.target import parse_ssh_target

            target = parse_ssh_target(text)
            if target is not None:
                username, host, port = target
                defn = Session(
                    protocol=selected_protocol,
                    host=host,
                    port=port or default_port_for(selected_protocol),
                    username=username,
                )
                defn.name = defn.target()
        else:
            for plugin in registry().editable():
                defn = plugin.quick_connect_target(text)
                if defn is not None:
                    break
        if defn is not None:
            self.ctx.store.upsert(defn)
            self.sidebar.reload()
            self.open_session(defn)
            source.clear()
            return
        if selected_protocol == "auto":
            message = "Could not parse that. Use user@host[:port] (port 3389 selects RDP in Auto mode)."
        else:
            message = f"Could not parse that for {selected_protocol.upper()}. Use user@host[:port]."
        toast(self, message, "warn")
        source.selectAll()
        source.setFocus()

    def _connect_and_sftp(self, session_id: str) -> None:
        tab = self.connect_session(session_id)
        if tab is not None and tab.controller.capabilities().sftp:
            tab.controller.transportUp.connect(lambda: self.open_sftp_for_controller(tab.controller))

    # -- tools ---------------------------------------------------------------
    def open_ai_assistant(self) -> None:
        from PySide6.QtWidgets import QDialog, QVBoxLayout

        from .ai_assistant_panel import AIAssistantPanel

        dlg = QDialog(self)
        dlg.setWindowTitle("AI Terminal Assistant")
        dlg.resize(520, 560)
        layout = QVBoxLayout(dlg)
        panel = AIAssistantPanel(dlg)

        def _insert_into_active_terminal(text: str) -> None:
            ctrl = self.current_controller()
            if ctrl is not None and hasattr(ctrl, "term") and hasattr(ctrl.term, "send_bytes"):
                ctrl.term.send_bytes(text.encode("utf-8"))
                dlg.accept()

        panel.insert_requested.connect(_insert_into_active_terminal)
        layout.addWidget(panel)
        dlg.exec()

    def open_vault(self) -> None:
        from .vault_dialog import VaultDialog

        VaultDialog(self.ctx, self).exec()

    def open_tunnels_dialog(self) -> None:
        controller = self.current_controller()
        if controller is None or not controller.capabilities().tunnels:
            for i in range(self.tabs.count()):
                w = self.tabs.widget(i)
                if isinstance(w, SessionTab) and w.controller.capabilities().tunnels:
                    controller = w.controller
                    break
        if controller is None or not controller.capabilities().tunnels:
            toast(self, "Open an SSH session first — tunnels ride on SSH.", "warn")
            return
        self.open_tunnels_for_controller(controller)

    def _forget_tool_dialog(self, key: tuple[int, str], dialog: QWidget) -> None:
        """Remove a cached tool only if it is still the registered instance."""
        if self._tool_dialogs.get(key) is dialog:
            self._tool_dialogs.pop(key, None)

    def _register_tool_dialog(self, controller, kind: str, dialog: QWidget) -> None:
        key = (id(controller), kind)
        self._tool_dialogs[key] = dialog
        finished = getattr(dialog, "finished", None)
        if finished is not None:
            finished.connect(lambda _result, k=key, d=dialog: self._forget_tool_dialog(k, d))
        dialog.destroyed.connect(lambda _=None, k=key, d=dialog: self._forget_tool_dialog(k, d))

    def _reuse_tool_dialog(self, controller, kind: str):
        """Bring this controller's dialog of ``kind`` back to front; else None."""
        dlg = self._tool_dialogs.get((id(controller), kind))
        if dlg is None:
            return None
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        return dlg

    def open_tunnels_for_controller(self, controller) -> None:
        from .tunnels_dialog import TunnelsDialog

        if self._reuse_tool_dialog(controller, "tunnels"):
            return
        dlg = TunnelsDialog(self.ctx, controller, self)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._register_tool_dialog(controller, "tunnels", dlg)
        dlg.show()

    def open_sftp_for_controller(self, controller) -> None:
        from .sftp_dialog import SftpDialog

        if self._reuse_tool_dialog(controller, "sftp"):
            return
        dlg = SftpDialog(self.ctx, controller, self)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._register_tool_dialog(controller, "sftp", dlg)
        dlg.show()

    def open_rdp_server_manager(self) -> None:
        from .rdp_server_dialog import RdpServerDialog

        RdpServerDialog(self).exec()

    def open_settings(self) -> None:
        from .settings_dialog import SettingsDialog

        dlg = SettingsDialog(self.ctx.settings, self)
        animate_in(dlg)
        if dlg.exec():
            # SettingsDialog edits a detached candidate (and Reset creates a
            # fresh defaults object).  Publish that candidate to every live
            # service only after it has been persisted successfully.
            self.ctx.settings = dlg.result_settings
            share_service = getattr(self.ctx, "share_service", None)
            if share_service is not None:
                try:
                    share_service.reload_settings(self.ctx.settings)
                except Exception as exc:  # noqa: BLE001
                    toast(self, f"File-sharing settings could not be applied: {exc}", "error")
            self._apply_ui_prefs()
            self._sync_theme_actions()
            self._apply_terminal_prefs()
            # The dashboard may have been customised in Settings.
            self._refresh_dashboard()

    def _apply_terminal_prefs(self) -> None:
        """Push font/scheme/blink/spacing prefs to open terminals."""
        s = self.ctx.settings
        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            if not isinstance(w, SessionTab):
                continue
            term = getattr(w.controller, "term", None)
            if term is None:
                continue
            try:
                if hasattr(term, "apply_font"):
                    term.apply_font(s.font_family, s.font_size)
                # apply_terminal_prefs covers scheme/blink/spacing; the
                # legacy apply_theme alias maps to it on TerminalView.
                if hasattr(term, "apply_terminal_prefs"):
                    term.apply_terminal_prefs()
                elif hasattr(term, "apply_theme"):
                    term.apply_theme()
            except Exception:  # noqa: BLE001
                log.exception("apply terminal preferences failed")

    def apply_theme_id(self, theme_id: str) -> None:
        from ..core.settings import THEME_CHOICES, THEME_IDS

        if theme_id not in THEME_IDS:
            return
        self.ctx.settings.theme = theme_id
        self.ctx.settings.save(paths.settings_file())
        theme.apply_theme(
            QApplication.instance(),
            theme_id,
            density=self.ctx.settings.density,
            animations=self.ctx.settings.animations,
            accent_color=getattr(self.ctx.settings, "accent_color", ""),
        )
        self._sync_theme_actions()
        self._apply_terminal_prefs()
        label = dict(THEME_CHOICES).get(theme_id, theme_id)
        toast(self, f"Theme: {label.split('—')[0].strip()}", "info")

    def cycle_theme(self) -> None:
        from ..core.settings import THEME_CHOICES, visible_theme_id

        ids = [tid for tid, _ in THEME_CHOICES]
        cur = visible_theme_id(self.ctx.settings.theme)
        nxt = ids[(ids.index(cur) + 1) % len(ids)]
        self.apply_theme_id(nxt)

    def _toggle_theme(self, dark: bool) -> None:
        """Legacy dark/light flip maps to Modern or light Classic."""
        self.apply_theme_id("studio_dark" if dark else "mremoteng")

    def _sync_theme_actions(self) -> None:
        from ..core.settings import visible_theme_id

        current = visible_theme_id(self.ctx.settings.theme)
        for tid, act in getattr(self, "_theme_actions", {}).items():
            act.setChecked(tid == current)

    def open_shortcuts(self) -> None:
        from .shortcuts_dialog import ShortcutsDialog

        dlg = ShortcutsDialog(self)
        animate_in(dlg)
        dlg.exec()

    def _setup_tray(self) -> None:
        """Optional system-tray icon (only where a tray actually exists)."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(self)
        tray.setIcon(icon("logo"))
        tray.setToolTip(APP_NAME)
        menu = QMenu()
        a = menu.addAction("Show / hide window")
        a.triggered.connect(self._toggle_visible)
        a = menu.addAction("Quit")
        a.triggered.connect(self.close)
        tray.setContextMenu(menu)
        tray.activated.connect(
            lambda reason: self._tray_activated(reason)
        )
        tray.show()
        self._tray = tray

    def _tray_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._toggle_visible()

    def _toggle_visible(self) -> None:
        if self.isVisible():
            self.hide()
        else:
            self.show()
            self.raise_()
            self.activateWindow()

    def _about(self) -> None:
        QMessageBox.about(
            self,
            f"About {APP_NAME}",
            f"<b>{APP_NAME}</b> {__version__}<br><br>"
            "Flight operations workbench.<br>"
            "SSH / SFTP / OpenSSH to Linux, Windows, BSD and macOS hosts; RDP to Windows hosts.<br><br>"
            "Python · Qt (PySide6) · paramiko · pyte<br><br>"
            "<span style='color: #8a94ac; letter-spacing: 1px;'>SSH · SFTP · RDP</span>",
        )

    def _import_ssh_config(self) -> None:
        from ..importers.ssh_config import import_ssh_config

        added = import_ssh_config(self.ctx.store)
        self.sidebar.reload()
        self._refresh_dashboard()
        toast(self, f"Imported {added} session(s) from ~/.ssh/config", "good")

    def _import_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import sessions", "", "JSON (*.json)")
        if not path:
            return
        import json

        try:
            size = Path(path).stat().st_size
            if size > _MAX_IMPORT_BYTES:
                raise ValueError(
                    f"file is too large to be a session export ({size // 1_048_576} MB)"
                )
            with open(path, encoding="utf-8") as fh:
                payload = json.load(fh)
            if not isinstance(payload, dict):
                raise ValueError("expected a JSON object")
            raw_sessions = payload.get("sessions", [])
            if not isinstance(raw_sessions, list):
                raise ValueError("'sessions' must be a list")
            sessions = [Session.from_dict(d) for d in raw_sessions if isinstance(d, dict)]
            added = self.ctx.store.import_sessions(sessions)
            for g in payload.get("groups", []):
                if isinstance(g, str) and g:
                    self.ctx.store.ensure_group(g)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            QMessageBox.warning(self, "Import failed", str(exc))
            return
        self.sidebar.reload()
        self._refresh_dashboard()
        toast(self, f"Imported {added} session(s)", "good")

    def _export_json(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export sessions", "rdpstudio-sessions.json", "JSON (*.json)")
        if not path:
            return
        import json

        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(self.ctx.store.export_dict(), fh, indent=2)
        except OSError as exc:
            QMessageBox.warning(self, "Export failed", str(exc))
            return
        toast(self, "Exported (secrets are NOT included)", "good")

    def _open_path(self, path) -> None:
        import subprocess

        if sys.platform == "win32":
            subprocess.Popen(["explorer", str(path)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])

    def _autolock(self) -> None:
        """Lock the vault after configured inactivity (Settings → Security).

        The timer fires every 30 s; the vault itself tracks activity via
        ``touch()`` on every access, so only the idle threshold matters here.
        Set 0 minutes in Settings to disable auto-lock entirely.
        """
        minutes = int(getattr(self.ctx.settings, "vault_autolock_minutes", 0) or 0)
        if minutes <= 0:
            return
        try:
            if self.ctx.vault.lock_if_due(minutes):
                toast(self, "Credential vault locked after inactivity", "info")
        except Exception:  # noqa: BLE001 — a lock failure must never crash the timer
            log.exception("vault auto-lock failed")

    def closeEvent(self, event) -> None:  # noqa: N802
        """Real, explicit application exit.

        With ``quitOnLastWindowClosed`` disabled (see :mod:`rdpstudio.app`),
        this is the *only* path that ends the process — reached by the user
        closing the window itself, the Exit menu action, or the tray's Quit
        action (both just call :meth:`close`, which triggers this). Closing
        the last session tab must never land here: that only empties the
        tab strip and shows the dashboard, keeping the app running and
        ready to accept new connections.
        """
        # Close tool dialogs first. A transfer may need longer than the
        # bounded close wait; if so, keep the main window and dialog owners
        # alive and retry application exit only after their workers stop.
        global _MAIN
        for dlg in list(self._tool_dialogs.values()):
            try:
                if not dlg.close():
                    finished = getattr(dlg, "shutdownComplete", None)
                    if finished is None:
                        finished = getattr(dlg, "finished", None)
                    if finished is not None:
                        self._defer_app_close(finished)
                    event.ignore()
                    return
            except Exception:
                log.exception("error closing tool dialog")
        for dlg in list(self._tool_dialogs.values()):
            try:
                dlg.deleteLater()
            except Exception:
                pass
        self._tool_dialogs.clear()

        if _MAIN is self:
            _MAIN = None
        unsubscribe = getattr(self, "_unsubscribe_notifications", None)
        if callable(unsubscribe):
            unsubscribe()
            self._unsubscribe_notifications = None
        theme.remove_theme_changed_callback(self._refresh_theme)
        self.monitor_bar.shutdown()

        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            if isinstance(w, SessionTab):
                try:
                    # Full cleanup: logging, buffers, and blocking teardown
                    try:
                        w.cleanup_session_state()
                    except Exception:
                        pass
                    # A timed-out join is not permission to destroy a running
                    # QThread. Keep the application alive and retry close when
                    # the controller emits shutdownComplete.
                    stopped = w.controller.stop_blocking("app closed")
                    if stopped is False:
                        self._defer_app_close(w.controller.shutdownComplete)
                        event.ignore()
                        return
                except Exception:
                    log.exception("error stopping session on shutdown")
        self._last_connected_info.clear()
        self.controllers.clear()
        settings = self.ctx.settings
        if not self.config_panel.isHidden():
            self._on_content_splitter_moved()
        settings.geometry = {
            "size": [self.width(), self.height()],
            "pos": [self.x(), self.y()],
            "maximized": self.isMaximized(),
            "sidebar_collapsed": self._sidebar_collapsed,
            "sidebar_width": self._last_sidebar_width,
            "sidebar_side": self.sidebar_side(),
            "config_panel_width": self._config_panel_width,
            "config_panel_visible": (
                self._config_panel_preferred_visible
                if self._config_panel_auto_hidden
                else not self.config_panel.isHidden()
            ),
            "notifications_height": self.notifications_dock.height(),
            "notifications_visible": self._notifications_preferred_visible,
            "tabs_position": self.tabs_position(),
        }
        settings.save(paths.settings_file())
        service = getattr(self.ctx, "share_service", None)
        if service is not None:
            try:
                service.server.stop()
            except Exception:
                log.exception("error stopping the share server on shutdown")
        super().closeEvent(event)
        self._closed_once = True
        if event.isAccepted():
            # quitOnLastWindowClosed is off, so nothing else will end the
            # process — do it ourselves now that the window is really going
            # away (not just hidden, e.g. by the tray's "Show / hide").
            tray = getattr(self, "_tray", None)
            if tray is not None:
                tray.hide()
            app = QApplication.instance()
            if app is not None:
                app.quit()
