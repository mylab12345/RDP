# Changelog

## Unreleased

### Security — hardening pass (2026-12-27)
- **Session imports sanitised**: files imported via Import JSON (or
  `~/.ssh/config`) can no longer plant a plain password, a vault
  `credential_id`, a `startup_command`, a local-shell `command`, jump
  chains, auto-starting forwards/shares, or weakened toggles
  (certificate-ignore, password-on-command-line, gateway redirection,
  agent/X11 forwarding, drive/printer sharing). Such fields are stripped
  at import; re-enter them deliberately in the editor.
- **OSC-52 clipboard writes are opt-in** (Settings → Copy & Paste, off by
  default) so a hostile server cannot plant a command in the clipboard.
- **SFTP tree walks use `lstat`**: symlinks are never followed during
  download, upload, size totals, or recursive remove — removing a
  symlinked directory previously deleted the *target's* contents.
- **known_hosts robustness**: marker lines (`@revoked`,
  `@cert-authority`) and other unparseable lines no longer break every
  SSH connection; accepting a changed key replaces all pins for the host
  (any key type); saving preserves unrelated lines verbatim.
- **AI assistant**: cleartext `http://` endpoints are refused (loopback
  local models exempt) so API keys and terminal context never travel
  unencrypted; HTTP error bodies are read with a hard cap.
- **Cluster runner** no longer defaults a missing username to `root`;
  its and the SSH worker's known-hosts cache preload failures can no
  longer fail a connection.
- **Settings** numeric fields gained upper bounds; snippet imports are
  size-capped like session imports; generated/imported key names cannot
  traverse out of the keys directory and are never written through a
  planted symlink; rich-text prompts escape host/session/file names;
  SSH/RDP/cluster passwords are registered with the log redactor.
  Regression suite: `tests/test_security_regressions_2026_12.py`.

### Added — mRemoteNG Compact theme (2026-12)
- Added a dark charcoal palette with the compact mRemoteNG Connections/Config
  workspace, alongside the existing light Classic and Modern (Studio Dark)
  themes. The Settings selector remains a single compact row.

### Security — hardening pass (2026-10-24)
- **Dependency floors raised** to exclude every advisory known at this date:
  `paramiko>=5.0.0` (CVE-2026-44405 / GHSA-r374-rxx8-8654 SHA-1 RSA
  signatures, plus CVE-2023-48795 "Terrapin") and `cryptography>=50.0.0`
  (GHSA-g6cj-pr64-35w5 PKCS#7 Bleichenbacher, GHSA-jwv3-5hgf-82ww,
  GHSA-m2h6-j472-rp4c, GHSA-537c-gmf6-5ccf bundled OpenSSL,
  GHSA-r6ph-v2qm-q3c2). `PySide6-Essentials` and `pyte` carry no open
  pip advisories. The suite runs green on those versions.
- **`.rdp` staging files** are created `0600` with `O_EXCL|O_NOFOLLOW` in a
  per-user directory that is verified to be a real directory owned by the
  current user, closing a predictable-temp-file/symlink clobber on shared
  `/tmp` systems (CWE-377/CWE-59).
- **Remote-supplied permission bits** are masked to `0o777` on SCP downloads
  and on SFTP share `OPEN`/`MKDIR`/`FSETSTAT`, so setuid/setgid/sticky bits
  never survive a transfer (CWE-732).
- **Share server**: a write handle opened before a share becomes read-only now
  stops writing; the pre-auth banner no longer enumerates share names; and
  repeated failed passwords from one peer are delayed with a bounded,
  capped backoff (SR-01, SR-13).
- **PPK export** now emits the real PPK v2 `HMAC-SHA1` MAC keyed with
  `SHA1(comment)` (the previous plain SHA-1 digest was not a valid PPK MAC),
  writes the file `0600` atomically, rejects comments containing control
  characters, rejects a requested passphrase instead of silently emitting an
  unencrypted key, and stores the Ed25519 private scalar in the PPK layout
  (SR-03).
- **Vault**: reads return detached copies so an editor cannot bypass the
  rollback of a failed save, and locking the vault now clears the credential
  dialog's list, editor fields and reveal state instead of leaving them
  readable (SR-04, SR-15).
- **Paste guard**: control bytes and escape sequences now trigger the
  confirmation prompt, and bracketed-paste markers inside a payload are
  stripped so a crafted paste cannot terminate paste mode and inject
  keystrokes (SR-06).
- **known_hosts**: accepting a changed host key now *replaces* the previous
  entry instead of leaving the old key trusted (SR-09).
- **Cluster export**: CSV/Markdown cells are neutralised against spreadsheet
  formula injection from remote output (CWE-1236).
- **Session transcripts** are created `0600` and never follow a pre-existing
  symlink (SR-05).

### Added — MobaXterm parity features (2026-10)
- **MultiExec broadcast input** (`Ctrl+Alt+B`): keystrokes from any shell tab
  are mirrored to every other connected shell tab. Each participating tab
  shows a `BROADCAST` badge.
- **SSH X11 forwarding** (`ssh -X`) as a per-session advanced option. A
  paramiko X11 handler bridges each remote client to the local display and
  replaces the fake cookie with the real `MIT-MAGIC-COOKIE-1`.
- **Remote monitoring** now runs as an always-visible strip under the
  workspace (MobaXterm-style) and follows the active SSH tab: CPU, memory,
  disk, network, load and uptime refresh every 2 s over a separate channel.
  SSH sessions only — RDP carries no system counters and is not monitored.
  The full window remains at `Session → Remote monitoring…` (`Ctrl+Shift+M`).
- **Removed** the per-tab command line at the bottom of every terminal tab;
  typing goes directly into the terminal. Broadcast/MultiExec is unaffected.

### Added — UI refresh: navigation, feedback, accessibility & a customizable dashboard (2026-10)
- **Simplified navigation** — every menu action now carries an icon, a clear
  label and a status-bar hint; related features stay grouped under
  File / View / Tools / Tabs / Session / Help.
- **User feedback** — tab tooltips show the full session identity
  (protocol · target), and toast notifications confirm theme switches,
  tab-strip docking moves and dashboard updates.
- **Visual hierarchy & typography** — section captions on every dashboard
  section, display-font headings and consistent per-section sizing, so
  primary actions stand out.
- **Responsive design** — dashboard tiles and shortcut chips wrap in a flow
  layout, the quick-connect input flexes with the window, and the window
  shrinks to 880×540 without clipping.
- **Interactive elements** — hover-lift shadows on dashboard tiles, pressed
  states on buttons and tab close buttons; all motion honours the
  reduced-motion setting.
- **Customizable dashboards** — the empty-workbench dashboard is now
  personalisable: show or hide its four sections, choose and reorder the
  launcher tiles (Settings → General → **Customize…**, or the dashboard's
  own button). The layout is stored in `settings.json`
  (`dashboard_layout`) and applied instantly.
