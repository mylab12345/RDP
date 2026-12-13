"""Regression coverage for the classic mRemoteNG-style connection manager."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.gui


def test_default_workbench_quick_connect_keeps_ssh_and_rdp_routes(home, qtapp) -> None:
    from rdpstudio.core.events import EventBus
    from rdpstudio.core.plugin import SessionContext
    from rdpstudio.core.settings import Settings
    from rdpstudio.core.store import SessionStore
    from rdpstudio.core.vault import CredentialVault
    from rdpstudio.ui import theme
    from rdpstudio.ui.main_window import MainWindow
    from rdpstudio.ui.prompter import HeadlessPromptProvider

    settings = Settings()
    settings.animations = False
    bus = EventBus()
    ctx = SessionContext(
        settings=settings,
        store=SessionStore(home / "sessions.json"),
        vault=CredentialVault(home / "vault.bin"),
        bus=bus,
        prompter=HeadlessPromptProvider(),
    )
    theme.apply_theme(qtapp, settings.theme, animations=False)
    win = MainWindow(ctx)
    opened = []
    win.open_session = opened.append

    assert settings.theme == "mremoteng"
    assert not theme.is_dark_theme(settings.theme)
    assert win.sidebar._classic_mode
    assert win.sidebar._side_title.text() == "Connections"
    assert win.main_splitter.count() == 2
    assert win.main_splitter.widget(0) is win.sidebar_dock
    assert win.sidebar_splitter.count() == 1
    assert win.sidebar_splitter.widget(0) is win.sidebar
    assert win.content_splitter.count() == 2
    assert win.content_splitter.widget(1) is win.config_panel
    assert win.config_panel._classic_mode
    assert win._blank_workspace.isHidden() is False
    assert win._empty.isHidden()
    assert win.sidebar.side_quick.isHidden()
    assert win._toolbar.property("classic") is True
    assert win._quick_wrap.property("classic") is True
    assert win._quick_label.text() == "Connect:"
    assert win._quick_protocol.currentData() == "auto"
    assert not win._quick_protocol.isHidden()
    assert win.notifications_dock.isHidden()
    assert not win.statusBar().isHidden()
    assert [action.text().replace("&", "") for action in win.menuBar().actions()] == [
        "File", "View", "Tools", "Help"
    ]

    win.quick.setText("ops@linux.example")
    win.quick_connect()
    win.quick.setText("admin@windows.example:3389")
    win.quick_connect()

    assert [(session.protocol, session.port, session.username) for session in opened] == [
        ("ssh", 22, "ops"),
        ("rdp", 3389, "admin"),
    ]
    assert len(ctx.store.sessions()) == 2

    first = next(session for session in ctx.store.sessions() if session.username == "ops")
    item = win.sidebar._items_by_id[first.id]
    win.sidebar.tree.setCurrentItem(item)
    assert win.config_panel._session_id == first.id
    assert win.config_panel._fields["name"].text() == first.display_name()
    assert win.config_panel._fields["protocol"].text() == first.protocol.upper()
    assert win.config_panel._fields["host"].text() == first.host
    assert win.config_panel._fields["port"].text() == str(first.port)

    # The tree activation and inspector Connect paths both open a fresh tab.
    win.sidebar._double_clicked(item, 0)
    assert opened[-1].id == first.id
    win.config_panel._connect_button.click()
    assert opened[-1].id == first.id

    # The optional protocol selector changes only explicit selections; Auto
    # above continues to preserve the existing :3389 routing rule.
    win._quick_protocol.setCurrentIndex(win._quick_protocol.findData("rdp"))
    win.quick.setText("jump@rdp.example")
    win.quick_connect()
    assert (opened[-1].protocol, opened[-1].port, opened[-1].username) == (
        "rdp", 3389, "jump"
    )
    win._quick_protocol.setCurrentIndex(win._quick_protocol.findData("ssh"))
    win.quick.setText("ops@ssh.example:3389")
    win.quick_connect()
    assert (opened[-1].protocol, opened[-1].port, opened[-1].username) == (
        "ssh", 3389, "ops"
    )

    # Notifications accept only safe connection metadata, never secrets.
    bus.publish(
        "session/connected",
        {
            "protocol": "ssh",
            "host": "linux.example",
            "username": "ops",
            "password": "never display this",
        },
    )
    qtapp.processEvents()
    assert win._notifications_list.count() == 1
    notification = win._notifications_list.item(0).text()
    assert "ops@linux.example" in notification
    assert "never display this" not in notification

    # Theme changes affect density and palette, not the three-column workspace.
    theme.apply_theme(qtapp, "studio_dark", animations=False)
    assert win.sidebar._classic_mode  # Studio Dark shares compact classic panes
    assert win._toolbar.property("classic") is True
    assert win._quick_wrap.property("classic") is True
    assert win._quick_protocol.isHidden() is False
    assert win.sidebar_splitter.count() == 1
    assert win.content_splitter.count() == 2
    assert win.content_splitter.widget(1) is win.config_panel
    assert win._empty.isHidden()  # classic chrome hides the empty dashboard
    assert win.notifications_dock.isHidden()
    assert not win.statusBar().isHidden()

    # Notifications are a real optional bottom dock and stay in sync with the
    # View action when switching palettes.
    win._act_notifications.setChecked(True)
    assert not win.notifications_dock.isHidden()
    theme.apply_theme(qtapp, "mremoteng", animations=False)
    assert win.sidebar._classic_mode
    assert win._toolbar.property("classic") is True
    assert win._quick_protocol.isHidden() is False
    assert win.sidebar_splitter.count() == 1
    assert win.content_splitter.count() == 2
    assert win.content_splitter.widget(1) is win.config_panel
    assert not win.notifications_dock.isHidden()

    # The dark mRemoteNG Compact option changes only palette and density; the
    # tree, workspace, inspector and bottom status remain in stable locations.
    theme.apply_theme(qtapp, "mremoteng_compact", animations=False)
    assert theme.current_theme() == "mremoteng_compact"
    assert theme.is_dark_theme()
    assert theme.is_classic_theme()
    assert theme.palette()["bg"] == "#191b1f"
    assert win.sidebar._classic_mode
    assert win.config_panel._classic_mode
    assert win.sidebar_splitter.count() == 1
    assert win.content_splitter.count() == 2
    assert win.content_splitter.widget(1) is win.config_panel
    assert win._toolbar.property("classic") is True
    assert not win.statusBar().isHidden()
    assert "mRemoteNG-inspired desktop chrome" in qtapp.styleSheet()

    win.close()
    qtapp.processEvents()


def test_favorites_filter_combines_with_search_and_has_a_recovery_state(home, qtapp) -> None:
    from rdpstudio.core.events import EventBus
    from rdpstudio.core.models import Session
    from rdpstudio.core.plugin import SessionContext
    from rdpstudio.core.settings import Settings
    from rdpstudio.core.store import SessionStore
    from rdpstudio.core.vault import CredentialVault
    from rdpstudio.ui import theme
    from rdpstudio.ui.main_window import MainWindow
    from rdpstudio.ui.prompter import HeadlessPromptProvider

    settings = Settings()
    settings.animations = False
    ctx = SessionContext(
        settings=settings,
        store=SessionStore(home / "sessions.json"),
        vault=CredentialVault(home / "vault.bin"),
        bus=EventBus(),
        prompter=HeadlessPromptProvider(),
    )
    favorite = Session(name="Ops jump", protocol="ssh", host="ops.example")
    favorite.favorite = True
    regular = Session(name="QA desktop", protocol="rdp", host="qa.example", port=3389)
    ctx.store.upsert(favorite)
    ctx.store.upsert(regular)
    theme.apply_theme(qtapp, settings.theme, animations=False)
    win = MainWindow(ctx)
    try:
        win.sidebar.favorite_filter.click()
        assert win.sidebar.favorite_filter.isChecked()
        assert set(win.sidebar._items_by_id) == {favorite.id}

        # Search intersects with favorites instead of silently disabling the
        # selected filter; its empty state explains that there are no matches.
        win.sidebar.search.setText("qa")
        win.sidebar._search_timer.stop()
        win.sidebar.reload()
        assert not win.sidebar._items_by_id
        assert not win.sidebar._no_match_state.isHidden()
        assert win.sidebar._no_favorites_state.isHidden()

        win.sidebar.search.clear()
        win.sidebar._search_timer.stop()
        win.sidebar.reload()
        ctx.store.update(favorite.id, lambda session: setattr(session, "favorite", False))
        win.sidebar.reload()
        assert not win.sidebar._no_favorites_state.isHidden()
        from PySide6.QtWidgets import QPushButton

        show_all_button = win.sidebar._no_favorites_state.findChild(QPushButton)
        assert show_all_button is not None
        assert show_all_button.text() == "Show all sessions"
        show_all_button.click()
        assert not win.sidebar.favorite_filter.isChecked()
        assert set(win.sidebar._items_by_id) == {favorite.id, regular.id}
    finally:
        win.close()
        qtapp.processEvents()


def test_connection_reachability_check_runs_off_the_ui_thread(home, qtapp, monkeypatch) -> None:
    import threading
    import time

    from rdpstudio.core.events import EventBus
    from rdpstudio.core.models import Session
    from rdpstudio.core.plugin import SessionContext
    from rdpstudio.core.settings import Settings
    from rdpstudio.core.store import SessionStore
    from rdpstudio.core.vault import CredentialVault
    from rdpstudio.ui import main_window as main_window_module
    from rdpstudio.ui import theme
    from rdpstudio.ui.main_window import MainWindow, SessionCheckResult
    from rdpstudio.ui.prompter import HeadlessPromptProvider

    settings = Settings()
    settings.animations = False
    ctx = SessionContext(
        settings=settings,
        store=SessionStore(home / "sessions.json"),
        vault=CredentialVault(home / "vault.bin"),
        bus=EventBus(),
        prompter=HeadlessPromptProvider(),
    )
    session = Session(
        name="Production SSH",
        protocol="ssh",
        host="prod.example",
        password="must-not-be-shown",
    )
    ctx.store.upsert(session)
    theme.apply_theme(qtapp, settings.theme, animations=False)
    win = MainWindow(ctx)
    invoked = threading.Event()
    worker_thread = []

    def fake_check(candidate, timeout):
        worker_thread.append(threading.current_thread())
        invoked.set()
        assert candidate.id == session.id
        assert timeout == 2.5
        return SessionCheckResult(True, "SSH server reachable — 17 ms", "Server banner: SSH-2.0-test")

    monkeypatch.setattr(main_window_module, "check_session_connectivity", fake_check)
    try:
        item = win.sidebar._items_by_id[session.id]
        win.sidebar.tree.setCurrentItem(item)
        assert win.config_panel._ping_button.isEnabled()
        assert win.config_panel._ping_chip.text() == "Not checked"

        win.config_panel._ping_button.click()
        assert win.config_panel._ping_chip.text() == "●  CHECKING…"
        assert not win.config_panel._ping_button.isEnabled()
        assert invoked.wait(1)
        assert worker_thread[0] is not threading.current_thread()

        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and win.config_panel._ping_chip.text() == "●  CHECKING…":
            qtapp.processEvents()
            time.sleep(0.005)
        assert win.config_panel._ping_chip.text() == "●  REACHABLE · 17 MS"
        assert win.config_panel._ping_chip.toolTip().startswith("SSH server reachable")
        assert win.config_panel._ping_button.isEnabled()
        assert "must-not-be-shown" not in win.config_panel._ping_chip.toolTip()
    finally:
        win.close()
        qtapp.processEvents()


def test_config_inspector_width_and_visibility_are_persisted(home, qtapp) -> None:
    from rdpstudio.core.events import EventBus
    from rdpstudio.core.plugin import SessionContext
    from rdpstudio.core.settings import Settings
    from rdpstudio.core.store import SessionStore
    from rdpstudio.core.vault import CredentialVault
    from rdpstudio.ui import theme
    from rdpstudio.ui.main_window import MainWindow
    from rdpstudio.ui.prompter import HeadlessPromptProvider

    settings = Settings()
    settings.animations = False
    ctx = SessionContext(
        settings=settings,
        store=SessionStore(home / "sessions.json"),
        vault=CredentialVault(home / "vault.bin"),
        bus=EventBus(),
        prompter=HeadlessPromptProvider(),
    )
    theme.apply_theme(qtapp, settings.theme, animations=False)
    win = MainWindow(ctx)
    win.resize(1280, 800)
    try:
        win.show()
        qtapp.processEvents()
        sizes = win.content_splitter.sizes()
        assert len(sizes) == 2
        win.content_splitter.setSizes([max(320, sum(sizes) - 320), 320])
        qtapp.processEvents()
        win._on_content_splitter_moved()
        assert win._config_panel_width == 320

        win._act_config_panel.setChecked(False)
        assert win.config_panel.isHidden()
        win._act_config_panel.setChecked(True)
        qtapp.processEvents()
        assert not win.config_panel.isHidden()
        assert win.content_splitter.sizes()[1] >= 220
        win._act_config_panel.setChecked(False)
    finally:
        win.close()
        qtapp.processEvents()
    assert settings.geometry["config_panel_width"] == 320
    assert settings.geometry["config_panel_visible"] is False


def test_config_panel_auto_hides_while_session_tab_open(home, qtapp) -> None:
    """Right config panel must not steal width from a running VM session."""
    from PySide6.QtWidgets import QWidget

    from rdpstudio.core.events import EventBus
    from rdpstudio.core.plugin import SessionContext
    from rdpstudio.core.settings import Settings
    from rdpstudio.core.store import SessionStore
    from rdpstudio.core.vault import CredentialVault
    from rdpstudio.ui import theme
    from rdpstudio.ui.main_window import MainWindow
    from rdpstudio.ui.prompter import HeadlessPromptProvider

    settings = Settings()
    settings.animations = False
    ctx = SessionContext(
        settings=settings,
        store=SessionStore(home / "sessions.json"),
        vault=CredentialVault(home / "vault.bin"),
        bus=EventBus(),
        prompter=HeadlessPromptProvider(),
    )
    theme.apply_theme(qtapp, "mremoteng_compact", animations=False)
    win = MainWindow(ctx)
    try:
        win.show()
        qtapp.processEvents()
        assert not win.config_panel.isHidden()  # preference: visible

        tab = QWidget()
        win.tabs.addTab(tab, "VM")
        win._update_empty_state()
        qtapp.processEvents()
        assert win.config_panel.isHidden()  # auto-hidden: VM gets full width
        assert win.content_splitter.sizes()[0] > 0
        assert win.content_splitter.widget(0).width() >= win.content_splitter.widget(1).width()

        # Explicit View toggle during the session brings it back.
        win._act_config_panel.setChecked(True)
        qtapp.processEvents()
        assert not win.config_panel.isHidden()

        win.tabs.removeTab(win.tabs.indexOf(tab))
        tab.deleteLater()
        win._update_empty_state()
        qtapp.processEvents()
        assert not win.config_panel.isHidden()  # manual choice preserved
    finally:
        win.close()
        qtapp.processEvents()
