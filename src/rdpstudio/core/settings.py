"""Application settings (appearance, terminal, security defaults)."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import dataclass, field, fields
from pathlib import Path

from .coerce import as_bool, as_float, as_int, as_text
from .crypto import MAX_KDF_ITERATIONS
from .persistence import (
    ConcurrentWriteError,
    StateFormatError,
    UnsupportedStateFormatError,
    atomic_write_text,
    backup_state_file,
    migrate_state_document,
    quarantine_state_file,
    state_fingerprint,
)

# Keep the visible theme choices focused on the three workbench appearances.
# Legacy palette ids remain accepted so existing settings files keep their
# current appearance until the user chooses one of these themes.
THEME_CHOICES: tuple[tuple[str, str], ...] = (
    ("mremoteng", "Classic — mRemoteNG light workspace (default)"),
    ("studio_dark", "Modern — Studio Dark"),
    ("mremoteng_compact", "mRemoteNG Compact — dark classic workspace"),
    ("modern_compact", "Modern Compact — dark graphite workspace"),
)
_LEGACY_THEME_IDS = {
    "mobaxterm_dark",
    "mobaxterm",
    "midnight",
    "dracula",
    "ocean",
    "contrast",
}
THEME_IDS = {tid for tid, _ in THEME_CHOICES} | _LEGACY_THEME_IDS
DARK_THEMES = {
    "studio_dark",
    "mremoteng_compact",
    "modern_compact",
    "mobaxterm_dark",
    "midnight",
    "dracula",
    "ocean",
    "contrast",
}
# Fallback for a missing/unknown theme id (hand-edited or older settings.json).
DEFAULT_THEME = "mremoteng"


def visible_theme_id(theme_id: str) -> str:
    """Map a saved legacy palette to the closest visible theme choice."""
    visible_ids = {tid for tid, _ in THEME_CHOICES}
    if theme_id in visible_ids:
        return theme_id
    return "studio_dark" if theme_id in THEME_IDS else DEFAULT_THEME
_SETTINGS_FORMAT = 2


def _migrate_settings_v0(data: dict) -> dict:
    return data


def _migrate_settings_v1(data: dict) -> dict:
    return data


_SETTINGS_MIGRATIONS = {0: _migrate_settings_v0, 1: _migrate_settings_v1}

_HEX_COLOR_RE = re.compile(r"^#?[0-9a-fA-F]{6}$")


def normalize_hex_color(value: object) -> str:
    """Return a canonical ``#rrggbb`` colour or ``""`` for invalid input."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text:
        return ""
    if not _HEX_COLOR_RE.fullmatch(text):
        return ""
    if not text.startswith("#"):
        text = f"#{text}"
    return text.lower()


def _coerce_session_snapshots(value: object) -> list[dict]:
    """Repair the tab-snapshot list loaded from settings.json.

    Snapshots intentionally store only saved-session ids, not copied session
    definitions, so settings never become a second place for credentials.
    """
    if not isinstance(value, list):
        return []
    out: list[dict] = []
    for raw in value:
        if not isinstance(raw, dict):
            continue
        name = as_text(raw.get("name"), "").strip()
        ids = raw.get("session_ids", [])
        if not isinstance(ids, list):
            ids = []
        session_ids: list[str] = []
        seen: set[str] = set()
        for sid in ids:
            if not isinstance(sid, str) or not sid or sid in seen:
                continue
            seen.add(sid)
            session_ids.append(sid)
            if len(session_ids) >= 20:
                break
        if not name or not session_ids:
            continue
        out.append(
            {
                "name": name[:80],
                "session_ids": session_ids,
                "created_at": as_float(raw.get("created_at"), 0.0, minimum=0.0),
            }
        )
        if len(out) >= 12:
            break
    return out


