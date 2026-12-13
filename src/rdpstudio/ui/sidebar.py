"""Left sidebar: saved-connection tree with classic or icon-rail navigation."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QStackedWidget,
    QTabBar,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.models import Session
from ..core.plugin import registry
from ..core.store import SessionStore
from . import theme
from .theme import icon, palette, protocol_badge, toolbar_icon
from .widgets import EmptyState

ROLE_ID = Qt.ItemDataRole.UserRole + 1
ROLE_GROUP = Qt.ItemDataRole.UserRole + 2

# Pseudo-folder marker for the "Recent" section (never a real group name).
RECENT_GROUP_SENTINEL = "\x00recent"

_PROTO_ICONS = {"rdp": "windows", "ssh": "terminal", "local": "console"}


class SessionTree(QWidget):
    """Saved sessions with groups, search filter, context actions."""

    connectRequested = Signal(str)  # session id
    editRequested = Signal(str)
    duplicateRequested = Signal(str)
    deleteRequested = Signal(str)
    sftpRequested = Signal(str)
    newFolderRequested = Signal()
    newSessionRequested = Signal()
    localTerminalRequested = Signal()
    sideFlipRequested = Signal()  # Ctrl+Shift+B / double-click the grip
    collapseRequested = Signal()  # rail chevron → collapse the whole panel
    quickConnectRequested = Signal()  # Enter in the sidebar quick-connect box
    selectionChanged = Signal(str)  # selected saved-session id, or empty for folders
    # Tools-page rows (MobaXterm's Tools pane mirrors the Tools menu)
    networkToolsRequested = Signal()
    keyUtilityRequested = Signal()
    rdpServerRequested = Signal()
    paletteRequested = Signal()
    settingsRequested = Signal()

    def __init__(self, store: SessionStore, parent: QWidget | None = None, settings=None) -> None:
        super().__init__(parent)
        self.store = store
        self._settings = settings
        self._filter = ""
        self._tag_filter = ""
        self._favorites_only = False
        self._classic_mode = False
        self.setObjectName("sidebar")
        # Buttons whose icons are re-tinted on a live theme switch
        self._themed_buttons: list[tuple[QPushButton, str]] = []

        # Alternate MobaXterm layout: a vertical tab rail on the far left,
        # next to the quick-connect box and Explorer-style tree. The default
        # mRemoteNG theme hides this rail and exposes the same pages inline.
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._rail_column = QWidget()
        self._rail_column.setObjectName("railColumn")
        rc = QVBoxLayout(self._rail_column)
        rc.setContentsMargins(0, 2, 0, 0)
        rc.setSpacing(2)
        rc.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        # Collapse chevron — MobaXterm's « / » button above the rail tabs.
        # It points at the window edge the panel folds into (left-docked
        # panels show «, right-docked ones »). Wired to MainWindow's
        # _toggle_sidebar(False) — the same path as Ctrl+B.
        self.collapse_btn = QPushButton("«")
        self.collapse_btn.setObjectName("railCollapse")
        self.collapse_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.collapse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.collapse_btn.setToolTip(
            "Collapse the sidebar (Ctrl+B)\n"
            "Bring it back with Ctrl+B, View → Toggle Sidebar, or the Sessions toolbar button"
        )
        self.collapse_btn.setAccessibleName("Collapse sidebar")
        self.collapse_btn.setFixedSize(24, 20)
        self.collapse_btn.clicked.connect(self.collapseRequested.emit)
        rc.addWidget(self.collapse_btn, 0, Qt.AlignmentFlag.AlignHCenter)

        self.rail = QTabBar()
        self.rail.setObjectName("sideRail")
        self.rail.setShape(QTabBar.Shape.RoundedWest)
        self.rail.setDrawBase(False)
        self.rail.setExpanding(False)
        self.rail.setUsesScrollButtons(False)
        self.rail.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.rail.setIconSize(QSize(15, 15))
        self.rail.addTab("Sessions")
        self.rail.addTab("Tools")
        # Coloured rail glyphs, MobaXterm-style: blue sessions/server tile,
        # gray tools gear (toolbar_icon re-tints on a live theme switch).
        self.rail.setTabIcon(0, toolbar_icon("server"))
        self.rail.setTabIcon(1, toolbar_icon("gear"))
        self.rail.setTabToolTip(0, "Saved sessions")
        self.rail.setTabToolTip(1, "Tools & utilities")
        rc.addWidget(self.rail, 0)
        outer.addWidget(self._rail_column, 0, Qt.AlignmentFlag.AlignTop)

        self.pages = QStackedWidget()
        outer.addWidget(self.pages, 1)
        self.rail.currentChanged.connect(self.pages.setCurrentIndex)

        # ---- page 0: Sessions -------------------------------------------
        page = QWidget()
        page.setObjectName("sidebarPanel")
        layout = QVBoxLayout(page)
        self._page_layout = layout
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        def make_btn(label, icon_name, tip, cb, primary=False):
            b = QPushButton(label)
            b.setIcon(toolbar_icon(icon_name))
            self._themed_buttons.append((b, icon_name))
            b.setObjectName("ghost")
            b.setProperty("iconOnly", True)
            b.setStyleSheet("min-width: 0px; max-width: 26px; min-height: 0px; padding: 0px;")
            b.setToolTip(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(cb)
            b.setFixedSize(26, 26)
            b.setIconSize(QSize(15, 15))
            return b

        # Panel title and dock controls. In the classic theme, actions move to
        # their own compact row beneath the blue Connections caption.
        header = QWidget()
        header.setObjectName("sideHeader")
        self._side_header = header
        hl = QHBoxLayout(header)
        hl.setContentsMargins(4, 2, 2, 2)
        hl.setSpacing(4)
        self._header_layout = hl

        title = QLabel("Sessions")
        title.setObjectName("sideTitle")
        self._side_title = title
        hl.addWidget(title)

        self._count_label = QLabel("")
        self._count_label.setObjectName("sideCount")
        self._count_label.setToolTip("Number of saved sessions")
        hl.addWidget(self._count_label)
        hl.addStretch(1)

        btn_new = make_btn("", "plus", "New session (Ctrl+N)", self.newSessionRequested.emit, primary=True)
        btn_new.setObjectName("sideNew")
        btn_local = make_btn(
            "",
            "console",
            "Open a local shell in a new tab (Ctrl+Shift+T)",
            self.localTerminalRequested.emit,
        )
        btn_folder = make_btn("", "folder", "New folder", self.newFolderRequested.emit)
        self._btn_new = btn_new
        self._btn_local = btn_local
        self._btn_folder = btn_folder
        self._action_buttons = [btn_new, btn_local, btn_folder]

        self._classic_tools_btn = make_btn(
            "", "gear", "Open tools", lambda: self.rail.setCurrentIndex(1)
        )
        self._classic_tools_btn.setObjectName("classicTools")
        self._classic_tools_btn.setAccessibleName("Open tools")
        self._classic_tools_btn.setVisible(False)
        hl.addWidget(self._classic_tools_btn)

        self._classic_collapse_btn = QPushButton("×")
        self._classic_collapse_btn.setObjectName("classicCollapse")
        self._classic_collapse_btn.setFixedSize(22, 22)
        self._classic_collapse_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._classic_collapse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._classic_collapse_btn.setToolTip("Close the Connections panel (Ctrl+B to reopen)")
        self._classic_collapse_btn.setAccessibleName("Close Connections panel")
        self._classic_collapse_btn.clicked.connect(self.collapseRequested.emit)
        self._classic_collapse_btn.setVisible(False)
        hl.addWidget(self._classic_collapse_btn)

        self.dock_grip = QPushButton()
        self.dock_grip.setObjectName("dockGrip")
        self.dock_grip.setProperty("iconOnly", True)
        self.dock_grip.setStyleSheet("min-width: 0px; max-width: 24px; min-height: 0px; padding: 0px;")
        self.dock_grip.setIcon(icon("grip"))
        self.dock_grip.setIconSize(QSize(14, 14))
        self.dock_grip.setFixedSize(24, 24)
        self.dock_grip.setCursor(Qt.CursorShape.OpenHandCursor)
        self.dock_grip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.dock_grip.setToolTip(
            "Drag to move the Connections panel to the left or right edge\n"
            "Double-click to move it to the other side (Ctrl+Shift+B)"
        )
        self.dock_grip.installEventFilter(self)
        hl.addWidget(self.dock_grip)
        layout.addWidget(header)

        self._action_row = QWidget(page)
        self._action_row.setObjectName("sideActions")
        action_layout = QHBoxLayout(self._action_row)
        action_layout.setContentsMargins(2, 1, 2, 1)
        action_layout.setSpacing(2)
        self._action_layout = action_layout
        for button in self._action_buttons:
            action_layout.addWidget(button)
        action_layout.addStretch(1)
        layout.addWidget(self._action_row)

        # Quick connect — top-of-panel box: type user@host[:port] and hit Enter.
        self.side_quick = QLineEdit()
        self.side_quick.setObjectName("sideQuick")
        self.side_quick.setPlaceholderText("Quick connect")
        self.side_quick.setClearButtonEnabled(True)
        self.side_quick.setMinimumWidth(0)
        self.side_quick.setFixedHeight(28)
        self.side_quick.setAccessibleName("Quick connect from sidebar")
        self.side_quick.setToolTip(
            "Connect to [user@]host[:port] — Auto routes SSH/RDP; use the toolbar selector to force a protocol (Enter)"
        )
        self._side_quick_action = self.side_quick.addAction(
            icon("connect"), QLineEdit.ActionPosition.LeadingPosition
        )
        self._side_quick_action.setToolTip("Quick connect (Enter)")
        self.side_quick.returnPressed.connect(self.quickConnectRequested.emit)
        layout.addWidget(self.side_quick)

        # Filter row — full width for search + tag filter so neither truncates
        bar_wrap = QWidget()
        bl = QHBoxLayout(bar_wrap)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(6)

        # Search — inline filter box
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText("Find a session…")
        self.search.setClearButtonEnabled(True)
        self._search_action = self.search.addAction(
            icon("search"), QLineEdit.ActionPosition.LeadingPosition
        )
        self._search_action.setToolTip("Filter sessions by name, host, tag or folder")
        self.search.textChanged.connect(self._on_search)
        self.search.setFixedHeight(28)
        bl.addWidget(self.search, 1)

        self.favorite_filter = QToolButton()
        self.favorite_filter.setObjectName("favoriteFilter")
        self.favorite_filter.setIcon(toolbar_icon("star"))
        self.favorite_filter.setIconSize(QSize(15, 15))
        self.favorite_filter.setCheckable(True)
        self.favorite_filter.setAutoRaise(True)
        self.favorite_filter.setFixedSize(28, 28)
        self.favorite_filter.setAccessibleName("Show favorite connections only")
        self.favorite_filter.setToolTip("Show favorite connections only (Ctrl+Alt+F)")
        self.favorite_filter.setStatusTip("Filter the Sessions tree to favorites only")
        self.favorite_filter.toggled.connect(self._on_favorites_filter)
        bl.addWidget(self.favorite_filter, 0)

        # Tag/category filter — keeps large connection inventories scannable
        # without replacing the folder tree. Hidden until at least one tag
        # exists, so empty/new installs keep the compact chrome.
        self.tag_filter = QComboBox()
        self.tag_filter.setObjectName("tagFilter")
        self.tag_filter.setMinimumHeight(28)
        self.tag_filter.setMinimumWidth(94)
        self.tag_filter.setMaximumWidth(112)
        self.tag_filter.setStyleSheet("padding-left: 7px; padding-right: 22px; font-size: 12px;")
        self.tag_filter.setToolTip("Filter sessions by tag/category")
        self.tag_filter.setAccessibleName("Filter sessions by tag")
        self.tag_filter.currentIndexChanged.connect(self._on_tag_filter)
        bl.addWidget(self.tag_filter)
        self._filter_wrap = bar_wrap
        layout.addWidget(bar_wrap)

        # Debounce typing
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(140)
        self._search_timer.timeout.connect(self.reload)

        # Tree — Explorer rows, keyboard navigable (styled via #sessionTree QSS)
        self.tree = QTreeWidget()
        self.tree.setObjectName("sessionTree")
        self.tree.setAccessibleName("Saved sessions list")
        self.tree.setHeaderHidden(True)
        self.tree.setAlternatingRowColors(False)
        self.tree.setAnimated(False)
        self.tree.setIndentation(16)
        self.tree.setRootIsDecorated(True)
        self.tree.setIconSize(QSize(16, 16))
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._context_menu)
        self.tree.itemActivated.connect(self._double_clicked)
        self.tree.currentItemChanged.connect(self._current_item_changed)
        self.tree.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        layout.addWidget(self.tree, 1)

        # Empty states — shown instead of the tree
        self._empty_state = EmptyState(
            icon_name="panel",
            title="No sessions yet",
            subtitle="Save a connection, import your ~/.ssh/config, or use quick connect in the toolbar.",
            action_text="New session…",
            action_callback=lambda: self.newSessionRequested.emit(),
        )
        self._empty_state.setVisible(False)
        layout.addWidget(self._empty_state, 1)

        self._no_match_state = EmptyState(
            icon_name="search",
            title="No matching sessions",
            subtitle="Try a different name, host, tag or folder.",
            action_text="Clear search",
            action_callback=self.search.clear,
        )
        self._no_match_state.setVisible(False)
        layout.addWidget(self._no_match_state, 1)

        self._no_favorites_state = EmptyState(
            icon_name="star",
            title="No favorites yet",
            subtitle="Pin a saved connection to keep it here. Create or import one if the tree is empty.",
            action_text="Show all sessions",
            action_callback=self.toggle_favorites,
        )
        self._no_favorites_state.setVisible(False)
        layout.addWidget(self._no_favorites_state, 1)

        # Footer hint — plain caption
        self._hint = QLabel("Double-click to connect · right-click for actions")
        self._hint.setObjectName("caption")
        self._hint.setWordWrap(True)
        self._hint.setToolTip("Keyboard: Up/Down to move, Enter to connect, Menu key for actions")
        layout.addWidget(self._hint)
        self.pages.addWidget(page)

        # ---- page 1: Tools --------------------------------------------
        tools = QWidget()
        tools.setObjectName("sidebarPanel")
        tl = QVBoxLayout(tools)
        tl.setContentsMargins(4, 4, 4, 4)
        tl.setSpacing(4)
        tools_header = QWidget()
        tools_header_layout = QHBoxLayout(tools_header)
        tools_header_layout.setContentsMargins(4, 2, 2, 2)
        tools_header_layout.setSpacing(6)
        t_title = QLabel("Tools")
        t_title.setObjectName("sideTitle")
        self._tools_title = t_title
        tools_header_layout.addWidget(t_title)
        tools_header_layout.addStretch(1)
        self._classic_connections_btn = QPushButton("Connections")
        self._classic_connections_btn.setObjectName("classicConnections")
        self._classic_connections_btn.setIcon(toolbar_icon("server"))
        self._classic_connections_btn.setToolTip("Return to saved connections")
        self._classic_connections_btn.clicked.connect(lambda: self.rail.setCurrentIndex(0))
        self._classic_connections_btn.setVisible(False)
        tools_header_layout.addWidget(self._classic_connections_btn)
        self.pages.currentChanged.connect(
            lambda index: self._classic_connections_btn.setVisible(self._classic_mode and index == 1)
        )
        tl.addWidget(tools_header)
        self.tools_list = QTreeWidget()
        self.tools_list.setObjectName("sessionTree")
        self.tools_list.setAccessibleName("Tools list")
        self.tools_list.setHeaderHidden(True)
        self.tools_list.setRootIsDecorated(False)
        self.tools_list.setIconSize(QSize(16, 16))
        self._tool_items: list[tuple[QTreeWidgetItem, str]] = []
        # MobaXterm's Tools pane mirrors the Tools menu: session actions
        # first, then the standalone utilities (double- or single-click).
        for label, icon_name, signal_name in (
            ("Local terminal", "console", "localTerminalRequested"),
            ("New session…", "plus", "newSessionRequested"),
            ("New folder…", "folder", "newFolderRequested"),
            ("Network tools…", "server", "networkToolsRequested"),
            ("SSH key utility…", "key", "keyUtilityRequested"),
            ("RDP servers…", "windows", "rdpServerRequested"),
            ("Command palette…", "search", "paletteRequested"),
            ("Settings…", "gear", "settingsRequested"),
        ):
            it = QTreeWidgetItem([label])
            it.setIcon(0, toolbar_icon(icon_name))
            it.setData(0, ROLE_GROUP, signal_name)
            it.setToolTip(0, label.rstrip("…"))
            self.tools_list.addTopLevelItem(it)
            self._tool_items.append((it, icon_name))
        self.tools_list.itemDoubleClicked.connect(self._tool_activated)
        self.tools_list.itemClicked.connect(self._tool_activated)
        tl.addWidget(self.tools_list, 1)
        t_hint = QLabel("Click a tool — everything here is also in the Tools menu.")
        t_hint.setObjectName("caption")
        t_hint.setWordWrap(True)
        tl.addWidget(t_hint)
        self.pages.addWidget(tools)

        self._side = "left"
        self.reload()
        self._apply_visual_mode()

    def _apply_visual_mode(self) -> None:
        """Switch between the classic Connections pane and the icon rail."""
        classic = theme.is_classic_theme()
        self._classic_mode = classic
        self.setProperty("classic", classic)
        self._rail_column.setVisible(not classic)
        self._side_header.setProperty("classic", classic)
        self._side_title.setText("Connections" if classic else "Sessions")
        self._count_label.setVisible(bool(self.store.sessions()) and not classic)
        self._btn_local.setVisible(not classic)
        self._btn_new.setFixedSize(22 if classic else 26, 22 if classic else 26)
        self._btn_local.setFixedSize(22 if classic else 26, 22 if classic else 26)
        self._btn_folder.setFixedSize(22 if classic else 26, 22 if classic else 26)
        self._classic_tools_btn.setFixedSize(22 if classic else 26, 22 if classic else 26)
        for button in (self._btn_new, self._btn_local, self._btn_folder, self._classic_tools_btn):
            button.setIconSize(QSize(14 if classic else 15, 14 if classic else 15))
        if classic:
            for button in self._action_buttons:
                if self._action_layout.indexOf(button) < 0:
                    self._header_layout.removeWidget(button)
                    self._action_layout.insertWidget(self._action_layout.count() - 1, button)
            self._action_row.setVisible(True)
            self._page_layout.removeWidget(self._filter_wrap)
            self._page_layout.insertWidget(self._page_layout.indexOf(self._hint), self._filter_wrap)
        else:
            if self._header_layout.indexOf(self._btn_new) < 0:
                for button in self._action_buttons:
                    self._action_layout.removeWidget(button)
                index = self._header_layout.indexOf(self._classic_tools_btn)
                for offset, button in enumerate(self._action_buttons):
                    self._header_layout.insertWidget(index + offset, button)
            self._action_row.setVisible(False)
            self._page_layout.removeWidget(self._filter_wrap)
            self._page_layout.insertWidget(self._page_layout.indexOf(self.tree), self._filter_wrap)
        self.side_quick.setVisible(not classic)
        self._hint.setVisible(not classic)
        self.search.setPlaceholderText("Search" if classic else "Find a session…")
        self.tag_filter.setVisible(bool(self.tag_filter.count() > 1) and not classic)
        self._classic_tools_btn.setVisible(classic)
        self._classic_collapse_btn.setVisible(classic)
        self._classic_collapse_btn.setText("×")
        self.dock_grip.setVisible(True)
        self._classic_connections_btn.setVisible(classic and self.pages.currentIndex() == 1)
        for widget in (self, self._side_header, self._action_row):
            style = widget.style()
            style.unpolish(widget)
            style.polish(widget)
            widget.update()

    # ------------------------------------------------------------------
    # Docking
    # ------------------------------------------------------------------
    def side(self) -> str:
        """``"left"`` or ``"right"`` — the window edge the panel sits on."""
        return self._side

    def set_side(self, side: str) -> None:
        """Mirror the panel for the given window edge.

        The vertical Sessions/Tools rail always hugs the *outer* edge, so on
        a right-docked panel it moves behind the pages instead of in front of
        them, and it rounds the other way. The QSS border flip keys off the
        ``side`` dynamic property (see QWidget#sidebar in theme_qss).
        """
        side = "right" if str(side).lower().startswith("r") else "left"
        self._side = side
        self.rail.setShape(
            QTabBar.Shape.RoundedEast if side == "right" else QTabBar.Shape.RoundedWest
        )
        # The chevron points at the edge the panel folds into.
        if hasattr(self, "collapse_btn"):
            self.collapse_btn.setText("»" if side == "right" else "«")
        if hasattr(self, "_classic_collapse_btn"):
            self._classic_collapse_btn.setText("×")
        outer = self.layout()
        if outer is not None:
            # addWidget moves an item that is already in the layout to the end
            outer.addWidget(self._rail_column, 0, Qt.AlignmentFlag.AlignTop)
            if side == "left":
                outer.insertWidget(0, self._rail_column, 0, Qt.AlignmentFlag.AlignTop)
        self.setProperty("side", side)
        style = self.style()
        style.unpolish(self)
        style.polish(self)
        self.update()

    # ------------------------------------------------------------------
    def eventFilter(self, obj, event) -> bool:  # noqa: N802 — Qt naming
        """Double-clicking the grip flips the panel to the other edge."""
        if obj is getattr(self, "dock_grip", None) and event.type() == QEvent.Type.MouseButtonDblClick:
            self.sideFlipRequested.emit()
            return True
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------
    def reload(self) -> None:
        self.tree.setUpdatesEnabled(False)
        try:
            self._reload()
        finally:
            self.tree.setUpdatesEnabled(True)

    def _reload(self) -> None:
        selected_id = self.selected_session_id()
        self._items_by_id: dict[str, QTreeWidgetItem] = {}
        self.tree.clear()
        reg = registry()
        sessions = self.store.sessions()
        total = len(sessions)
        self._sync_tag_filter(sessions)
        filter_active = bool(self._filter or self._tag_filter or self._favorites_only)

        # Count badge — styled by the global QSS (#sideCount)
        self._count_label.setText(str(total) if total else "")
        self._count_label.setVisible(bool(total) and not self._classic_mode)

        if self._favorites_only:
            sessions = [s for s in sessions if s.favorite]

        if self._tag_filter:
            sessions = [s for s in sessions if self._tag_filter in set(s.tags)]

        if self._filter:
            needle = self._filter.lower()
            sessions = [
                s for s in sessions
                if needle in s.display_name().lower()
                or needle in (s.host or "").lower()
                or needle in " ".join(s.tags).lower()
                or needle in s.group.lower()
            ]

        groups: dict[str, list[Session]] = {}
        for s in sessions:
            groups.setdefault(s.group or "", []).append(s)
        if not filter_active:
            # Show empty folders too: a freshly created folder owns no
            # sessions yet, but it was saved and must be visible (and
            # renamable/deletable) in the tree. While searching, empty
            # folders stay hidden — they can never match the filter.
            for name in self.store.groups():
                groups.setdefault(name, [])

        # Recent section — last-connected sessions, newest first. Hidden
        # while filtering (the filter already surfaces them by name).
        if not filter_active and self._settings is not None:
            recents: list[Session] = []
            for sid in list(getattr(self._settings, "recent_session_ids", []) or []):
                s = self.store.get(sid)
                if s is not None:
                    recents.append(s)
            if recents:
                recent_folder = QTreeWidgetItem(["Recent"])
                recent_folder.setData(0, ROLE_GROUP, RECENT_GROUP_SENTINEL)
                recent_folder.setIcon(0, toolbar_icon("clock"))
                recent_folder.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                recent_folder.setToolTip(0, "Recently connected sessions (right-click to clear)")
                for s in recents:
                    self._add_session_item(recent_folder, s, reg)
                self.tree.addTopLevelItem(recent_folder)
                recent_folder.setExpanded(True)

        # top-level sessions first — pinned sessions float to the top
        def _sort_key(x: Session):
            return (not x.favorite, x.display_name().lower())

        for s in sorted(groups.get("", []), key=_sort_key):
            self._add_session_item(self.tree.invisibleRootItem(), s, reg)
        for name in sorted(g for g in groups if g):
            folder = QTreeWidgetItem([name])
            folder.setData(0, ROLE_GROUP, name)
            folder.setIcon(0, toolbar_icon("folder"))
            folder.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            folder.setToolTip(0, f"Folder: {name} ({len(groups[name])} sessions)")
            for s in sorted(groups[name], key=_sort_key):
                self._add_session_item(folder, s, reg)
            self.tree.addTopLevelItem(folder)
            folder.setExpanded(True)

        if filter_active:
            self.tree.expandAll()

        self._sync_empty_states()
        selected_item = self._items_by_id.get(selected_id or "")
        if selected_item is not None:
            self.tree.setCurrentItem(selected_item)
        else:
            self.selectionChanged.emit("")

    def _sync_empty_states(self) -> None:
        """Show the right empty state (or the tree) for the current filters."""
        visible_items = self.tree.topLevelItemCount()
        has_data = bool(self.store.sessions() or self.store.groups())
        filter_active = bool(self._filter or self._tag_filter or self._favorites_only)
        favorites_only = self._favorites_only and not self._filter and not self._tag_filter

        if filter_active:
            show_no_match = visible_items == 0
            show_no_favorites = show_no_match and favorites_only
            self.tree.setVisible(not show_no_match)
            self._empty_state.setVisible(False)
            self._no_match_state.setVisible(show_no_match and not show_no_favorites)
            self._no_favorites_state.setVisible(show_no_favorites)
        else:
            show_empty = not has_data
            self.tree.setVisible(not show_empty)
            self._empty_state.setVisible(show_empty)
            self._no_match_state.setVisible(False)
            self._no_favorites_state.setVisible(False)

    def _sync_tag_filter(self, sessions: list[Session]) -> None:
        """Refresh the tag/category dropdown while preserving the selection."""
        tags = sorted({tag for s in sessions for tag in s.tags if tag})
        blocker = self.tag_filter.blockSignals(True)
        try:
            current = self._tag_filter
            self.tag_filter.clear()
            self.tag_filter.addItem("All tags", "")
            for tag in tags:
                self.tag_filter.addItem(f"#{tag}", tag)
            idx = self.tag_filter.findData(current)
            if idx < 0:
                self._tag_filter = ""
                idx = 0
            self.tag_filter.setCurrentIndex(idx)
            self.tag_filter.setVisible(bool(tags) and not self._classic_mode)
        finally:
            self.tag_filter.blockSignals(blocker)

    def _add_session_item(self, parent, s: Session, reg) -> None:
        pinned = bool(s.favorite)
        label = f"★ {s.display_name()}" if pinned else s.display_name()
        item = QTreeWidgetItem([label])
        item.setData(0, ROLE_ID, s.id)
        plugin = reg.get(s.protocol)
        icon_name = plugin.icon_name if plugin else "server"
        # Protocol mini-badge: colour-coded (SSH/RDP/local) rounded tile
        item.setIcon(0, protocol_badge(s.protocol, _PROTO_ICONS.get(s.protocol, icon_name)))
        tooltip = f"{s.protocol.upper()} · {s.target()}"
        if s.description:
            tooltip += f"\n{s.description}"
        if s.tags:
            tooltip += f"\nTags: {', '.join(s.tags)}"
        if s.jump_session_id:
            tooltip += "\n(via jump host)"
        if pinned:
            tooltip += "\nPinned — right-click to unpin"
        item.setToolTip(0, tooltip)
        parent.addChild(item)
        self._items_by_id[s.id] = item

    def _on_tag_filter(self, _index: int) -> None:
        self._tag_filter = self.tag_filter.currentData() or ""
        self.reload()

    def _on_favorites_filter(self, enabled: bool) -> None:
        self._favorites_only = bool(enabled)
        if self._favorites_only:
            self.favorite_filter.setAccessibleName("Show all saved connections")
            self.favorite_filter.setToolTip("Show all saved connections (Ctrl+Alt+F)")
            self.favorite_filter.setStatusTip("Clear the favorites-only filter")
        else:
            self.favorite_filter.setAccessibleName("Show favorite connections only")
            self.favorite_filter.setToolTip("Show favorite connections only (Ctrl+Alt+F)")
            self.favorite_filter.setStatusTip("Filter the Sessions tree to favorites only")
        self.reload()

    def toggle_favorites(self) -> None:
        """Toggle the favorites-only filter and keep keyboard navigation nearby."""
        self.favorite_filter.setChecked(not self.favorite_filter.isChecked())
        self.search.setFocus()

    def _on_search(self, text: str) -> None:
        self._filter = text.strip()
        self._search_timer.start()

    def refresh_theme(self) -> None:
        """Re-tint icons and update the pane layout after a theme switch."""
        self._apply_visual_mode()
        # Rebuilding the tree re-renders the protocol badges and icons in
        # the new palette's colours.
        self.reload()
        self._search_action.setIcon(icon("search"))
        self.favorite_filter.setIcon(toolbar_icon("star"))
        self._side_quick_action.setIcon(icon("connect"))
        self.dock_grip.setIcon(icon("grip"))
        self.rail.setTabIcon(0, toolbar_icon("server"))
        self.rail.setTabIcon(1, toolbar_icon("gear"))
        self._classic_connections_btn.setIcon(toolbar_icon("server"))
        for btn, icon_name in self._themed_buttons:
            btn.setIcon(toolbar_icon(icon_name))
        for it, icon_name in getattr(self, "_tool_items", []):
            it.setIcon(0, toolbar_icon(icon_name))

    def _tool_activated(self, item: QTreeWidgetItem, _col: int = 0) -> None:
        """Tools page rows fire the same signals as the buttons/menu."""
        name = item.data(0, ROLE_GROUP)
        sig = getattr(self, str(name), None)
        if sig is not None:
            sig.emit()

    # -- events -----------------------------------------------------------
    def _double_clicked(self, item: QTreeWidgetItem, _col: int) -> None:
        session_id = item.data(0, ROLE_ID)
        if session_id:
            self.connectRequested.emit(session_id)

    def _current_item_changed(
        self,
        item: QTreeWidgetItem | None,
        _previous: QTreeWidgetItem | None = None,
    ) -> None:
        session_id = item.data(0, ROLE_ID) if item is not None else ""
        self.selectionChanged.emit(str(session_id or ""))

    def selected_session_id(self) -> str | None:
        item = self.tree.currentItem()
        if item is None:
            return None
        return item.data(0, ROLE_ID)

    def selected_group(self) -> str:
        item = self.tree.currentItem()
        if item is None:
            return ""
        group = item.data(0, ROLE_GROUP)
        if group and str(group) != RECENT_GROUP_SENTINEL:
            return str(group)
        session_id = item.data(0, ROLE_ID)
        if session_id:
            s = self.store.get(session_id)
            if s:
                return s.group
        return ""

    def _context_menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        menu = QMenu(self)
        if item is not None:
            session_id = item.data(0, ROLE_ID)
            if session_id:
                s = self.store.get(session_id)
                pinned = bool(s and s.favorite)
                menu.addAction(icon("connect"), "Connect", lambda: self.connectRequested.emit(session_id))
                if s and s.protocol == "ssh":
                    menu.addAction(icon("folder"), "Browse files (SFTP)", lambda: self.sftpRequested.emit(session_id))
                pin_icon = icon("star", palette()["warn"]) if pinned else icon("star")
                menu.addAction(
                    pin_icon,
                    "Unpin session" if pinned else "Pin session",
                    lambda: self._toggle_pin(session_id),
                )
                menu.addSeparator()
                menu.addAction(icon("edit"), "Edit…", lambda: self.editRequested.emit(session_id))
                menu.addAction(icon("plus"), "Duplicate", lambda: self.duplicateRequested.emit(session_id))
                self._add_move_submenu(menu, session_id, s.group if s else "")
                menu.addSeparator()
                menu.addAction(icon("trash"), "Delete", lambda: self.deleteRequested.emit(session_id))
            elif item.data(0, ROLE_GROUP):
                group = item.data(0, ROLE_GROUP)
                if str(group) == RECENT_GROUP_SENTINEL:
                    menu.addAction(
                        icon("trash"),
                        "Clear recent list",
                        self.clear_recents,
                    )
                else:
                    menu.addAction(
                        icon("edit"),
                        "Rename folder…",
                        lambda: self._rename_group(str(group)),
                    )
                    menu.addAction(
                        icon("trash"),
                        "Delete folder",
                        lambda: (self.store.delete_group(str(group)), self.reload()),
                    )
            menu.exec(self.tree.viewport().mapToGlobal(pos))
            return
        menu.addAction(icon("plus"), "New session…", self.newSessionRequested.emit)
        menu.addAction(icon("folder"), "New folder…", self.newFolderRequested.emit)
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def _add_move_submenu(self, menu: QMenu, session_id: str, current: str) -> None:
        """'Move to folder' submenu: every folder, plus new/remove options."""
        from PySide6.QtWidgets import QInputDialog

        groups = self.store.groups()
        move_menu = QMenu("Move to folder", menu)
        move_menu.setIcon(icon("folder"))
        for name in groups:
            action = move_menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(name == current)
            if name != current:
                action.triggered.connect(
                    lambda _checked=False, n=name: self.move_session_to_group(session_id, n)
                )
        if groups:
            move_menu.addSeparator()
        if current:
            move_menu.addAction(
                "Remove from folder (top level)",
                lambda: self.move_session_to_group(session_id, ""),
            )
        def _new_and_move() -> None:
            name, ok = QInputDialog.getText(self, "New folder", "Folder name:")
            if ok and name and name != current:
                self.move_session_to_group(session_id, name.strip())

        move_menu.addAction("New folder…", _new_and_move)
        menu.addMenu(move_menu)

    def clear_recents(self) -> None:
        """Empty the Recent section (sessions themselves are kept)."""
        if self._settings is None:
            return
        self._settings.recent_session_ids = []
        try:
            from ..core import paths as _paths

            self._settings.save(_paths.settings_file())
        except Exception:  # noqa: BLE001 — clearing memory is the point; save is bonus
            pass
        self.reload()

    def move_session_to_group(self, session_id: str, group: str) -> None:
        """Assign a session to a folder ("" = top level) and refresh the tree."""
        s = self.store.get(session_id)
        if s is None or s.group == group:
            return
        self.store.update(session_id, lambda c: setattr(c, "group", group))
        self.reload()

    def _toggle_pin(self, session_id: str) -> None:
        def _flip(s) -> None:
            s.favorite = not s.favorite

        if self.store.update(session_id, _flip) is None:
            return
        self.reload()

    def _rename_group(self, group: str) -> None:
        from PySide6.QtWidgets import QInputDialog

        name, ok = QInputDialog.getText(self, "Rename folder", "New name:", text=group)
        if ok and name:
            self.store.rename_group(group, name)
            self.reload()

    def prompt_new_folder(self) -> None:
        from PySide6.QtWidgets import QInputDialog

        name, ok = QInputDialog.getText(self, "New folder", "Folder name:")
        if ok and name:
            self.store.ensure_group(name)
            self.reload()