- **Accessibility** — keyboard-activatable dashboard tiles (Enter/Space),
  focus rings on the menu bar, checkboxes, radio buttons, sliders and
  lists, accessible names on key widgets, and a minimum window size that
  keeps everything reachable on small screens.

### Added — portable command-snippet libraries
- **Command Snippets can now be imported and exported as JSON libraries.**
  Import merges safely: existing snippets are never overwritten, conflicting
  names receive an ``(imported)`` suffix, and invalid entries are ignored.
  This makes it easy to share operational runbooks between KB-Remote installs.
- **Duplicate Snippet** creates an independent, safely named copy directly
  from a snippet's context menu, making it quick to tailor a shared command.

### Fixed — app no longer exits when the last session closes (2026-09)
- **KB-Remote now stays running (idle, dashboard shown) after every session
  tab is closed**, instead of quitting automatically. Qt's implicit
  "quit when the last window closes" heuristic is disabled
  (`app.setQuitOnLastWindowClosed(False)`); the only paths that end the
  process are the window's own close button and the Exit / tray Quit
  actions, which both route through `MainWindow.closeEvent()` — it now
  calls `QApplication.quit()` explicitly once the window itself is really
  closing. The app remains idle and ready to accept new connections in the
  meantime. Regression-tested (`test_closing_last_session_tab_keeps_app_running`,
  `test_closing_all_tabs_via_close_all_keeps_app_running`,
  `test_closing_the_window_quits_the_app`,
  `test_app_disables_quit_on_last_window_closed`).

### Added — MobaXterm left-sidebar parity (2026-09)
- **The Sessions panel now mirrors MobaXterm's left sidebar**, presentation
  layer only — no session/protocol/store changes. The vertical rail gained
  MobaXterm's **collapse chevron** on top (`«`/`»`, pointing at the dock
  edge; wired to the same path as Ctrl+B) and **coloured glyphs** on the
  *Sessions* / *Tools* tabs (re-tinted on live theme switches).
- **Quick connect at the head of the panel** — MobaXterm's signature
  top-of-panel `user@host[:port]` box; Enter feeds the exact same
  parse/upsert/open path as the toolbar and dashboard inputs (port 3389 ⇒
  RDP), and success clears only the sidebar box.
- **Tools tab mirrors the Tools menu**: Local terminal, New session/folder,
  Network tools, SSH key utility, File sharing, RDP servers, Command palette
  and Settings — one click from the rail.
- Docking preserved: the chevron/rail column follows the panel when it is
  dragged or flipped to the right edge (the chevron mirrors to `»`), the ⠿
  grip, count badge, search, empty states and tree behaviour are untouched.
- Regression tests: `test_sidebar_moba_rail_chrome` (icons, chevron emit +
  side flip, quick-connect emit, Tools pane contents) and
  `test_sidebar_chrome_wired_into_main_window` (collapse passes explicit
  `False`; quick-connect shares `_quick_connect_from`).

### Fixed — dead features and store consistency (production-readiness pass, round 2)
- **Sidebar “Connect & SFTP” works again.** `MainWindow.connect_session()` now
  returns the opened tab; `_connect_and_sftp()` chained off that return value,
  which was always `None`, so the browser never opened (regression-tested).
- **Vault auto-lock is wired up.** The Settings dialog's *Lock after inactivity*
  value was saved but `MainWindow._autolock()` was a deliberate no-op — the
  vault never locked. The 30 s timer now honours `vault_autolock_minutes` and
  shows a toast when the vault locks (0 disables; regression-tested).
- **`SessionStore.upsert()` is transactional.** A failed save during insert
  rolled back neither the new session nor a mutated one, leaving memory ahead
  of disk (REL-04). It now follows the same snapshot → save → rollback
  contract as `update()`/`delete()`, for both inserts and edits.
- **Suite hang on teardown noted** (reliability): the offscreen test run
  completes its results but pytest can hang in Qt/worker teardown afterwards
  for tens of minutes; the integration tests remain the last, slowest slice.

### Hardened — production-readiness pass (CLI, logging, status surface, test gates)
- **CLI contract is now pure and fully flagged.** `-v`/`--verbose` (repeatable)
  and `-q` are accepted in any position — before or after the startup target —
  and are unit-tested via the new `app.parse_cli` helper. `-q` silences the
  console handler (WARNING and up) while the rotating file log keeps full
  detail for support diagnostics.
- **Startup is resilient to bad targets.** A malformed `kb-remote <target>`
  argument (or a failing quick-connect parser) now logs and degrades to a plain
  launch instead of aborting startup.
- **Live session state at a glance.** The status bar gained a colored state
  chip mirroring the *current* tab's session state (CONNECTING / CONNECTED /
  RECONNECTING / CLOSED / FAILED — same palette as the per-tab chips), the
  window title reflects the active session's state, and tab switches re-sync
  both. STANDBY returns when the last tab closes.
- **FreeRDP capability detection hardened.** `--version` banner scanning now
  checks every line (distro-patched banners split version/build across lines,
  which previously could misdetect FreeRDP 2 as 3 and route passwords into
  argv), and the cache is resettable for tests and client upgrades.
