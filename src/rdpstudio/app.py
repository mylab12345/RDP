"""Application entry point.

Run with ``kb-remote`` (installed console script) or ``python -m rdpstudio``.

Usage:
    kb-remote                     # open the GUI
    kb-remote <session-id>        # open + connect a saved session
    kb-remote user@host[:port]    # quick connect (3389 ⇒ RDP)
    kb-remote --version
    kb-remote -v / --verbose      # verbose logging (repeatable)
    kb-remote -q                  # quiet logging
"""

from __future__ import annotations

import os
import sys


def build_context(
    home_override: str | None = None, verbose: bool = False, quiet: bool = False
):
    """Assemble settings, store, vault, bus and the session context."""
    if home_override:
        os.environ["KB_REMOTE_HOME"] = home_override
    from . import APP_NAME
    from .core import paths
    from .core.events import EventBus
    from .core.log import get_logger, setup_logging
    from .core.plugin import SessionContext
    from .core.settings import Settings
    from .core.store import SessionStore
    from .core.vault import CredentialVault

    setup_logging(paths.logs_dir(), verbose=verbose, quiet=quiet)
    log = get_logger("app")
    settings = Settings.load(paths.settings_file())
    store = SessionStore(paths.sessions_file())
    vault = CredentialVault(paths.vault_file(), settings.kdf_iterations)
    bus = EventBus()

    from .tools.share_server import ShareService
    from .ui.prompter import GuiPromptProvider

    # The share server is created but never started here: binding a socket is
    # an explicit user action (or opt-in autostart), done from the GUI.
    share_service = ShareService(settings)

    ctx = SessionContext(
        settings=settings,
        store=store,
        vault=vault,
        bus=bus,
        prompter=GuiPromptProvider(None),
        parent_widget=None,
        share_service=share_service,
    )
    log.info("%s starting (config dir: %s)", APP_NAME, paths.app_dir())
    return ctx


def parse_cli(argv: list[str]) -> tuple[int, list[str]]:
    """Split ``argv`` into ``(verbosity, positional targets)``.

    Each ``-v``/``--verbose`` raises verbosity by one, each ``-q`` lowers it
    by one (quiet wins when mixed). Flags may appear in any position — Qt
    itself accepts them anywhere and wrappers routinely append them after the
    startup target — so the first remaining positional is the target.
    Pure and side-effect free so the CLI contract is directly unit-testable.
    """
    verbose = 0
    targets: list[str] = []
    for arg in argv:
        if arg in ("-v", "--verbose"):
            verbose += 1
        elif arg == "-q":
            verbose -= 1
        else:
            targets.append(arg)
    return verbose, targets


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    verbose, argv = parse_cli(argv)
    if "--version" in argv:
        from . import __version__

        print(f"kb-remote {__version__}")
        return 0
    if "--help" in argv or "-h" in argv:
        print(__doc__)
        return 0

    from PySide6.QtWidgets import QApplication

    from . import APP_NAME, ORG_NAME, __version__
    from .protocols.rdp.embed import maybe_relaunch_for_embedded, xcb_relaunch_self_check
    from .ui import theme

    # On Wayland desktops, restart via XWayland *before* the QApplication
    # exists so the built-in RDP display (X11 window embedding) can work —
    # no-op unless the session is Wayland, XWayland + an X11 FreeRDP client
    # are available and RDP is actually in play.
    maybe_relaunch_for_embedded(argv)
    # In the restarted process: if xcb cannot load, fall back gracefully.
    xcb_relaunch_self_check()

    # AA_UseHighDpiPixmaps is deprecated and always-on in Qt 6; setting it
    # only emits a warning.
    app = QApplication(argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(ORG_NAME)
    app.setApplicationVersion(__version__)
    # The app must stay alive — idle and ready for new connections — while
    # remote sessions come and go: closing the last session tab must never
    # exit KB-Remote. Qt's default heuristic (quit once the last *primary*
    # top-level window closes) is disabled so the only way to quit is the
    # explicit ones MainWindow implements: the window's own close button
    # (or its Exit / tray Quit actions, which both route through it).
    app.setQuitOnLastWindowClosed(False)
    # A quit that some teardown wedges open must never leave a windowless
    # instance (with its tray icon) behind: force the process down if the
    # event loop has not returned within a short grace period.
    from PySide6.QtCore import QTimer

    app.aboutToQuit.connect(lambda: QTimer.singleShot(3000, lambda: os._exit(0)))
    ctx = build_context(verbose=verbose > 0, quiet=verbose < 0)
    theme.apply_theme(
        app,
        ctx.settings.theme,
        density=ctx.settings.density,
        animations=ctx.settings.animations,
        accent_color=getattr(ctx.settings, "accent_color", ""),
    )
    app.setWindowIcon(theme.icon("logo"))

    from .ui.main_window import MainWindow

    win = MainWindow(ctx)
    ctx.prompter._parent = win  # prompts parent to the main window
    win.show()

    # optional startup target (session id or user@host). A malformed target
    # must degrade to a plain launch, never abort startup or kill the app.
    if argv:
        target = argv[0]
        defn = ctx.store.get(target)
        if defn is not None:
            win.open_session(defn)
        else:
            from .core.plugin import registry

            try:
                for plugin in registry().editable():
                    parsed = plugin.quick_connect_target(target)
                    if parsed is not None:
                        ctx.store.upsert(parsed)
                        win.sidebar.reload()
                        win.open_session(parsed)
                        break
            except Exception:  # noqa: BLE001 — startup must survive a bad target
                from .core.log import get_logger

                get_logger("app").exception("invalid startup target %r", target)

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