# Curated terminal typefaces (system-installed only; nothing is bundled).
FONT_PRESETS: tuple[str, ...] = (
    "DejaVu Sans Mono",
    "Liberation Mono",
    "Nimbus Mono L",
    "FreeMono",
    "Noto Sans Mono",
    "Ubuntu Mono",
    "JetBrains Mono",
    "JetBrains Mono NL",
    "Cascadia Code",
    "Cascadia Mono",
    "Fira Code",
    "Fira Mono",
    "Source Code Pro",
    "IBM Plex Mono",
    "Hack",
    "Inconsolata",
    "Roboto Mono",
    "PT Mono",
    "Anonymous Pro",
    "Cousine",
    "Droid Sans Mono",
    "Go Mono",
    "Iosevka",
    "Iosevka Term",
    "Input Mono",
    "Menlo",
    "Monaco",
    "SF Mono",
    "Andale Mono",
    "Consolas",
    "Lucida Console",
    "Lucida Sans Typewriter",
    "Courier New",
    "Courier",
    "Monospace",
)


# Defaults for the built-in SFTP share server. Kept here so the settings UI,
# the server and the tests agree on one value.
SHARE_DEFAULT_BIND = "0.0.0.0"
SHARE_DEFAULT_PORT = 2222
SHARE_DEFAULT_USER = "kbshare"


# Welcome-dashboard personalisation (see ui/dashboard.py). ``tiles`` lists
# the launcher-tile ids shown on the dashboard, in order; the four defaults
# keep the empty workbench minimal. Unknown ids are dropped on load.
DASHBOARD_TILE_IDS: tuple[str, ...] = (
    "new_session",
    "local_terminal",
    "commands",
    "settings",
    "network_tools",
    "keys",
    "rdp_servers",
    "tunnels",
    "cluster",
)
DASHBOARD_SECTION_KEYS: tuple[str, ...] = (
    "show_quick_connect",
    "show_actions",
    "show_recents",
    "show_shortcuts",
)
DEFAULT_DASHBOARD_LAYOUT: dict = {
    "show_quick_connect": True,
    "show_actions": True,
    "show_recents": True,
    "show_shortcuts": True,
    "tiles": ["new_session", "local_terminal", "commands", "settings"],
}


def coerce_dashboard_layout(value: object) -> dict:
    """Repair a ``dashboard_layout`` mapping loaded from settings.json.

    Missing keys fall back to the defaults, unknown tile ids are dropped,
    and an empty tile list restores the default launcher set — the dashboard
    must always be able to render something useful.
    """
    out = {
        "show_quick_connect": True,
        "show_actions": True,
        "show_recents": True,
        "show_shortcuts": True,
        "tiles": list(DEFAULT_DASHBOARD_LAYOUT["tiles"]),
    }
    if not isinstance(value, dict):
        return out
    for key in DASHBOARD_SECTION_KEYS:
        # A missing key keeps the default; an explicit null/false turns the
        # section off (as_bool's JSON-null convention).
        if key in value:
            out[key] = as_bool(value[key], True)
    raw_tiles = value.get("tiles")
    if isinstance(raw_tiles, list):
        seen: set[str] = set()
        tiles: list[str] = []
        for tid in raw_tiles:
            if not isinstance(tid, str) or tid not in DASHBOARD_TILE_IDS or tid in seen:
                continue
            seen.add(tid)
            tiles.append(tid)
            if len(tiles) >= len(DASHBOARD_TILE_IDS):
                break
        if tiles:
            out["tiles"] = tiles
    return out