- **`SessionStore.delete()` is transactional.** A failed save during delete
  restores the in-memory session instead of letting memory run ahead of disk
  (matching `update()`'s rollback semantics); regression-tested.
- **Test suite runs green without root.** The sshd-backed integration fixture
  now *skips* cleanly when the privilege-separation directory (`/run/sshd`)
  cannot be prepared, instead of raising 7 collection errors.
- **Windows CI gate added** (TEST-01, first pass): import/CLI smoke plus the
  platform-independent core suite on `windows-latest`.
- **Multi-host `Host a b` ssh-config stanzas** apply per-host options to every
  host in the stanza, and a failed RDP protocol probe no longer reports the
  session check as reachable (both landed with focused regression tests).

### Added — SCP transfers, browser drag-and-drop, retryable engine, terminal schemes
- **Classic SCP transfers** alongside SFTP. New `protocols/ssh/scp.py` speaks
  the `scp -f`/`-t` wire protocol over the existing SSH transport (no extra
  connection): recursive trees, preserved times/modes, atomic receive,
  traversal-safe wire names, and the remote's stderr folded into errors. The
  SFTP browser's Transfer combo switches engines per window and persists to
  Settings; when the SFTP subsystem is missing, totals/classification fall
  back to blind SCP (file first, then directory). Behaviour is pinned against
  a real `sshd` + system `scp`, including the sink's cp-like no-`-d`
  semantics (missing target becomes the dir, existing dir nests).
- **Drag-and-drop in the file browser.** Files drag between the remote/local
  panes (in-app MIME) and out to / in from the OS file manager
  (`text/uri-list`): OS drops onto the remote pane upload grouped by parent,
  a single dropped folder navigates the local pane, same-folder drops are
  no-ops, and indeterminate SCP totals render bytes/rate without a false
  percent.
- **Resilient transfer engine.** Downloads stay atomic (`.part` + resume) and
  transient transport failures retry with capped exponential backoff + jitter
  (`core/retry.py`; auth/permission/not-found errors never retry); every
  finished transfer appends a record to `logs/transfers.jsonl`
  (`core/transfers.py`, bounded at 500, no secrets). Empty selections finish
  immediately without polluting history.
- **Terminal color schemes.** Seven curated schemes (MobaXterm default,
  Dracula, Monokai, Nord, Solarized dark/light, light) in
  `ui/terminal_schemes.py`, all clearing 4:1 text contrast; local tabs always
  render in the scheme while SSH tabs keep native colors unless overridden.
  Settings adds scheme preview, blink/line-spacing controls, and per-tab
  Ctrl+Plus/Minus/0 zoom.
- **Enabled port forwards now autostart** with the session and the tunnels
  dialog reflects live bound ports (event-driven refresh); recent sessions
  are newest-first (cap 10, local shells excluded) with a clear menu.

### Added — MobaXterm Dark theme (new default) + mouse-driven docking
- **MobaXterm Dark** palette (charcoal chrome `#1c1c1f`, Windows-blue accent
  `#1670c6`, white-on-accent 5.0:1, muted text 6.1:1) joins the registry and
  becomes the shipped default; the classic light MobaXterm chrome stays
  selectable, so existing installs keep whatever they saved. Dark-classified
  for terminal colouring and the icon-lift path, whose glyphs are now clamped
  (peak channel 205) instead of scaled ×1.9 — the session green no longer
  reads neon on neutral charcoal.
- **Dock anything with the mouse.** The Sessions panel drags to either side
  edge by its ⠿ grip (or double-click the grip / splitter divider; Ctrl+Shift+B
  flips it), and the session tab strip drags to the top, left or right edge
  from its grip or the empty stretch of the strip. A translucent drop
  indicator highlights the candidate edge, Escape cancels, a press that never
  moves stays a click, and the chosen layout (side, width, strip edge) is
  restored on the next run. New `View → Session Tabs Position` submenu
  (top/left/right, Ctrl+Shift+J to cycle) and a state-aware *Move Sessions
  Panel to the Left/Right* entry.
- Session tabs are now content-sized (MobaXterm) rather than stretched, the
  tab strip keeps its session counter and quick buttons when docked vertically
  (the corner widget moves onto its own strip row), and the Sessions panel's
  minimum width drops 391 px → 189 px so the splitter can actually be dragged
  narrow — square icon buttons (`#ghost[iconOnly="true"]`) no longer inherit
  the labelled ghost button's 60 px `min-width`.

### Fixed — UI: 8-digit hex colour bug, dark-theme glyph contrast, clipped controls
- **Translucent colours in stylesheets were mangled** (Qt reads `#RRGGBBAA`
  as `#AARRGGBB`): checked toolbar buttons showed a wrong solid green on dark
  themes, status chips / pill badges / toast tiles were brownish instead of
  their semantic colour, and floating drop shadows were fully transparent.
  New `theme.palette_color()` / `theme.solid_on()` / `theme.tint()` helpers
  pre-blend every alpha colour into a solid `#rrggbb` before it reaches QSS
  or `QColor`; all 40+ usage sites converted.
- **Dark-theme toolbar glyphs** are lifted ×1.9 (charcoal → theme `fg`) so
  every icon keeps its hue and legibility in Midnight, Dracula, Ocean and
  Contrast themes.
- **SFTP rows** use theme SVG folder/file icons instead of emoji (tofu without
  a colour-emoji font); SFTP Download/Upload buttons carry the transfer glyph.
- **Network tools** controls row fits the 700 px minimum dialog width; *Start
  Scan* no longer truncates. Tab labels with a bare `&` (QTabBar mnemonic)
  escaped — *Ping & Latency*, *DNS & IP Lookup*, *Key Inspector & Randomart*
  now render the ampersand.
- **Cluster dialog** All/None ghost buttons no longer collapse to zero width
  (`#ghost` min-width 60 px).
- **Credential dialog** inputs adopt the shared 6 px radius / border / hover /
  focus treatment.
- **Motion helpers** (`animate_in`, `pulse`) no longer `deleteLater()` their
  animation: an orphaned widget's GC could free the animation's C++ parent
  before the deferred deletion ran (use-after-free, seen as a bus error in
  tests). Animations are now children of the widget and released with it.
- Sessions sidebar gains proper empty states (*No saved sessions* with a
  **New session** action; separate *No matches* state for dead filters), and
  the dashboard gets a hero **Quick connect** field sharing the toolbar's code
  path, tinted protocol badges and kbd-chip shortcuts footer.
- Test suite: obsolete flat-geometry QSS test replaced by a design-scale
  contract test; added contract tests for focus rings, pill chips/badges,
  the dashboard hero quick-connect, sidebar empty-state toggling and tinted
  protocol badges. All five palettes re-audited for WCAG AA — 0 failures.

### Changed — SSH throughput + middle-click paste on the whole terminal screen
- **SSH performance (no behavior change):** every authenticated transport —
  including each ProxyJump hop — is tuned to OpenSSH-sized flow control
  (2 MiB window, 32 KiB max packets) before any channel opens on it, so the
  shell, SFTP, tunnels and jump forwards all inherit it. On paramiko 3.x/4.x
  (4 KiB packet default) this cuts per-packet framing/crypto/Python overhead
  ~8× on bulk output and downloads; paramiko ≥ 5 already ships these values,
  and mocked/exotic transports without the attributes are skipped.
- **Output pump:** readable bursts are drained in one pass (bounded by the
  64 KiB coalescing cap) instead of paying a `select()` round trip per recv,
  and the coalescing buffer is a `bytearray`, so bulk streams no longer
  re-copy the pending output on every append. Emission cadence, ordering,
  EOF handling and the ≤8 ms small-chunk latency are unchanged.
- **Native terminal (QTermWidget):** plain-text bulk output (no ESC byte and
  nothing pending) skips the escape-sequence shim entirely — fewer regex
  passes per chunk on `cat bigfile`-style streams.
- **Middle-click paste everywhere:** middle-click now pastes on every pixel
  of a terminal tab — the pyte viewport *and* its scrollbar strip (which
  used to swallow the button), the native QTermWidget display, its internal
  scrollbar, the container margins, and any lazily created internals
  (`ChildAdded` rescans keep the surface complete). The gesture follows the
  X11 convention: PRIMARY selection first, clipboard fallback (identical to
  before on Windows/macOS). Interactive widgets (native search field,
  buttons) keep their own middle-click behavior, and the
  `paste_on_middle_click` setting still gates everything.
- **Copy-on-select round-trip (native tabs):** the selection is now also
  mirrored into the PRIMARY clipboard (where one exists), so
  select-here → middle-click-here behaves like the pyte tabs always did.

### Changed — theme overhaul: 5 curated themes, AA contrast, focus + table polish
- Five themes, one per nature: MobaXterm (default), Midnight (navy night),
  Dracula (violet night), Ocean (deep teal), Contrast (accessibility).
  Removed ids fall back to MobaXterm on load; theme toggle flips MobaXterm ↔
  Midnight.
- All palettes meet WCAG AA (muted text ≥ 4.5, accent buttons ≥ 4.5).
- Keyboard focus rings for tab bar and tree/list/table views; sidebar
  selection gains an accent bar; data tables use alternating rows with calm
  gridlines; splitter shows pressed feedback.

### Added — wired settings, safer teardown logs, bounded scanner
- **SSH agent forwarding (opt-in):** `Session.agent_forwarding` is now honored
  end to end — session editor checkbox with a trust warning, best-effort
  `AgentRequestHandler` after the shell opens, never fatal to the connection.
  Off by default.
- **SFTP download folder:** new *Settings → Connections → Downloads* field;
  the download dialog now prefers the local pane, then this folder, then home.
- **Scanner result cap + streaming export:** `PortScanner.scan()` accepts
  `max_results` (stops early, flags `truncated`) and `export_path` (JSON-lines
  streamed per probe); the Network Tools dialog exposes both.
- **Rate-limited debug logging:** `core.log.debug_ratelimited` replaces silent
  teardown catches in the SSH worker/session and session dialog.

### Changed — simpler layout and look, UI refactors with no behavior change
- Repo root: `flatpak/` consolidated into `packaging/flatpak/` (CI/docs refs
  updated; `snap/` stays at root as required by snapcore/action-build).
- `ui/theme.py` → palettes in `ui/theme_palettes.py`, stylesheets in
  `ui/theme_qss.py`; `main_window.py` → `ui/command_bar.py`,
  `ui/main_actions.py`, `ui/dashboard.py` (mixins, compat re-exports kept).
- Dashboard: removed the duplicated quick-connect card (toolbar strip kept).
- All 13 palettes now meet WCAG AA (muted text ≥ 4.5, accent buttons ≥ 4.5);
  keyboard focus rings for the tab bar and tree/list/table views.
- `SessionStore.update()` / `get_copy()`: transactional single-session edits
  with save-failure rollback; sidebar move/pin migrated to it.

### Added — file sharing for Windows / RDP machines (built-in SFTP share server)

Windows boxes reached over RDP have no SSH daemon, so there was no way to hand
them files except RDP drive redirection. KB-Remote now serves the files
instead: pick the local folders to share, start the built-in SFTP share
server, and the remote machine connects back with its own client
(`sftp.exe` on Windows 10 1809+, WinSCP, FileZilla) — nothing to install on it.

- **`tools/share_server.py`** — a threaded SFTP listener on paramiko:
  password auth only (PBKDF2-HMAC-SHA256, constant-time compare), no
  shell/exec/pty/port-forwarding, `sftp` as the only subsystem, a generated
  RSA-3072 host key written `0600`, and a per-connection activity log.
- **`core/shares.py`** — named shares (global defaults + per-session extras)
  presented as one virtual root, so a share is `/Tools/` to the client. Every
  path is jailed to the share's real path, so `..` and symlink escapes resolve
  to nothing (CWE-22, CWE-59). Shares are read live, so they can be added or
  removed while a client is connected.
- **Share manager** (*Tools → File sharing server*, `Ctrl+Shift+S`, toolbar
  “Sharing”, or the **Share** button on an RDP tab): start/stop the listener,
  edit shared folders, set the password, copy the exact `sftp -P … user@host`
  command and `sftp://` URL for the remote machine, and watch transfers.
- **Per-machine shares**: each RDP session gets its own *Shared folders* card;
  those folders are published while its tab is open and withdrawn on close.
- **Settings → Connections → File sharing**: port, username, bind address,
  write permission, autostart, and the global folder list shared with every
  machine. The share password is stored only as a hash.
- Off by default: the socket is bound only by explicit user action or opt-in
  autostart, and a listener that cannot bind never blocks an RDP session.

### Engineering stability and modularity

- Extracted FreeRDP discovery and command policy from the Qt session
  controller into the pure `protocols.rdp.client` module; historical helper
  imports remain compatible. Protocol package imports are now side-effect
  free, and the plugin registry explicitly loads built-ins.
- Added shared defensive scalar coercion and durable private persistence
  primitives. Settings, sessions, snippets, the vault, and `known_hosts` now
  write through flushed `0600` temporary files and atomic replacement.
- The network scanner lazily schedules at most twice its worker count instead
  of allocating the complete host×port future set, and cancellation returns
  without waiting for unscheduled targets. Observer callback failures no
  longer duplicate/abort scan results.
- Session imports no longer mutate or retain caller-owned objects; repeated
  name conflicts receive deterministic unique suffixes and duplicate groups
  are repaired on load.
- Added a documented engineering review/refactoring roadmap, architectural
  decision records, testing guide, registered pytest layers, and focused unit,
  integration, regression, fault-injection, and import-boundary coverage.

### Security

- Fixed the RDP certificate option: FreeRDP now uses `/cert:tofu` by default
  and mstsc keeps certificate warnings enabled; certificate verification is
  disabled only by the existing explicit “Accept any certificate” opt-in.
- Private FreeRDP argument files reject newline/NUL option injection and are
  cleaned up on every failed write.
- Vault parsing rejects wrong JSON shapes and bounds PBKDF2 iterations before
  key derivation. Failed vault mutations roll back their in-memory collection,
  and an explicit successful save updates the key used by later auto-saves.
- Corrupt/non-object/invalid-UTF-8 settings and textual booleans are repaired
  predictably (`"false"` is no longer interpreted as true).

### Changed — MobaXterm-style UI (presentation layer only)
- **New default look: `mobaxterm`.** Light gray Windows chrome (`#f0f0f0`),
  white work surfaces, 1 px `#adadad` borders, 2–3 px radii, Windows-blue
  selection/hover (`#0078d7` / `#cce8ff` / `#e5f3ff`), Segoe UI / Tahoma
  typography with Consolas for code. `dark` is now the MobaXterm dark
  variant (charcoal chrome, same blue). All other palettes remain available
  and share the new flat geometry.
- **Toolbar.** MobaXterm's large text-under-icon buttons (24 px coloured
  glyphs: Session green, Sessions panel orange, Keys gold, Tunneling purple,
  Close all red…) grouped by separators, an inline *Quick connect* strip and a
  right-aligned Settings · Help · Close all cluster.
