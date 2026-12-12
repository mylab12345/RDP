"""Regression coverage for the dark mRemoteNG-style connection manager."""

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
    ctx = SessionContext(
        settings=settings,
        store=SessionStore(home / "sessions.json"),
        vault=CredentialVault(home / "vault.bin"),
        bus=EventBus(),
        prompter=HeadlessPromptProvider(),
    )
    theme.apply_theme(qtapp, settings.theme, animations=False)
    win = MainWindow(ctx)
    opened = []
    win.open_session = opened.append

    assert settings.theme == "mremoteng"
    assert theme.is_dark_theme(settings.theme)
    assert win.sidebar._classic_mode
    assert win.sidebar._side_title.text() == "Connections"
    assert win.main_splitter.count() == 2
    assert win.content_splitter.count() == 2
    assert win.content_splitter.widget(1) is win.config_panel

    win.quick.setText("ops@linux.example")
    win.quick_connect()
    win.quick.setText("admin@windows.example:3389")
    win.quick_connect()

    assert [(session.protocol, session.port, session.username) for session in opened] == [
        ("ssh", 22, "ops"),
        ("rdp", 3389, "admin"),
    ]
    assert len(ctx.store.sessions()) == 2

    first = ctx.store.sessions()[0]
    item = win.sidebar._items_by_id[first.id]
    win.sidebar.tree.setCurrentItem(item)
    assert win.config_panel._session_id == first.id
    assert win.config_panel._fields["protocol"].text() == first.protocol.upper()
    assert win.config_panel._fields["host"].text() == first.host
    assert win.config_panel._fields["port"].text() == str(first.port)

    # The tree double-click path reaches open_session (which creates a fresh
    # tab); stubbing it keeps the regression independent of live transports.
    win.sidebar._double_clicked(item, 0)
    assert opened[-1].id == first.id
    win.config_panel._connect_button.click()
    assert opened[-1].id == first.id

    win.close()
    qtapp.processEvents()