@dataclass
class Settings:
    # appearance
    theme: str = DEFAULT_THEME  # see THEME_IDS
    density: str = "comfortable"  # comfortable | compact
    toolbar_labels: bool = True  # icon+label vs icon-only toolbar
    animations: bool = True  # disable for reduced motion
    # Optional app-wide accent override. Empty = use the selected theme's accent.
    accent_color: str = ""
    font_family: str = ""  # auto-detect when empty
    font_size: int = 10  # points

    # terminal
    scrollback_lines: int = 5000
    copy_on_select: bool = True
    paste_on_middle_click: bool = True
    confirm_multiline_paste: bool = True
    # Remote hosts can ask to write the local clipboard via OSC-52. Off by
    # default: a hostile/compromised server must not be able to plant text
    # (e.g. a command) in the user's clipboard unconfirmed.
    allow_remote_clipboard: bool = False
    cursor_style: str = "block"  # block | underline | bar
    cursor_blink: bool = True
    terminal_line_spacing: int = 0  # extra pixels between terminal rows
    terminal_color_scheme: str = "mobaxterm"  # see ui.terminal_schemes
    # SSH tabs keep the remote host's native console palette by default;
    # opt in here to paint them in the selected scheme instead.
    terminal_override_remote: bool = False
    bell_flash: bool = True
    # automatic = native QTermWidget on a displayed Linux desktop when
    # installed, otherwise the pure-Python pyte renderer.  ``native`` and
    # ``pyte`` are useful explicit diagnostics choices.
    terminal_backend: str = "auto"  # auto | native | pyte

    # connection
    default_keepalive: int = 30
    default_auto_reconnect: bool = True
    reconnect_max_attempts: int = 12
    reconnect_base_delay: float = 1.5
    reconnect_max_delay: float = 60.0
    # accept-new (TOFU) | strict
    host_key_policy: str = "accept-new"
    # RDP display: auto (built-in when possible) | embedded | external
    rdp_client: str = "auto"

    # security
    vault_autolock_minutes: int = 15
    kdf_iterations: int = 310_000  # OWASP 2023 guidance for PBKDF2-SHA256

    # files
    default_download_dir: str = ""
    # SFTP browser transfer engine: sftp (default) | scp. SCP has no
    # directory listing, so browsing still uses SFTP — only the byte
    # transfer runs over the scp wire protocol.
    transfer_protocol: str = "sftp"

    # file sharing — the built-in SFTP share server (see
    # rdpstudio.tools.share_server). Off by default: it is a real network
    # listener, so it is only ever bound by explicit user action.
    share_server_enabled: bool = False
    share_server_autostart: bool = False  # start the listener when the app opens
    share_server_bind: str = SHARE_DEFAULT_BIND
    share_server_port: int = SHARE_DEFAULT_PORT
    share_server_user: str = SHARE_DEFAULT_USER
    # PBKDF2-HMAC-SHA256 hash (``pbkdf2-sha256$iters$salt$hash``) — the
    # plaintext is never written to disk.
    share_server_password: str = ""
    share_server_writable: bool = True
    # Global shares offered to every machine: [{"name", "path", "enabled"}].
    share_server_shares: list = field(default_factory=list)

    # window
    geometry: dict = field(default_factory=dict)
    # welcome-dashboard personalisation: visible sections + launcher tiles
    # (see DEFAULT_DASHBOARD_LAYOUT / DASHBOARD_TILE_IDS)
    dashboard_layout: dict = field(
        default_factory=lambda: coerce_dashboard_layout(None)
    )
    # command palette: recently executed commands (titles, newest first)
    palette_recents: list = field(default_factory=list)
    # recently connected session ids (newest first, capped at 10)
    recent_session_ids: list = field(default_factory=list)
    # named sets of saved session ids for restoring a working tab layout
    # [{"name": str, "session_ids": [str], "created_at": float}]
    session_snapshots: list = field(default_factory=list)

    # Runtime-only optimistic concurrency metadata; never serialized.
    _source_path: str = field(default="", repr=False, compare=False)
    _source_fingerprint: str | None = field(default=None, repr=False, compare=False)
    _saved_state: dict = field(default_factory=dict, repr=False, compare=False)

    # ------------------------------------------------------------------
    def __post_init__(self) -> None:
        self._saved_state = self._persistent_state()

    def _persistent_state(self) -> dict:
        return {
            item.name: copy.deepcopy(getattr(self, item.name))
            for item in fields(self)
            if not item.name.startswith("_")
        }

    def to_dict(self) -> dict:
        data = self._persistent_state()
        data["format"] = _SETTINGS_FORMAT
        return data

    @classmethod
    def from_dict(cls, d: object) -> Settings:
        if not isinstance(d, dict):
            return cls()
        try:
            d, _migrated = migrate_state_document(
                d, _SETTINGS_FORMAT, _SETTINGS_MIGRATIONS
            )
        except StateFormatError:
            return cls()
        valid = {f.name for f in fields(cls) if not f.name.startswith("_")}
        kwargs = {key: value for key, value in d.items() if key in valid}
        try:
            s = cls(**kwargs)
        except TypeError:
            s = cls()

        # Coerce/repair fields that can arrive as garbage from a hand-edited
        # or half-written file — a bad value must never crash startup.
        # Upper bounds matter too: a crafted settings file must not be able
        # to demand absurd allocations (giant fonts, million-line history).
        s.font_size = as_int(s.font_size, 10, minimum=6, maximum=72)
        s.scrollback_lines = as_int(s.scrollback_lines, 5000, minimum=200, maximum=250_000)
        s.default_keepalive = as_int(s.default_keepalive, 30, minimum=5, maximum=3600)
        s.reconnect_max_attempts = as_int(s.reconnect_max_attempts, 12, minimum=1, maximum=100)
        s.reconnect_base_delay = as_float(s.reconnect_base_delay, 1.5, minimum=0.2, maximum=300.0)
        s.reconnect_max_delay = as_float(s.reconnect_max_delay, 60.0, minimum=0.2, maximum=3600.0)
        s.vault_autolock_minutes = as_int(s.vault_autolock_minutes, 15, minimum=0, maximum=10080)
        s.kdf_iterations = as_int(
            s.kdf_iterations,
            310_000,
            minimum=100_000,
            maximum=MAX_KDF_ITERATIONS,
        )

        s.theme = as_text(s.theme, DEFAULT_THEME)
        s.density = as_text(s.density, "comfortable")
        s.accent_color = normalize_hex_color(s.accent_color)
        s.font_family = as_text(s.font_family)
        s.cursor_style = as_text(s.cursor_style, "block")
        s.terminal_backend = as_text(s.terminal_backend, "auto")
        s.terminal_color_scheme = as_text(s.terminal_color_scheme, "mobaxterm")
        s.host_key_policy = as_text(s.host_key_policy, "accept-new")
        s.rdp_client = as_text(s.rdp_client, "auto")
        s.default_download_dir = as_text(s.default_download_dir)
        s.transfer_protocol = as_text(s.transfer_protocol, "sftp")
        s.terminal_line_spacing = as_int(s.terminal_line_spacing, 0, minimum=0, maximum=12)

        if s.theme not in THEME_IDS:
            s.theme = DEFAULT_THEME
        if s.density not in ("comfortable", "compact"):
            s.density = "comfortable"
        if s.host_key_policy not in ("accept-new", "strict"):
            s.host_key_policy = "accept-new"
        if s.rdp_client not in ("auto", "embedded", "external"):
            s.rdp_client = "auto"
        if s.cursor_style not in ("block", "underline", "bar"):
            s.cursor_style = "block"
        if s.terminal_backend not in ("auto", "native", "pyte"):
            s.terminal_backend = "auto"
        if s.terminal_color_scheme not in (
            "mobaxterm", "dracula", "monokai", "nord",
            "solarized-dark", "solarized-light", "light",
        ):
            s.terminal_color_scheme = "mobaxterm"
        if s.transfer_protocol not in ("sftp", "scp"):
            s.transfer_protocol = "sftp"

        bool_defaults = {
            "toolbar_labels": True,
            "animations": True,
            "copy_on_select": True,
            "paste_on_middle_click": True,
            "confirm_multiline_paste": True,
            "allow_remote_clipboard": False,
            "cursor_blink": True,
            "terminal_override_remote": False,
            "bell_flash": True,
            "default_auto_reconnect": True,
        }
        for name, default in bool_defaults.items():
            setattr(s, name, as_bool(getattr(s, name), default))

        from .shares import shares_from_dicts

        s.share_server_enabled = as_bool(s.share_server_enabled, False)
        s.share_server_autostart = as_bool(s.share_server_autostart, False)
        s.share_server_writable = as_bool(s.share_server_writable, True)
        s.share_server_bind = as_text(s.share_server_bind, SHARE_DEFAULT_BIND) or SHARE_DEFAULT_BIND
        s.share_server_user = (as_text(s.share_server_user, SHARE_DEFAULT_USER) or SHARE_DEFAULT_USER).strip()
        s.share_server_port = as_int(
            s.share_server_port, SHARE_DEFAULT_PORT, minimum=1, maximum=65535
        )
        s.share_server_password = as_text(s.share_server_password)
        s.share_server_shares = [sh.to_dict() for sh in shares_from_dicts(s.share_server_shares)]

        if not isinstance(s.palette_recents, list):
            s.palette_recents = []
        s.palette_recents = [t for t in s.palette_recents if isinstance(t, str)][:8]
        if not isinstance(s.recent_session_ids, list):
            s.recent_session_ids = []
        s.recent_session_ids = [t for t in s.recent_session_ids if isinstance(t, str)][:10]
        s.session_snapshots = _coerce_session_snapshots(s.session_snapshots)
        s.dashboard_layout = coerce_dashboard_layout(s.dashboard_layout)
        if not isinstance(s.geometry, dict):
            s.geometry = {}
        s._saved_state = s._persistent_state()
        return s

    def touch_recent_session(self, session_id: str) -> None:
        """Record a connect: newest-first, de-duplicated, capped at 10."""
        if not session_id:
            return
        recents = [s for s in self.recent_session_ids if s != session_id]
        recents.insert(0, session_id)
        self.recent_session_ids = recents[:10]

    @classmethod
    def load(cls, path: Path) -> Settings:
        if not path.exists():
            return cls()

        def recovery_defaults() -> Settings:
            # If quarantine fails, the None fingerprint makes the next save
            # conflict with the still-present original instead of overwriting it.
            settings = cls()
            settings._source_path = str(path.resolve())
            settings._source_fingerprint = None
            return settings

        try:
            raw_bytes = path.read_bytes()
            document = json.loads(raw_bytes.decode("utf-8"))
            migrated_document, migrated = migrate_state_document(
                document, _SETTINGS_FORMAT, _SETTINGS_MIGRATIONS
            )
        except UnsupportedStateFormatError:
            try:
                quarantine_state_file(path, label="unsupported")
            except OSError:
                pass
            return recovery_defaults()
        except (StateFormatError, json.JSONDecodeError, OSError, UnicodeDecodeError):
            try:
                quarantine_state_file(path, label="corrupt")
            except OSError:
                pass
            return recovery_defaults()

        settings = cls.from_dict(migrated_document)
        settings._source_path = str(path.resolve())
        settings._source_fingerprint = hashlib.sha256(raw_bytes).hexdigest()
        if migrated:
            try:
                settings.save(path)
            except Exception:  # noqa: BLE001 — keep loaded values if upgrade write fails
                pass
        return settings

    def save(self, path: Path) -> None:
        resolved = str(path.resolve())
        saved_state = copy.deepcopy(self._saved_state)
        try:
            current = state_fingerprint(path)
            if self._source_path == resolved and current != self._source_fingerprint:
                raise ConcurrentWriteError(
                    f"settings file changed on disk since it was loaded: {path}"
                )
            if current is not None:
                backup_state_file(path)
            payload = json.dumps(self.to_dict(), indent=2)
            atomic_write_text(path, payload, prefix=".settings-")
        except BaseException:
            for name, value in saved_state.items():
                setattr(self, name, copy.deepcopy(value))
            raise

        self._source_path = resolved
        self._source_fingerprint = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        self._saved_state = self._persistent_state()
