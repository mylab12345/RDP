"""Host-key verification (TOFU) backed by our own known_hosts file.

Policy:
- ``strict``   - unknown hosts are rejected outright.
- ``accept-new`` (default, TOFU) - unknown hosts are accepted after the user
  confirms; *changed* keys are always treated as a hard failure requiring
  explicit, loudly-warned acceptance.

Persistence notes:
- Loading is tolerant: paramiko's ``HostKeys.load()`` raises on the first
  line it cannot parse, which includes legitimate OpenSSH marker lines
  (``@revoked``, ``@cert-authority``). One such line must never make every
  SSH connection fail, so the file is parsed line-by-line and anything
  paramiko cannot handle is skipped (but preserved on disk — see below).
- Saving never rewrites the file from paramiko's in-memory model: that
  would silently drop marker lines, comments, hashed entries in their
  original form, and key types paramiko cannot parse. Instead the existing
  lines are kept verbatim, only lines for a host whose key was explicitly
  replaced are dropped, and the newly trusted key is appended.
"""

from __future__ import annotations

import hmac
from pathlib import Path
from typing import TYPE_CHECKING

import paramiko
from paramiko.hostkeys import HostKeyEntry

from ...core.log import get_logger
from ...core.persistence import atomic_write_via_path

if TYPE_CHECKING:
    from ...core.plugin import PromptProvider

log = get_logger("ssh.knownhosts")


def _load_host_keys(path: Path) -> paramiko.HostKeys:
    """Parse ``path`` into a :class:`paramiko.HostKeys`, skipping bad lines.

    Mirrors ``HostKeys.load()`` (including its duplicate suppression) but
    tolerates lines paramiko rejects — OpenSSH ``@revoked`` /
    ``@cert-authority`` markers, truncated entries, and similar — instead
    of aborting the whole load.
    """
    keys = paramiko.HostKeys()
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return keys
    for lineno, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("@"):
            continue
        try:
            entry = HostKeyEntry.from_line(line, lineno)
        except Exception:  # noqa: BLE001 — tolerant load: skip the line
            continue
        if entry is None or entry.key is None:
            continue
        for hostname in list(entry.hostnames):
            if keys.check(hostname, entry.key):
                entry.hostnames.remove(hostname)
        if not entry.hostnames:
            continue
        try:
            keys._entries.append(entry)  # noqa: SLF001 — mirrors HostKeys.load()
        except AttributeError:  # pragma: no cover — future paramiko fallback
            for hostname in entry.hostnames:
                keys.add(hostname, entry.key.get_name(), entry.key)
    return keys


def _line_belongs_to_host(line: str, hostname: str) -> bool:
    """True when a raw known_hosts line pins ``hostname`` (plain or hashed)."""
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or stripped.startswith("@"):
        return False
    fields = stripped.split()
    if not fields:
        return False
    for host in fields[0].split(","):
        if host == hostname:
            return True
        if host.startswith("|1|"):
            try:
                hashed = paramiko.HostKeys.hash_host(hostname, host)
            except Exception:  # noqa: BLE001 — malformed hashed entry
                continue
            if hmac.compare_digest(hashed, host):
                return True
    return False


class HostKeyDecision:
    ACCEPT = "accept"
    REJECT = "reject"
    ONCE = "once"  # accept for this connection only


class KnownHostsVerifier(paramiko.MissingHostKeyPolicy):
    """paramiko policy that consults our known_hosts + the user."""

    def __init__(self, path: Path, policy: str, prompter: PromptProvider | None) -> None:
        self.path = path
        self.policy = policy  # strict | accept-new
        self.prompter = prompter
        self.host_keys = _load_host_keys(path)
        self.last_fingerprint = ""
        self.last_changed = False

    def missing_host_key(self, client: paramiko.SSHClient, hostname: str, key: paramiko.PKey):
        from .keys import fingerprint_sha64

        fingerprint = fingerprint_sha64(key)
        existing = self.host_keys.lookup(hostname)
        existing_keys = list(existing.values()) if existing else []
        known_match = any(k == key for k in existing_keys)
        changed = bool(existing_keys) and not known_match
        self.last_fingerprint = fingerprint
        self.last_changed = changed

        if known_match:
            # Exact pinned match: never re-prompt (SR-09). Paramiko still
            # calls this policy when the client's in-memory cache was empty.
            return

        if changed:
            # Changed keys are serious (possible MITM). Require explicit consent.
            accept = bool(
                self.prompter and self.prompter.ask_host_key(hostname, key.get_name(), fingerprint, changed=True)
            )
        elif self.policy == "strict":
            accept = False
        else:
            accept = bool(
                self.prompter and self.prompter.ask_host_key(hostname, key.get_name(), fingerprint, changed=False)
            )

        if not accept:
            raise paramiko.SSHException(
                f"host key for {hostname} rejected ({'changed' if changed else 'unknown'})"
            )
        if changed:
            # Replace, don't accumulate: keeping any previous key for this
            # host trusted would let the very MITM the warning was about
            # reconnect silently later (paramiko accepts any entry that
            # matches). ``HostKeys.__delitem__`` removes only the first
            # entry, so loop until none remain.
            while True:
                try:
                    del self.host_keys[hostname]
                except KeyError:
                    break
        self.host_keys.add(hostname, key.get_name(), key)
        self._save(hostname, key, replaced=changed)

    def _save(self, hostname: str, key: paramiko.PKey, *, replaced: bool) -> None:
        """Persist the newly trusted key without disturbing other lines.

        Existing lines are preserved verbatim (markers, comments, entries
        paramiko could not parse). When ``replaced`` is set, lines pinning
        ``hostname`` are dropped first so the superseded key cannot be
        honoured again. If the current file cannot be read, the save is
        aborted rather than overwriting it blindly.
        """
        if any(ch.isspace() or ord(ch) < 0x20 for ch in hostname):
            # A hostname with whitespace/control characters cannot round-trip
            # as a known_hosts line; keep the in-memory trust decision for
            # this connection but do not persist a corruptible line.
            log.warning("not persisting host key for malformed hostname %r", hostname)
            return
        new_line = f"{hostname} {key.get_name()} {key.get_base64()}"
        try:
            raw_lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        except FileNotFoundError:
            raw_lines = []
        except OSError:
            log.exception("could not re-read %s; leaving it untouched", self.path)
            return
        kept = [
            line
            for line in raw_lines
            if not (replaced and _line_belongs_to_host(line, hostname)) and line.strip() != new_line
        ]
        content = "".join(f"{line}\n" for line in kept) + new_line + "\n"
        try:
            atomic_write_via_path(
                self.path,
                lambda temp_path: temp_path.write_text(content, encoding="utf-8"),
                prefix=".known-hosts-",
            )
        except OSError:
            # The current connection already made an explicit trust decision;
            # keep it alive, but make the persistence failure visible so the
            # user is prompted again rather than relying on a partial file.
            log.exception("could not persist known_hosts")

    def known_fingerprint(self, hostname: str) -> str | None:
        entry = self.host_keys.lookup(hostname)
        if not entry:
            return None
        from .keys import fingerprint_sha64

        keys = list(entry.values())
        if not keys:
            return None
        return fingerprint_sha64(keys[0])
