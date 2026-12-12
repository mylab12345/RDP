"""Command snippets & macros store with categorized presets."""

from __future__ import annotations

import copy
import hashlib
import json
import threading
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..core import paths
from ..core.log import get_logger
from ..core.naming import COPY_SUFFIX, IMPORT_SUFFIX, unique_name
from ..core.persistence import (
    ConcurrentWriteError,
    StateFormatError,
    UnsupportedStateFormatError,
    atomic_write_text,
    backup_state_file,
    migrate_state_document,
    quarantine_state_file,
    state_fingerprint,
)

log = get_logger("snippets")


@dataclass
class Snippet:
    name: str
    command: str
    category: str = "General"
    description: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Snippet:
        return cls(
            id=str(data.get("id", uuid.uuid4().hex[:10])),
            name=str(data.get("name", "Untitled")),
            command=str(data.get("command", "")),
            category=str(data.get("category", "General")),
            description=str(data.get("description", "")),
        )

    def render(self, context: dict[str, str] | None = None) -> str:
        """Replace placeholders such as $HOST, $USER, $PORT, $SELECTION."""
        ctx = context or {}
        rendered = self.command
        for key, val in ctx.items():
            rendered = rendered.replace(f"${key.upper()}", str(val))
            rendered = rendered.replace(f"${{{key.upper()}}}", str(val))
        return rendered


DEFAULT_SNIPPETS: list[dict[str, str]] = [
    # System Info
    {
        "category": "System Info",
        "name": "OS & Kernel Info",
        "command": "uname -a && (lsb_release -d 2>/dev/null || cat /etc/os-release | grep PRETTY_NAME)",
        "description": "Kernel version, distro, and architecture",
    },
    {
        "category": "System Info",
        "name": "CPU & Hardware Summary",
        "command": "lscpu | grep -E 'Model name|Socket|Thread|NUMA|CPU\\(s\\)'",
        "description": "CPU models, core counts, and topology",
    },
    {
        "category": "System Info",
        "name": "Memory Usage (MB)",
        "command": "free -m -h",
        "description": "Human-readable RAM and swap usage",
    },
    {
        "category": "System Info",
        "name": "Uptime & System Load",
        "command": "uptime",
        "description": "System uptime and 1/5/15 minute load averages",
    },
    # Disk & Files
    {
        "category": "Disk & Storage",
        "name": "Disk Free (Human)",
        "command": "df -hT -x tmpfs -x devtmpfs",
        "description": "Filesystem usage excluding temporary mounts",
    },
    {
        "category": "Disk & Storage",
        "name": "Largest Directories (Top 10)",
        "command": "du -ahx / 2>/dev/null | sort -rh | head -n 10",
        "description": "Find top 10 largest directories on root filesystem",
    },
    {
        "category": "Disk & Storage",
        "name": "I/O Disk Activity (iostat)",
        "command": "iostat -xz 1 3 2>/dev/null || vmstat 1 5",
        "description": "Device I/O throughput and utilization",
    },
    # Processes & Monitoring
    {
        "category": "Processes",
        "name": "Top CPU Consumers",
        "command": "ps aux --sort=-%cpu | head -n 15",
        "description": "Top 15 processes ranked by CPU usage",
    },
    {
        "category": "Processes",
        "name": "Top Memory Consumers",
        "command": "ps aux --sort=-%mem | head -n 15",
        "description": "Top 15 processes ranked by memory consumption",
    },
    {
        "category": "Processes",
        "name": "Process Tree",
        "command": "pstree -p 2>/dev/null || ps -ef --forest",
        "description": "Hierarchical process tree view",
    },
    # Networking
    {
        "category": "Network",
        "name": "Listening Ports & Services",
        "command": "ss -tulpn 2>/dev/null || netstat -tulpn",
        "description": "All listening TCP/UDP sockets with process names",
    },
    {
        "category": "Network",
        "name": "Network Interfaces & IPs",
        "command": "ip -br addr show 2>/dev/null || ifconfig -a",
        "description": "Network adapter names, states, and IPv4/IPv6 addresses",
    },
    {
        "category": "Network",
        "name": "Established Sockets",
        "command": "ss -s 2>/dev/null || netstat -s",
        "description": "Socket summary statistics",
    },
    {
        "category": "Network",
        "name": "DNS Test & Connectivity",
        "command": "ping -c 3 8.8.8.8 && curl -Is https://pypi.org | head -n 1",
        "description": "Verify external gateway and HTTP connectivity",
    },
    # Docker & Containers
    {
        "category": "Docker & Containers",
        "name": "Running Containers",
        "command": "docker ps --format 'table {{.Names}}\\t{{.Image}}\\t{{.Status}}\\t{{.Ports}}'",
        "description": "Clean tabular view of active docker containers",
    },
    {
        "category": "Docker & Containers",
        "name": "Container Resource Stats",
        "command": "docker stats --no-stream",
        "description": "Snapshot of container CPU, RAM, and network I/O",
    },
    {
        "category": "Docker & Containers",
        "name": "Docker Disk Usage",
        "command": "docker system df",
        "description": "Space used by images, containers, and volumes",
    },
    # Logs & Services
    {
        "category": "Services & Logs",
        "name": "Systemd Failed Units",
        "command": "systemctl --failed",
        "description": "List all failed systemd services and units",
    },
    {
        "category": "Services & Logs",
        "name": "Recent System Errors",
        "command": "journalctl -p 3 -xb --no-pager -n 30 2>/dev/null || dmesg -T | grep -i err | tail -n 20",
        "description": "Last 30 priority-3 (error) log entries from current boot",
    },
    {
        "category": "Services & Logs",
        "name": "Recent User Logins",
        "command": "last -n 15",
        "description": "Recent interactive login history and IP origins",
    },
]