- **Sessions side panel.** A vertical tab rail (*Sessions* / *Tools*) on the
  far left, then a white panel with a compact icon row (new session · local
  terminal · new folder · find box) and an Explorer-style tree with yellow
  folders, chevron expanders and blue row selection.
- **Tabs.** Classic framed document tabs (gray inactive, white active with a
  blue top rule) instead of underline tabs; framed pane.
- **Command bar.** A plain `Command:` strip under each terminal tab.
- **Welcome page, Settings, Session editor and dialogs** re-flowed to
  MobaXterm's flat groups, top tab strip and 24 px controls; inline "bento"
  radii removed everywhere.
- Backend, protocol, session, vault and reconnect logic are untouched;
  `settings.theme` gains one additional id (`mobaxterm`) and defaults to it.

### Added
- **Live theme switching.** `theme.add_theme_changed_callback()` notifies views
  after every `apply_theme()`; the main window, session-tab headers, sidebar,
  dashboard, state chips and badge icons re-tint in place — switching a theme
  no longer leaves stale, wrongly-coloured icons and chips behind until a
  restart.
- **Protocol mini-badges.** Tabs, sidebar rows and dashboard "Recent
  Connections" rows use `theme.protocol_badge()` — the protocol glyph on a
  rounded, colour-coded tile (SSH green, RDP blue, local = accent) for
  one-glance protocol reading.
