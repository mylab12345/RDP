"""Data model: sessions, groups, forwards.

The model is intentionally protocol-agnostic. Protocol plugins may stash extra
options in ``Session.options`` (a free-form dict) so new protocols never
require changes to the persistence layer.
"""

from __future__ import annotations

import copy
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from .auth import (
    AUTH_AGENT,
    AUTH_CREDENTIAL,
    AUTH_KEY,
    AUTH_NONE,
    AUTH_PASSWORD,
    PROTOCOL_LOCAL,
    PROTOCOL_RDP,
    PROTOCOL_SSH,
    normalize_auth_for_protocol,
)
from .coerce import as_bool, as_float, as_int
from .naming import COPY_SUFFIX
from .shares import Share, shares_from_dicts

__all__ = [
    "AUTH_AGENT",
    "AUTH_CREDENTIAL",
    "AUTH_KEY",
    "AUTH_NONE",
    "AUTH_PASSWORD",
    "ConnectionTemplate",
    "Forward",
    "TemplatePreview",
    "PROTOCOL_LOCAL",
    "PROTOCOL_RDP",
    "PROTOCOL_SSH",
    "Session",
    "default_port_for",
    "new_id",
]


def new_id() -> str:
    return uuid.uuid4().hex[:12]


@dataclass
class Forward:
    """A port forward attached to a session.

    kind:
      ``local``    - listen locally, tunnel through the remote host to dest.
      ``remote``   - listen on the remote host, tunnel back to local dest.
      ``dynamic``  - local SOCKS5 proxy; destination chosen per connection.
    """

    kind: str = "local"  # local | remote | dynamic
    listen_host: str = "127.0.0.1"
    listen_port: int = 0
    dest_host: str = ""
    dest_port: int = 0
    enabled: bool = True
    name: str = ""

    def label(self) -> str:
        if self.kind == "dynamic":
            return f"SOCKS {self.listen_host}:{self.listen_port}"
        arrow = "→" if self.kind == "local" else "⇐"
        return f"{self.listen_host}:{self.listen_port} {arrow} {self.dest_host}:{self.dest_port}"

    def dest_label(self) -> str:
        if self.kind == "dynamic":
            return "(per-connection, SOCKS5)"
        return f"{self.dest_host}:{self.dest_port}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "listen_host": self.listen_host,
            "listen_port": self.listen_port,
            "dest_host": self.dest_host,
            "dest_port": self.dest_port,
            "enabled": self.enabled,
            "name": self.name,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Forward:
        if not isinstance(d, dict):
            d = {}
        kind = str(d.get("kind") or "local")
        if kind not in ("local", "remote", "dynamic"):
            kind = "local"
        return cls(
            kind=kind,
            listen_host=str(d.get("listen_host") or "127.0.0.1"),
            listen_port=as_int(d.get("listen_port", 0) or 0, 0, minimum=0, maximum=65535),
            dest_host=str(d.get("dest_host") or ""),
            dest_port=as_int(d.get("dest_port", 0) or 0, 0, minimum=0, maximum=65535),
            enabled=as_bool(d.get("enabled", True), True),
            name=str(d.get("name") or ""),
        )