_SNIPPET_FORMAT = 2


def _migrate_snippets_v0(data: dict) -> dict:
    data.setdefault("snippets", [])
    return data


def _migrate_snippets_v1(data: dict) -> dict:
    data.setdefault("snippets", [])
    return data


_SNIPPET_MIGRATIONS = {0: _migrate_snippets_v0, 1: _migrate_snippets_v1}


class SnippetStore:
    """Versioned, transactional JSON-backed snippet library."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or paths.snippets_file()
        self._snippets: dict[str, Snippet] = {}
        self._lock = threading.RLock()
        self._disk_fingerprint: str | None = None
        self.reload()

    def reload(self) -> None:
        with self._lock:
            self._snippets.clear()
            self._disk_fingerprint = None
            if not self.path.exists():
                self._load_defaults()
                self.save()
                return
            try:
                raw_bytes = self.path.read_bytes()
                raw_data = json.loads(raw_bytes.decode("utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                self._recover_invalid_file("corrupt")
                return
            self._disk_fingerprint = hashlib.sha256(raw_bytes).hexdigest()

            # Early releases stored a bare list. Wrap it as format 0 so the
            # same migration registry handles both historical and enveloped data.
            if isinstance(raw_data, list):
                raw_data = {"format": 0, "snippets": raw_data}
            try:
                document, migrated = migrate_state_document(
                    raw_data, _SNIPPET_FORMAT, _SNIPPET_MIGRATIONS
                )
            except UnsupportedStateFormatError:
                self._recover_invalid_file("unsupported")
                return
            except StateFormatError:
                self._recover_invalid_file("corrupt")
                return

            raw_snippets = document.get("snippets", [])
            if not isinstance(raw_snippets, list):
                self._recover_invalid_file("corrupt")
                return
            for item in raw_snippets:
                if not isinstance(item, dict):
                    continue
                try:
                    snippet = Snippet.from_dict(item)
                except Exception:  # noqa: BLE001
                    continue
                self._snippets[snippet.id] = snippet
            if migrated:
                try:
                    self.save()
                except Exception:  # noqa: BLE001 — keep loaded values if upgrade write fails
                    pass

    def _recover_invalid_file(self, label: str) -> None:
        """Load defaults without replacing malformed data if quarantine fails."""
        try:
            quarantine_state_file(self.path, label=label)
        except OSError:
            log.exception("could not quarantine snippet file %s", self.path)
        self._disk_fingerprint = None
        self._load_defaults()
        if not self.path.exists():
            self.save()

    def _load_defaults(self) -> None:
        self._snippets.clear()
        for data in DEFAULT_SNIPPETS:
            snippet = Snippet(
                name=data["name"],
                command=data["command"],
                category=data.get("category", "General"),
                description=data.get("description", ""),
            )
            self._snippets[snippet.id] = snippet

    def snippets(self) -> list[Snippet]:
        with self._lock:
            return [
                copy.deepcopy(snippet)
                for snippet in sorted(
                    self._snippets.values(), key=lambda item: (item.category.lower(), item.name.lower())
                )
            ]

    def get(self, snippet_id: str) -> Snippet | None:
        with self._lock:
            snippet = self._snippets.get(snippet_id)
            return copy.deepcopy(snippet) if snippet is not None else None

    def upsert(self, snippet: Snippet) -> None:
        candidate = Snippet.from_dict(snippet.to_dict())
        with self._lock:
            previous = self._snippets.get(candidate.id)
            self._snippets[candidate.id] = candidate
            try:
                self.save()
            except Exception:
                if previous is None:
                    self._snippets.pop(candidate.id, None)
                else:
                    self._snippets[candidate.id] = previous
                raise

    def delete(self, snippet_id: str) -> bool:
        with self._lock:
            previous = self._snippets.pop(snippet_id, None)
            if previous is None:
                return False
            try:
                self.save()
            except Exception:
                self._snippets[snippet_id] = previous
                raise
            return True

    def duplicate(self, snippet_id: str) -> Snippet | None:
        """Create a separately editable copy of a saved snippet."""
        with self._lock:
            source = self._snippets.get(snippet_id)
            if source is None:
                return None
            duplicate = copy.deepcopy(source)
            duplicate.id = uuid.uuid4().hex[:10]
            existing_names = {snippet.name for snippet in self._snippets.values()}
            duplicate.name = unique_name(source.name, existing_names, COPY_SUFFIX)
            self._snippets[duplicate.id] = duplicate
            try:
                self.save()
            except Exception:
                self._snippets.pop(duplicate.id, None)
                raise
            return copy.deepcopy(duplicate)

    def export_dict(self) -> dict[str, Any]:
        """Return a portable, versioned snippet library."""
        return {
            "format": _SNIPPET_FORMAT,
            "snippets": [snippet.to_dict() for snippet in self.snippets()],
        }

    def import_dict(self, data: object) -> int:
        """Merge a portable library without replacing local entries."""
        if isinstance(data, dict):
            try:
                data, _ = migrate_state_document(
                    data, _SNIPPET_FORMAT, _SNIPPET_MIGRATIONS
                )
            except StateFormatError:
                return 0
            raw_snippets = data.get("snippets", [])
        else:
            raw_snippets = data
        if not isinstance(raw_snippets, list):
            return 0
        candidates = [Snippet.from_dict(item) for item in raw_snippets if isinstance(item, dict)]
        candidates = [snippet for snippet in candidates if snippet.name.strip() and snippet.command.strip()]
        if not candidates:
            return 0

        with self._lock:
            previous = copy.deepcopy(self._snippets)
            existing_names = {snippet.name for snippet in self._snippets.values()}
            imported = 0
            for snippet in candidates:
                while not snippet.id or snippet.id in self._snippets:
                    snippet.id = uuid.uuid4().hex[:10]
                if snippet.name in existing_names:
                    snippet.name = unique_name(snippet.name, existing_names, IMPORT_SUFFIX)
                self._snippets[snippet.id] = snippet
                existing_names.add(snippet.name)
                imported += 1
            try:
                self.save()
            except Exception:
                self._snippets = previous
                raise
            return imported

    def categories(self) -> list[str]:
        with self._lock:
            cats = {snippet.category for snippet in self._snippets.values() if snippet.category}
            return sorted(cats, key=str.lower)

    def reset_defaults(self) -> None:
        with self._lock:
            previous = copy.deepcopy(self._snippets)
            self._load_defaults()
            try:
                self.save()
            except Exception:
                self._snippets = previous
                raise

    def save(self) -> None:
        with self._lock:
            payload = {
                "format": _SNIPPET_FORMAT,
                "snippets": [snippet.to_dict() for snippet in self.snippets()],
            }
            current = state_fingerprint(self.path)
            if current != self._disk_fingerprint:
                raise ConcurrentWriteError(
                    f"snippet file changed on disk since it was loaded: {self.path}"
                )
            if current is not None:
                backup_state_file(self.path)
            atomic_write_text(
                self.path,
                json.dumps(payload, indent=2, ensure_ascii=False),
                prefix=".snippets-",
            )
            self._disk_fingerprint = state_fingerprint(self.path)