- **Command palette two-pane preview.** A right-hand preview pane shows the
  selected command's icon, subtitle, category chip and shortcut while you
  navigate results.
- **Danger buttons.** A `#danger` button style (red fill, hover/pressed
  shades) for destructive actions: session Delete, vault entry Delete, tunnel
  Remove, port-forward Remove. The missing `#accent` button style referenced
  by the session editor's Connect button was also added.
- **Real checkbox/menu checkmarks.** Checkboxes, radio buttons and menu
  indicators now draw a proper check/dot glyph (per-theme SVG generated into
  the system temp cache) instead of a filled square.
- **Dashboard polish.** Action cards gained caption lines ("Instant shell",
  "Everything, one keystroke"), the shortcut hint row became real keycap
  chips, and all dashboard labels moved to theme-aware QSS classes.

### Changed
- **Theme-aware chrome via QSS.** Sidebar title/count/hint, tab-count badge,
  session-recents rows and the session close button are styled by the global
  stylesheet (new `#sideTitle`, `#sideCount`, `#sessionTree`, `#tabCount`,
  `#tabClose`, `#dashTitle`, `#cardTitle`, `#cardSub`, `#protoChip`, `#kbd`
  selectors), so they follow themes and density instead of baked colours.
- **Tooltips & combo popups.** Roomier tooltip padding/radius; combo dropdown
  rows got padding, hover and rounded selection.
- **Progress bars** use an accent gradient chunk.
- **Session delete confirmation** names the consequences and marks the
  confirm button as destructive.
- Sidebar "Terminal" and "New" buttons carry their correct glyphs (terminal /
  plus) instead of console / plus; folder delete uses the trash icon.
- **RDP resize re-fit now coalesces and relaunches cleanly.** The embedded
  desktop re-fits at most once per settled resize (resize notifications are
  debounced ~250 ms), never while another re-fit is in flight, and the client
  is relaunched only after the old one has released the parent X window — so
  two FreeRDP clients can no longer fight over the same surface. A resize that
  would not change the remote resolution is ignored entirely.
- **A deliberate client kill is no longer reported as a crash.** Stopping a
  session (or re-fitting it) ends in `closed`, not `FAILED` /
  "RDP client crashed", and a stopped session is never auto-reconnected.
  Retired client processes are detached and released instead of staying wired
  to the session's signal handlers.

### Fixed
- **No more gap (or clipped edge) next to the embedded RDP desktop when the
  sidebar is hidden or shown.** The remote desktop is a FreeRDP-owned X child
  window, and X11 does not resize a child with its parent: hiding the sidebar
  widened the tab but left the desktop at its old width (black strip), and
  showing it again pushed the desktop under the sidebar. The embedded surface
  now resizes the child window to its own size on every layout pass
  (coalesced per frame, `protocols/rdp/x11.py`) and once more when the chrome
  settles; the client runs with `/dynamic-resolution` (instead of the
  mutually exclusive `/smart-sizing`), so FreeRDP asks the server for the new
  resolution and the desktop tracks the tab edge to edge during and after the
  toggle — with no relaunch and no interruption of the session. Plain window
  resizes take the same in-place path; the relaunch-based refit remains only
  as a fallback when the X helper is unavailable.
- **Hiding/showing the sidebar no longer kills the RDP session.** Collapsing
  or expanding the sidebar resizes every open tab; the embedded RDP surface
  read that as the user resizing the tab, killed FreeRDP (reported to the user
  as "client crashed") and left the session `closed` — a manual reconnect was
  the only way back. The window chrome now tells sessions while it is
  re-laying out (`SessionController.set_ui_layout_busy`), the RDP controller
  ignores resizes during that window plus a short settle period, and the
  sidebar tween no longer stacks (a new toggle stops the animation still
  running) or issues redundant splitter updates. Toggling the sidebar — even
  repeatedly — keeps the remote desktop connected and its state unchanged.

### Previous

- **Theme-aware icon tinting.** `theme.icon(name, tint=…)` re-renders any SVG
  icon in an arbitrary colour (strokes recoloured before rasterising), so
  icons now follow the active palette, dim/disable states and the accent —
  e.g. the Stop glyph renders in `accent_text` on the gradient Stop button.
  New `theme.badge_icon()` composes a 2-tone protocol badge (glyph on a
  rounded tile) for one-glance protocol reading.
- **High-contrast theme.** A pure black/white accessibility preset
  (`View → Theme → High contrast`, also registered in `THEME_IDS`/
  `DARK_THEMES`) for WCAG AAA sessions.
- **Density mode.** `Settings → General → User Interface → Density`
  (Comfortable/Compact) — compact trims fonts/padding across menus, inputs,
  lists, toolbars and status bar via one QSS block in `theme.apply_theme()`.
- **Collapsible sidebar with a 140 ms tween.** New **Sidebar** toolbar button
  and **View → Toggle Sidebar** (`Ctrl+B`); width and collapsed state persist
  in `settings.geometry`.
- **Pinned sessions.** Right-click a session → **Pin** (★). Pinned sessions
  float to the top of the sidebar and the dashboard "Recent Connections"
  (star-marked); stored in `session.options["pinned"]`, fully backward
  compatible.
- **Command palette v2.** Every menu action is now a searchable palette item;
  a subsequence fuzzy ranker (`fuzzy_score`, unit-tested) replaces plain
  substring matching; the last 8 executed commands are remembered
  (`settings.palette_recents`) and listed first under "Recent"; an explicit
  "No matching commands" empty state.
- **Keyboard shortcuts dialog.** `Help → Keyboard shortcuts…` shows the full
  grouped shortcut reference (new `ui/shortcuts_dialog.py`).
- **Searchable settings.** A header search box filters every settings group
  live (match on group title, row labels, control text and combo options).
