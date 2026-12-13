# KB-Remote (RDP Studio)

**Cross-platform remote-access workbench** for SSH, SFTP, RDP, and local terminals — built with Python ≥ 3.10 and Qt 6 (PySide6).

![Main window](docs/screenshots/main-window.png)

## Key Features

- **SSH & Local Terminal:** Tabbed shells with native QTermWidget (Linux) or `pyte` fallback, ProxyJump, X11 forwarding, MultiExec broadcast (`Ctrl+Alt+B`), and live remote monitoring (`Ctrl+Shift+M`).
- **Embedded RDP:** Built-in FreeRDP display on Linux (including XWayland auto-relaunch) and mstsc/FreeRDP on Windows, with smart sizing, clipboard/drive redirection, and X.224 server probes.
- **SFTP & Share Server:** Dual-pane SFTP browser with in-app file editor (`Ctrl+S`), plus a built-in SFTP share server (`Ctrl+Shift+S`) for Windows/RDP hosts.
- **Productivity & Security:** Command palette (`Ctrl+K` / `Ctrl+P`), snippet library, network diagnostics (`Ctrl+Shift+N`), SSH key utility (`Ctrl+Shift+U`), encrypted credential vault, and TOFU host-key verification.
- **Workbench:** Keep a searchable, favorites-aware session tree on the left, tabbed sessions in the center, and a resizable connection inspector on the right; Quick Connect and the always-visible status bar stay in consistent positions across themes. Check saved SSH/RDP endpoints without sending credentials, and toggle the favorites filter with `Ctrl+Alt+F`.
- **Themes:** Choose Classic (light mRemoteNG-style chrome), mRemoteNG Compact (dark charcoal with dense controls), or Modern (Studio Dark with the Sessions/Tools rail and welcome dashboard). Themes change palette and density without moving core workspace panels. Older palette IDs remain supported for existing settings.

## Quick Install & Update

### Linux / macOS
```bash
git clone https://github.com/mylab12345/RDP.git
cd RDP
./install.sh
kb-remote
```

To pull the latest changes and refresh your local install:
```bash
./update.sh
```

### Windows (PowerShell)
```powershell
git clone https://github.com/mylab12345/RDP.git
cd RDP
.\install.ps1
```

## Development

```bash
make dev     # create .venv and install dev dependencies
make test    # run pytest (QT_QPA_PLATFORM=offscreen)
make lint    # run ruff check src tests scripts
```

## Documentation

- [Installation Guide](docs/INSTALL.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Protocols & Plugins](docs/PROTOCOLS.md)
- [Security](docs/SECURITY.md)
- [Testing](docs/TESTING.md)

## License

MIT — see [LICENSE](LICENSE).