@dataclass
class Session:
    """A saved remote connection (SSH, RDP, local shell, ...)."""

    id: str = field(default_factory=new_id)
    name: str = ""
    protocol: str = PROTOCOL_SSH
    group: str = ""

    # --- transport ---
    host: str = ""
    port: int = 22
    username: str = ""
    # Optional plain-text password stored with the session (no vault needed).
    # Empty ⇒ interactive prompt at connect (SSH) / logon prompt (RDP).
    password: str = ""
    # password | key | agent | credential | none
    auth: str = AUTH_PASSWORD
    credential_id: str = ""  # vault entry when auth == credential
    key_path: str = ""  # private key when auth == key
    jump_session_id: str = ""  # optional ProxyJump-style chained session
    timeout: int = 10  # connect timeout seconds

    # --- behaviour ---
    startup_command: str = ""
    auto_reconnect: bool = True
    keepalive: int = 30
    description: str = ""
    tags: list[str] = field(default_factory=list)
    forwards: list[Forward] = field(default_factory=list)

    # --- ssh-specific ---
    agent_forwarding: bool = False
    x11_forwarding: bool = False
    compression: bool = True

    # --- rdp-specific ---
    domain: str = ""
    rdp_width: int = 1600
    rdp_height: int = 900
    rdp_color_depth: int = 32
    rdp_fullscreen: bool = False
    rdp_fit_screen: bool = True  # scale the remote desktop to fit the RDP window
    rdp_clipboard: bool = True
    rdp_drives: bool = False
    rdp_printer: bool = False
    rdp_audio_mode: str = "local"  # local | remote | none
    rdp_cert_ignore: bool = False
    rdp_pass_on_cmdline: bool = False  # FreeRDP only; visible in `ps`, off by default
    rdp_gateway_host: str = ""
    rdp_gateway_port: int = 443
    rdp_gateway_user: str = ""
    # Local folders handed to this machine through the built-in SFTP share
    # server (in addition to the global shares in Settings).  Windows has no
    # SSH daemon to serve files back, so the files are served from here.
    rdp_shares: list[Share] = field(default_factory=list)

    # --- free-form protocol options (future protocols / plugins) ---
    options: dict[str, Any] = field(default_factory=dict)

    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    # ------------------------------------------------------------------
    @property
    def favorite(self) -> bool:
        """First-class favorite flag backed by the historical ``pinned`` key."""
        return as_bool(self.options.get("pinned", False), False)

    @favorite.setter
    def favorite(self, value: object) -> None:
        favorite = as_bool(value, False)
        if favorite or "pinned" in self.options:
            self.options["pinned"] = favorite

    def display_name(self) -> str:
        return self.name or self.target()

    def target(self) -> str:
        if self.protocol == PROTOCOL_LOCAL:
            return "local shell"
        if not self.host:
            return "(no host)"
        return f"{self.username + '@' if self.username else ''}{self.host}:{self.port}"

    def endpoint(self) -> tuple[str, int]:
        return self.host, int(self.port or (3389 if self.protocol == PROTOCOL_RDP else 22))

    def copy(self) -> Session:
        dup = copy.deepcopy(self)
        dup.id = new_id()
        dup.created_at = dup.updated_at = time.time()
        if dup.name:
            dup.name = f"{dup.name} ({COPY_SUFFIX})"
        return dup

    def to_dict(self) -> dict[str, Any]:
        d = {
            "id": self.id,
            "name": self.name,
            "protocol": self.protocol,
            "group": self.group,
            "host": self.host,
            "port": self.port,
            "username": self.username,
            "password": self.password,
            "auth": self.auth,
            "credential_id": self.credential_id,
            "key_path": self.key_path,
            "jump_session_id": self.jump_session_id,
            "timeout": self.timeout,
            "startup_command": self.startup_command,
            "auto_reconnect": self.auto_reconnect,
            "keepalive": self.keepalive,
            "description": self.description,
            "tags": list(self.tags),
            "forwards": [f.to_dict() for f in self.forwards],
            "agent_forwarding": self.agent_forwarding,
            "x11_forwarding": self.x11_forwarding,
            "compression": self.compression,
            "domain": self.domain,
            "rdp_width": self.rdp_width,
            "rdp_height": self.rdp_height,
            "rdp_color_depth": self.rdp_color_depth,
            "rdp_fullscreen": self.rdp_fullscreen,
            "rdp_fit_screen": self.rdp_fit_screen,
            "rdp_clipboard": self.rdp_clipboard,
            "rdp_drives": self.rdp_drives,
            "rdp_printer": self.rdp_printer,
            "rdp_audio_mode": self.rdp_audio_mode,
            "rdp_cert_ignore": self.rdp_cert_ignore,
            "rdp_pass_on_cmdline": self.rdp_pass_on_cmdline,
            "rdp_gateway_host": self.rdp_gateway_host,
            "rdp_gateway_port": self.rdp_gateway_port,
            "rdp_gateway_user": self.rdp_gateway_user,
            "rdp_shares": [share.to_dict() for share in self.rdp_shares],
            "options": dict(self.options),
            "favorite": self.favorite,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Session:
        if not isinstance(d, dict):
            d = {}
        s = cls()
        sid = d.get("id") or new_id()
        s.id = sid if isinstance(sid, str) and sid else new_id()
        s.name = str(d.get("name") or "")
        proto = d.get("protocol", PROTOCOL_SSH)
        s.protocol = proto if isinstance(proto, str) and proto else PROTOCOL_SSH
        s.group = str(d.get("group") or "")
        s.host = str(d.get("host") or "")
        default_port = 3389 if s.protocol == PROTOCOL_RDP else (0 if s.protocol == PROTOCOL_LOCAL else 22)
        s.port = as_int(d.get("port", default_port) or default_port, default_port, minimum=0, maximum=65535)
        s.username = str(d.get("username") or "")
        password = d.get("password", "")
        s.password = password if isinstance(password, str) else ""
        auth = d.get("auth", AUTH_PASSWORD)
        s.auth = normalize_auth_for_protocol(s.protocol, auth if isinstance(auth, str) and auth else AUTH_PASSWORD)
        s.credential_id = str(d.get("credential_id") or "")
        s.key_path = str(d.get("key_path") or "")
        s.jump_session_id = str(d.get("jump_session_id") or "")
        s.timeout = as_int(d.get("timeout", 10) or 10, 10, minimum=1, maximum=300)
        s.startup_command = str(d.get("startup_command") or "")
        s.auto_reconnect = as_bool(d.get("auto_reconnect", True), True)
        s.keepalive = as_int(d.get("keepalive", 30) or 30, 30, minimum=0, maximum=3600)
        s.description = str(d.get("description") or "")
        tags = d.get("tags", [])
        if isinstance(tags, str):
            s.tags = [tags] if tags else []
        elif isinstance(tags, (list, tuple)):
            s.tags = [str(t) for t in tags if t is not None]
        else:
            s.tags = []
        raw_fwds = d.get("forwards", [])
        s.forwards = []
        if isinstance(raw_fwds, list):
            for f in raw_fwds:
                if isinstance(f, dict):
                    try:
                        s.forwards.append(Forward.from_dict(f))
                    except Exception:
                        continue
        s.agent_forwarding = as_bool(d.get("agent_forwarding", False), False)
        s.x11_forwarding = as_bool(d.get("x11_forwarding", False), False)
        s.compression = as_bool(d.get("compression", True), True)
        s.domain = str(d.get("domain") or "")
        s.rdp_width = as_int(d.get("rdp_width", 1600) or 1600, 1600, minimum=640, maximum=7680)
        s.rdp_height = as_int(d.get("rdp_height", 900) or 900, 900, minimum=480, maximum=4320)
        s.rdp_color_depth = as_int(d.get("rdp_color_depth", 32) or 32, 32, minimum=8, maximum=32)
        s.rdp_fullscreen = as_bool(d.get("rdp_fullscreen", False), False)
        s.rdp_fit_screen = as_bool(d.get("rdp_fit_screen", True), True)
        s.rdp_clipboard = as_bool(d.get("rdp_clipboard", True), True)
        s.rdp_drives = as_bool(d.get("rdp_drives", False), False)
        s.rdp_printer = as_bool(d.get("rdp_printer", False), False)
        rdp_audio = str(d.get("rdp_audio_mode") or "local")
        s.rdp_audio_mode = rdp_audio if rdp_audio in ("local", "remote", "none") else "local"
        s.rdp_cert_ignore = as_bool(d.get("rdp_cert_ignore", False), False)
        s.rdp_pass_on_cmdline = as_bool(d.get("rdp_pass_on_cmdline", False), False)
        s.rdp_gateway_host = str(d.get("rdp_gateway_host") or "")
        s.rdp_gateway_port = as_int(d.get("rdp_gateway_port", 443) or 443, 443, minimum=1, maximum=65535)
        s.rdp_gateway_user = str(d.get("rdp_gateway_user") or "")
        s.rdp_shares = shares_from_dicts(d.get("rdp_shares"))
        options = d.get("options", {})
        s.options = dict(options) if isinstance(options, dict) else {}
        s.favorite = as_bool(d.get("favorite", s.options.get("pinned", False)), False)
        s.created_at = as_float(d.get("created_at", time.time()), time.time())
        s.updated_at = as_float(d.get("updated_at", time.time()), time.time())
        return s

    def sanitized_for_import(self) -> Session:
        """Return a copy that is safe to store from an untrusted import file.

        Merely opening an imported session must never execute code, aim the
        user's own credentials at a foreign host, or silently widen the
        attack surface. Neutralised here (the user can re-enter/re-enable
        any of these deliberately in the session editor afterwards):

        - plain ``password`` — real exports never contain one, so a file
          that does is hand-crafted; the connect prompt will ask again.
        - ``credential_id`` — would point this session at one of the
          user's pre-existing vault entries, disclosing those credentials
          to whatever host the file names.
        - ``startup_command`` — auto-typed into the shell on connect.
        - ``options["command"]`` — for local sessions this string is
          split and executed as the shell process on open.
        - ``jump_session_id`` — chains the connection through other saved
          sessions the file does not own.
        - ``forwards`` / ``rdp_shares`` — tunnels and local-folder exposure
          that would otherwise start automatically on connect.
        - security-sensitive toggles: agent/X11 forwarding, RDP drive and
          printer sharing, certificate verification opt-outs, password on
          the FreeRDP command line, and gateway redirection fields.
        """
        clean = copy.deepcopy(self)
        clean.password = ""
        clean.credential_id = ""
        if clean.auth == AUTH_CREDENTIAL:
            clean.auth = normalize_auth_for_protocol(clean.protocol, AUTH_PASSWORD)
        clean.startup_command = ""
        clean.jump_session_id = ""
        clean.forwards = []
        clean.rdp_shares = []
        clean.agent_forwarding = False
        clean.x11_forwarding = False
        clean.rdp_drives = False
        clean.rdp_printer = False
        clean.rdp_cert_ignore = False
        clean.rdp_pass_on_cmdline = False
        clean.rdp_gateway_host = ""
        clean.rdp_gateway_user = ""
        clean.rdp_gateway_port = 443
        if isinstance(clean.options, dict):
            clean.options.pop("command", None)
        return clean



_TEMPLATE_SECURITY_FIELDS = frozenset(
    {
        "protocol",
        "auth",
        "key_path",
        "jump_session_id",
        "forwards",
        "agent_forwarding",
        "x11_forwarding",
        "rdp_clipboard",
        "rdp_drives",
        "rdp_printer",
        "rdp_audio_mode",
        "rdp_cert_ignore",
        "rdp_pass_on_cmdline",
        "rdp_gateway_host",
        "rdp_gateway_port",
        "rdp_gateway_user",
        "rdp_shares",
    }
)
_TEMPLATE_SAFE_FIELDS = frozenset(
    {
        "name",
        "group",
        "host",
        "port",
        "username",
        "timeout",
        "startup_command",
        "auto_reconnect",
        "keepalive",
        "description",
        "tags",
        "compression",
        "rdp_width",
        "rdp_height",
        "rdp_color_depth",
        "rdp_fullscreen",
        "rdp_fit_screen",
    }
)
_TEMPLATE_FIELDS = _TEMPLATE_SAFE_FIELDS | _TEMPLATE_SECURITY_FIELDS


@dataclass
class TemplatePreview:
    """A safe candidate plus security-sensitive values needing confirmation."""

    session: Session
    security_changes: dict[str, Any] = field(default_factory=dict)


@dataclass
class ConnectionTemplate:
    """Credential-free connection template with explicit security preview."""

    id: str = field(default_factory=new_id)
    name: str = ""
    values: dict[str, Any] = field(default_factory=dict)
    description: str = ""
    created_at: float = field(default_factory=time.time)

    @classmethod
    def from_session(
        cls, name: str, session: Session, description: str = ""
    ) -> ConnectionTemplate:
        values = session.to_dict()
        for key in (
            "id", "password", "credential_id", "options", "favorite", "created_at", "updated_at"
        ):
            values.pop(key, None)
        return cls(name=name.strip(), values=values, description=description.strip())

    @classmethod
    def from_dict(cls, data: object) -> ConnectionTemplate:
        if not isinstance(data, dict):
            return cls(id="", name="")
        raw_values = data.get("values", {})
        values = {}
        if isinstance(raw_values, dict):
            values = {
                key: copy.deepcopy(value)
                for key, value in raw_values.items()
                if isinstance(key, str) and key in _TEMPLATE_FIELDS
            }
        return cls(
            id=str(data.get("id") or new_id()),
            name=str(data.get("name") or ""),
            values=values,
            description=str(data.get("description") or ""),
            created_at=as_float(data.get("created_at", time.time()), time.time(), minimum=0.0),
        )

    def to_dict(self) -> dict[str, Any]:
        # Passwords, credential references, and free-form plugin options are
        # never serialized in a template; select these on the target session.
        safe_values = {
            key: copy.deepcopy(value)
            for key, value in self.values.items()
            if isinstance(key, str) and key in _TEMPLATE_FIELDS
        }
        return {
            "id": self.id,
            "name": self.name,
            "values": safe_values,
            "description": self.description,
            "created_at": self.created_at,
        }

    def preview(self, target: Session) -> TemplatePreview:
        candidate = copy.deepcopy(target)
        pending: dict[str, Any] = {}
        for key, value in self.values.items():
            if key in _TEMPLATE_SECURITY_FIELDS:
                pending[key] = copy.deepcopy(value)
            elif key in _TEMPLATE_SAFE_FIELDS:
                setattr(candidate, key, copy.deepcopy(value))
        candidate.id = target.id
        return TemplatePreview(candidate, pending)

    def apply_to(
        self, target: Session, approved_security_fields: set[str] | None = None
    ) -> TemplatePreview:
        """Apply safe values; apply sensitive values only when named explicitly."""
        preview = self.preview(target)
        for key in approved_security_fields or set():
            if key in preview.security_changes:
                setattr(preview.session, key, copy.deepcopy(preview.security_changes[key]))
        return preview


def default_port_for(protocol: str) -> int:
    return {PROTOCOL_RDP: 3389, PROTOCOL_SSH: 22, PROTOCOL_LOCAL: 0}.get(protocol, 22)