- **UI preferences in settings.** `Settings → General → User Interface`:
  Density, "Show labels next to toolbar icons" (icon-only mode) and
  "Interface animations" (global reduce-motion switch honoured by every
  animation helper).
- **SFTP transfer status bar.** Bottom of the Files (SFTP) dialog: live
  byte/percent caption, speed + file count in a monospace run, and a shimmer
  progress line (`widgets.ShimmerProgressBar`) while transfers are in
  flight.
- **Dual Stop / Reconnect button.** The per-tab action button is now state
  aware: **Stop** (white glyph on accent gradient) while connected,
  **Reconnect** when down — one affordance instead of two hidden buttons;
  the state chip pulses once on connect.
- **System tray icon (where available).** Logo tile with Show/hide + Quit;
  auto-disabled on platforms without a tray.
- **Inline session validation.** Empty/invalid host or port now marks the
  field itself (red border + faint wash via `#invalid`) and clears as soon as
  you type a fix — no generic error dialog.
- **Tab double-click rename** (matches the context-menu action).
- **NASA / mission-control chrome.** Workbench QSS restyled as flight-ops
  consoles: NASA red / NASA blue accents, telemetry type, tight radii. Uses
  only system fonts already on the machine — no extra assets.
- **Multiple terminal fonts.** Settings lists a curated set of console
  typefaces (DejaVu, Liberation, Cascadia, Fira, JetBrains, IBM Plex, Hack,
  Consolas, …) plus every monospaced face installed locally, with a live
  preview.
- **App icon.** A new key + terminal mark for KB-Remote (window, launcher, and packaging).
- **Nature themes.** Settings and **View → Theme** now include Forest, Ocean,
  Sunset, Aurora, Meadow and Desert palettes alongside Dark and Light.

### Changed
- **Focus visibility.** Keyboard focus now draws a 1 px accent outline
  (offset 1 px) on buttons, tool buttons, inputs, tabs and tree rows —
  the previous QSS removed `outline` globally.
- **Unified radius scale** (4/6/8/14 px) across menus, indicators, buttons,
  inputs, tabs, tree rows, scrollbars and dialogs.
- **Accent gradient** now drives the primary buttons (`#primary`) in every
  theme.
- **Status bar figures are tabular** — the session chip uses the mono stack
  (`{ui_mono}`) so ciphers/versions/byte counts stop jittering.
- **Tab overflow:** tabs are bounded (max-width 180 px) with Qt's built-in
  `»` overflow menu so many sessions can't squish the chrome.
- **WCAG AA contrast bumps** for `fg_muted` in the light, meadow and desert
  palettes.
- **Dashboard** now shows a real logo mark (vector) and pinned-first recents.
- New icons: `panel` (sidebar toggle), `star` (pin), `clock` (recents).

### Fixed
- **Icons rendered as tofu/box glyphs.** Root cause: SVG `QIcon`s report an
  empty `availableSizes()` in Qt 6, so `theme.icon()` discarded every valid
  SVG and fell back to drawn text glyphs. The loader now verifies with a
  rasterised pixmap. All 14 core icons were also redrawn in a consistent
  2 px-stroke language.
- Duplicate `QMainWindow.closeEvent()` propagation in the main window.

### Changed
- **SSH keeps the remote VM’s own console colors.** Opening an SSH session no
  longer applies Tools → Settings theme colors (or the workbench 16-color
  palette) to the terminal. SSH tabs render the classic VGA / linux / xterm
  palette the host itself emits. Theme colors still apply to the workbench
  chrome and to local terminals.
- Removed from the UI: Broadcast input, Command snippets, Port forwarding,
  Multi-host parallel runner, and the Credential vault. Session passwords
  stay on the session itself.
- **Refreshed icon set.** Toolbar, menu, palette and tab icons were redrawn as
  a consistent stroke style (unified 24×24 grid, even weights, single neutral
  tone) so each action gets a distinct, legible glyph at 16 px. Resource-only
  change — no code or behaviour touched.

### Removed
- **Remote monitoring.** The live CPU / memory / disk / network monitor is
  gone: the bottom-docked monitor strip, the full monitor window
  (`Tools → Remote monitor…`, `Ctrl+Shift+M`), the per-tab **Monitor**
  button, the SSH `monitor` capability and the probe engine
  (`protocols/ssh/monitor.py`). SFTP still rides the session transport
  (the shared `Sparkline` widget moved to `ui/widgets.py` for the network
  tools dialog). If remote metrics come back later, treat it as a new
  plugin capability — nothing in the core session machinery references
  it anymore.

### Added
- **Nature themes (labels).** Forest, Ocean, Sunset, Aurora, Meadow and Desert
  palettes remain available under flight-ops names.

### Changed
- Settings no longer expose **Vault auto-lock** or **KDF iterations**. The
  vault stays unlocked until you lock it; new vaults still use the OWASP
  PBKDF2 default (310k).

### Fixed
- Vault `change_master()` now updates the in-memory master so later auto-saves
  stay encrypted under the new passphrase, and rotating while locked no longer
  writes an empty entry list over existing secrets.
- Corrupt or hand-edited session/settings/vault files no longer crash startup:
  numeric fields, enums, groups and forwards are coerced or skipped, and
  structurally impossible vault envelopes (0 KDF iterations, truncated nonce)
  raise `CryptoError` instead of hanging in the KDF.
- ProxyJump cycles (`A → B → A`) no longer recurse until the stack overflows.
- RDP probe and the port scanner speak IPv6, cap TPKT length so a hostile
  peer cannot balloon the read buffer, and always close sockets.
- Cluster runner always closes the SSH client and bounds captured output.
- Terminal: rich full-screen TUIs (opencode, lazygit, …) rendered flat and
  colorless — grey text on black with occasional raw escape fragments like
  `3m`.  Three gaps, all fixed:
  - pyte reports 256-color and 24-bit RGB cell attributes as hex strings
    *without* the leading `#` ("67e2f9"); the painter only recognized
    `#rrggbb`, names and numeric indices, so every themed color was
    silently dropped back to the default grey.  `#`-less hex is now
    resolved to its true color.
  - xterm OSC 10/11 "what are your default colors?" probes (used by
    opencode to auto-detect dark vs. light themes) were dropped
    unanswered, so the app stalled and guessed the wrong palette.  The
    terminal now replies with the colors it is actually painting (the
    VM's native palette for SSH tabs, the workbench theme for local
    shells).
  - kitty-style SGR colon sub-parameters (`ESC[4:3m` styled underline,
    `ESC[58:2::r:g:bm` underline color) fell outside pyte's grammar and
    leaked onto the screen as literal text; they are normalized down to
    their base attribute before parsing.

### Added
- **MobaXterm-style layout.** The menu bar is reorganised into
  **File / View / Tools / Tabs / Session / Help** (session actions under
  Session, tab actions under Tabs, tools under Tools), and the toolbar is a
  compact icon strip with the quick-connect box centred — the same
  information architecture as MobaXterm, without losing any existing feature
  (SFTP, tunnels, vault, snippets, scanner, cluster, keys and settings all
  remain one click away).
- **Per-tab command line.** Every terminal tab has a MobaXterm-style command
  bar along its bottom edge: type a command and press Enter to run it in
  that terminal (no click-to-focus needed), `Up`/`Down` recalls the tab's
  command history (newest first, consecutive duplicates skipped, capped at
  100 entries). In broadcast mode the bar sends to *all* shell tabs.
- **Docked remote monitor (bottom).** The live CPU / memory / disk / network
  figures for the active SSH session are now available as an always-available
  panel docked along the bottom of the main window (the same probe engine as
  the standalone monitor). It follows the active tab, auto-expands once per
  host on first connect, collapses to a one-line strip, and offers the same
  pause / refresh-interval / **Details** (opens the full monitor window)
  controls. Toggle from the toolbar or `View → Toggle remote monitor panel`.
- **RDP fits the terminal.** The built-in (in-app) RDP display detects the
  size of the tab's display area and launches the remote desktop at exactly
  that resolution, so the whole screen is visible with no scrolling or
  clipping — and re-fits automatically when the tab is resized. The detected
  size replaces the session's fixed resolution and is clamped to the
  FreeRDP/Windows-supported range.
- **Ctrl+wheel font zoom in terminals.** Ctrl+scroll up grows the terminal
  font, Ctrl+scroll down shrinks it (6–48 pt). Scoped to terminal widgets
  only — the RDP view is unaffected.
- **Tab now autocompletes in the terminal.** Qt was silently consuming Tab
  for focus traversal (it jumped to the toolbar instead of the shell), so
  shell completion never fired inside the app; Tab/Shift+Tab are now routed
  to the shell like in a normal terminal, while Ctrl+Tab still switches tabs.
- **One-click local terminal** — toolbar button, `Session → New local terminal`
  and `Ctrl+Shift+T` open a native shell (real PTY on POSIX, ConPTY on Windows)
  in a tab. Scratch terminals are not written to the saved-session list.
- **Remote monitoring** — live CPU, memory, swap, disk, load, logged-in users
  and network throughput for any SSH session, with sparkline history and a
  selectable refresh interval. Available from the toolbar, `Tools → Remote
  monitor…` (`Ctrl+Shift+M`) or the per-tab **Monitor** button. The probe is a
  single read-only `/proc` script per sample, reusing the existing SSH
  transport.

### Changed
- **Simplified SSH/RDP session editor.** The form now shows host, username and
  password by default; ports, tags, description, jump hosts, keepalives,
  forwards, gateways and certificate options moved behind one **Advanced
  options** disclosure. Auth rows appear only when the selected method uses
  them.
- **Simplified RDP display setup.** Two spin boxes, a colour-depth combo and
  two checkboxes are replaced by a single **Display** dropdown (Fit to window /
  Fullscreen / common resolutions / Custom…).

### Performance
- **Native Linux terminal path.** New local and SSH tabs can use the optional
  QTermWidget/Konsole-style compiled emulator, following the same split as
  SSH Pilot's VTE path: controllers keep ownership of the PTY/SSH transport,
  while VT parsing, scrollback, selection and painting leave Python. Output is
  fed through a lossless non-blocking PTY bridge and input returns as raw bytes.
  The complete pyte renderer remains the automatic fallback when the optional
  binding is absent, incompatible, or the process is headless. Select the
  engine under Settings → Terminal engine or force it with
  `RDPSTUDIO_TERMINAL_BACKEND`.
- **Remote Linux VMs feel snappier in the terminal** — two layers of work:
  - *Rendering*: full repaints measure **14.8 ms → 4.3 ms** (≈3.4×) and the
    common interactive case (one prompt line) **2.14 ms → 0.81 ms per output
    event** (≈2.6×). Consecutive same-style cells are batched into single
    `drawText` calls, styled runs are cached per row (invalidated on theme
    change), the palette and font variants are cached instead of rebuilt every
    frame, and only invalidated rows are repainted.
  - *Pumping*: the SSH worker's output pump now wakes immediately on
    keystroke-able writes (self-pipe instead of polling) and ships small
    coalesced chunks from an idle remote after **~8 ms** instead of waiting
    the full 150 ms pacing window — a prompt on the remote no longer feels
    like it "arrives late". Large bursts still coalesce (≤64 KB per emit),
    and any output still buffered when the session stops is flushed before
    teardown, so the tail of a transfer is never dropped.
- Local PTY reads now use the same idle-blocking + short coalescing window as
  remote SSH output, so chatty commands do not create one queued Qt event per
  read while an idle shell consumes no polling CPU.
- Terminal output repaints are capped at ~60 fps and can no longer be starved
  indefinitely by a fast writer (`yes`, large `cat`); the coalesce window
  adapts (16 ms while dirty, 33 ms at rest) so steady output stays smooth
  while idle tabs use almost no CPU.
- Window resizing is debounced, so dragging an edge no longer sends a PTY
  resize per pixel.
- Cursor blink repaints only the cursor cell instead of the whole widget.
- The RDP **Test server** probe runs off the GUI thread — it previously froze
  the whole application for up to 5 seconds.
- Sidebar search is debounced and the tree is rebuilt in a single batch.

### Security
- RDP passwords are no longer placed on the FreeRDP 3 command line by default;
  they are delivered through a short-lived private `/args-from:file:` file, so
  other local users cannot read them via `ps` / `/proc/<pid>/cmdline`
  (CWE-214). Direct argv remains a clearly-labelled opt-in; FreeRDP 2 retains
  a documented compatibility fallback because it lacks argument-file support.
- The configuration directory and `sessions.json` (which may hold plain-text
  passwords) are created `0700`/`0600`; pre-existing lax permissions are
  tightened on startup (CWE-276).
- Generated `.rdp` files are written `0600` and their names sanitised, closing
  a path-traversal via the session display name (CWE-22).
- SFTP downloads are confined to the destination directory, so a hostile server
  cannot escape it with `..` entries ("Zip-Slip"), and non-regular files are
  skipped.
- OSC-52 clipboard writes are no longer re-applied on every subsequent chunk
  (a remote host could hold the local clipboard hostage) and oversized payloads
  are rejected.
- Dependency floors raised past known CVEs: `paramiko>=3.4.1`
  (CVE-2023-48795, Terrapin) and `cryptography>=44.0.1` (CVE-2024-12797).

### Fixed
- Terminal: the vertical scrollbar was sizing itself to the platform default
  (~100 px) before the stylesheet applied, leaving a wide blank strip on the
  right of every terminal and wasting ~10 columns of shell width; the bar is
  now pinned to its 12 px styled width.
- Local shell: the PTY master is no longer closed while the reader thread is
  still blocked on it (which could stream an unrelated file into the terminal);
  the child's whole process group is signalled on close; a failed `Popen` no
  longer leaks a PTY pair; a bad shell command now reports an error instead of
  showing a dead "connected" tab; Reconnect works after the shell exits.
- Terminal: bold/italic no longer leak into later frames via the shared font
  object; the scrollbar sync no longer re-enters itself; the tab title is only
  re-emitted when it actually changes.
- Icon fallback no longer leaks a `QLabel` per icon and no longer aborts when
  used before a `QGuiApplication` exists.
- Session import validates its input, bounds the file size and no longer leaks
  a file handle; export reports errors instead of raising.
- `subprocess` timeouts/missing binaries are handled in the RDP server manager.
- Session editor: the SSH and RDP pages each own their authentication widgets
  now — previously the RDP page's combos shadowed the SSH page's, so auth
  method, vault credential and key path edits made on the SSH page were
  silently dropped on save.
- Quick connect: a bare `user@host` connects over SSH again. The RDP plugin
  claimed every parseable target, and because plugins are tried in order,
  `user@host` opened an RDP session; RDP now only matches an explicit `:3389`.
- Broadcast input mode and command snippets actually send to terminal tabs
  (both checked a `send_text` attribute no controller has, so they silently
  did nothing).
- Remote port forwards read the server-assigned port from the correct tuple
  element (`request_port_forward` returns `(address, port)`).
- `.rdp` files no longer contain duplicate keys (mstsc applies the last
  occurrence of a key, so the duplicate `full address` line could override
  values) and are written with a UTF-16 BOM so mstsc reads non-ASCII
  usernames/domains correctly.
- RDP probe: a classic (pre-RDP5) Connection Confirm is exactly 10 bytes and
  was wrongly rejected; partial TCP responses are reassembled before parsing.
- SSH worker: the `disconnected` signal is emitted exactly once (pump thread
  and shutdown slot could both fire it, double-counting reconnect attempts);
  the write queue no longer busy-spins when the channel accepts 0 bytes.
- SFTP/monitoring keep working across reconnects: the transport provider now
  resolves the current worker at call time instead of pinning the old one.
- Network tools: ping and DNS lookups run off the GUI thread (a closed port ×
  many probes could freeze the whole window for minutes).
- Terminal context-menu paste honours the multi-line paste confirmation again
  (Qt's `triggered(checked)` was disabling it).
- Light theme: widgets built at runtime used the dark palette unconditionally;
  `palette()` now follows the applied theme.
- Session import no longer silently overwrites a saved session when an
  imported file carries a colliding id; renaming a folder into an existing
  folder merges instead of duplicating the group entry.
- Vault: `create()` refuses to overwrite an existing vault; corrupt vault
  files raise a proper `CryptoError` instead of crashing on decode; imported
  SSH keys are forced to `0600` regardless of source permissions.
- `known_hosts` fingerprint lookup no longer indexes a dict method
  (`entry.keys[0]` → `TypeError`).
- ssh/config importer understands `Key=Value` and tab-separated entries;
  quick connect supports bracketed IPv6 (`[::1]:2222`).
- Settings with garbage numeric values no longer crash startup; a failed
  XWayland relaunch restores the previous `QT_QPA_PLATFORM`.
- Monitor network rates use the real elapsed time between samples; toasts are
  positioned at their parent window instead of the screen corner; duplicate
  `Ctrl+W` shortcut could close two tabs per keypress.
- Clean application exit: SSH worker threads are joined synchronously in
  `closeEvent` (they were torn down via a deferred timer that never ran after
  quit, causing Qt's "QThread destroyed while still running" abort).

## Unreleased

- **In-app RDP on Wayland desktops** (Ubuntu 25+/26.04, Fedora, …): the
  built-in display needs X11 window embedding, so KB-Remote now restarts
  itself through **XWayland** automatically when an RDP session is in play —
  at startup when saved RDP sessions exist, otherwise on demand via a
  **“Show inside app”** button on the RDP tab (and in Settings). The restart
  is loop-guarded (`RDPSTUDIO_XWAYLAND`), respects an explicit
  `QT_QPA_PLATFORM`, and self-checks that the xcb platform can load — if not,
  it stays on the native platform and uses the external window. Opt out any
  time with *Settings → Connection → RDP display → External*.
- **FreeRDP client fix for the built-in display**: only the X11 flavours
  (`xfreerdp3` / `xfreerdp2` / `xfreerdp`) are used for embedding — the SDL
  and Wayland clients silently ignore `/parent-window` and used to open an
  external window anyway. The support hints now say exactly what to install
  (`sudo apt install freerdp3-x11`).
- **Built-in RDP display** (self-contained, no separate window): on Linux,
  FreeRDP is launched with `/parent-window` so the remote desktop renders
  *inside* KB-Remote's tab. Keyboard/mouse are handled by the embedded
  client; resizing the tab refits the desktop. Choose the display in
  **Settings → Connection → RDP display**: *Built-in* / *External window* /
  *Automatic* (default). Falls back to the external window on Windows or
  when FreeRDP/X11 is unavailable.
- Simple connect flow: sessions take a plain **username + password** field
  directly — no vault required (leave the password empty to be asked at
  connect time). Saved passwords are stored in the local sessions file and are
  never included in JSON exports.
- RDP: new **Fit display to screen** option (FreeRDP `/smart-sizing`, mstsc
  smart sizing) that scales the remote desktop to the RDP window.
- The credential vault is now clearly optional everywhere (status bar, docs).

## 0.9.0 — initial release

- Tabbed session manager with grouped, searchable sidebar and quick connect.
- SSH: paramiko-backed shells, PTY terminal emulator (pyte) with 256-color,
  scrollback, selection/clipboard, bracketed paste, OSC-52; agent / key /
  vault-password / interactive-password auth; ProxyJump chaining; compression
  and keepalives; exponential-backoff auto-reconnect.
- SFTP: dual-pane browser, recursive transfers with progress and cancel.
- Port forwarding: local, remote, and dynamic SOCKS5 with runtime control.
- RDP: mstsc/FreeRDP session launching with saved settings (display,
  clipboard/drive redirection, RD gateway, auto-reconnect), pure-Python
  X.224 negotiation probes, local RDP server status/enable-disable.
- Security: AES-256-GCM credential vault (PBKDF2-SHA256), auto-lock,
  TOFU host-key verification with changed-key protection, redacted logging.
- Local shell tabs (PTY on POSIX, ConPTY/pywinpty or cmd fallback on Windows).
- Plugin registry with entry-point discovery (`rdpstudio.protocols`).
- Import from ~/.ssh/config; JSON export/import of sessions.
- Installers for Linux (install.sh) and Windows (install.ps1), PyInstaller
  spec, Inno Setup script, CI + release workflows.
- 54 tests including live end-to-end SSH/SFTP/tunnel coverage against a
  throwaway sshd.
