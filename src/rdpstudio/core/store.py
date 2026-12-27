"""Session store: JSON persistence with atomic writes.

Format::

    {"format": 1, "groups": [...], "sessions": [{...}, ...]}

Vault secrets are never stored here — the store holds only references to
vault entries (``credential_id``). The one deliberate exception is a plain
password the user explicitly saves on a session (the simple no-vault flow);
it is written as-is to the local sessions file and stripped from exports.
"""

from __future__ import annotations

import copy
import hashlib
import json
import threading
import time
from pathlib import Path

from .log import get_logger
from .models import ConnectionTemplate, Session, TemplatePreview, new_id
from .naming import IMPORT_SUFFIX, unique_name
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

log = get_logger("store")

_FORMAT = 2


def _migrate_sessions_v0(data: dict) -> dict:
    data.setdefault("groups", [])
    data.setdefault("sessions", [])
    return data


def _migrate_sessions_v1(data: dict) -> dict:
    raw_sessions = data.get("sessions", [])
    if isinstance(raw_sessions, list):
        for raw in raw_sessions:
            if not isinstance(raw, dict):
                continue
            options = raw.get("options", {})
            pinned = options.get("pinned", False) if isinstance(options, dict) else False
            raw.setdefault("favorite", pinned)
    data.setdefault("templates", [])
    return data


_SESSION_MIGRATIONS = {0: _migrate_sessions_v0, 1: _migrate_sessions_v1}


class SessionStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._sessions: dict[str, Session] = {}
        self._groups: list[str] = []
        self._templates: dict[str, ConnectionTemplate] = {}
        self._disk_fingerprint: str | None = None
        self.load()

    # ------------------------------------------------------------------
    def load(self) -> None:
        with self._lock:
            self._sessions = {}
            self._groups = []
            self._templates = {}
            self._disk_fingerprint = None
            if not self.path.exists():
                return
            try:
                raw_bytes = self.path.read_bytes()
            except OSError:
                log.exception("could not read sessions file %s", self.path)
                return
            self._disk_fingerprint = hashlib.sha256(raw_bytes).hexdigest()
            try:
                raw_data = json.loads(raw_bytes.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                log.exception("corrupt sessions file %s; quarantining original", self.path)
                self._quarantine_loaded_file("corrupt")
                return
            if not isinstance(raw_data, dict):
                log.error("sessions file %s is not a JSON object; quarantining original", self.path)
                self._quarantine_loaded_file("corrupt")
                return
            try:
                data, migrated = migrate_state_document(
                    raw_data, _FORMAT, _SESSION_MIGRATIONS
                )
            except UnsupportedStateFormatError:
                log.exception("unsupported sessions format in %s; preserving original", self.path)
                self._quarantine_loaded_file("unsupported")
                return
            except StateFormatError:
                log.exception("invalid sessions format in %s; preserving original", self.path)
                self._quarantine_loaded_file("corrupt")
                return

            groups = data.get("groups", [])
            if isinstance(groups, list):
                # Preserve file order while repairing duplicate/corrupt names.
                self._groups = list(
                    dict.fromkeys(g for g in groups if isinstance(g, str) and g)
                )
            raw_sessions = data.get("sessions", [])
            if not isinstance(raw_sessions, list):
                log.error("sessions list in %s is malformed; preserving original", self.path)
                self._quarantine_loaded_file("corrupt")
                self._sessions = {}
                self._groups = []
                return
            for raw in raw_sessions:
                if not isinstance(raw, dict):
                    continue
                try:
                    session = Session.from_dict(raw)
                    if session.id:
                        self._sessions[session.id] = session
                except Exception:  # noqa: BLE001
                    log.exception("skipping corrupt session entry")

            raw_templates = data.get("templates", [])
            if isinstance(raw_templates, list):
                for raw in raw_templates:
                    if not isinstance(raw, dict):
                        continue
                    template = ConnectionTemplate.from_dict(raw)
                    if template.id and template.name.strip():
                        self._templates[template.id] = template

            if migrated:
                try:
                    self.save()
                except Exception:  # noqa: BLE001 — retain loaded data if upgrade write fails
                    log.exception("could not persist migrated sessions file %s", self.path)

    def _quarantine_loaded_file(self, label: str) -> None:
        """Preserve invalid input, but do not let a failed quarantine abort load."""
        try:
            quarantine_state_file(self.path, label=label)
        except OSError:
            log.exception("could not quarantine sessions file %s", self.path)
        # None permits a fresh write only if quarantine actually removed the
        # original. If it remains, optimistic comparison blocks accidental loss.
        self._disk_fingerprint = None

    def save(self) -> None:
        with self._lock:
            data = {
                "format": _FORMAT,
                "groups": self._groups,
                "sessions": [session.to_dict() for session in self._sessions.values()],
                "templates": [template.to_dict() for template in self._templates.values()],
            }
            self._atomic_write(json.dumps(data, indent=2, ensure_ascii=False))
            self._disk_fingerprint = state_fingerprint(self.path)

    def _atomic_write(self, text: str) -> None:
        """Optimistically reject external edits, back up, then atomically save."""
        current = state_fingerprint(self.path)
        if current != self._disk_fingerprint:
            raise ConcurrentWriteError(
                f"sessions file changed on disk since it was loaded: {self.path}"
            )
        if current is not None:
            backup_state_file(self.path)
        # This file can hold explicitly saved plain-text session passwords,
        # so the shared writer publishes it as 0600 and never exposes a
        # partially serialized replacement.
        atomic_write_text(self.path, text, prefix=".sessions-", suffix=".tmp")

    # ------------------------------------------------------------------
    def sessions(self) -> list[Session]:
        """Return detached session copies sorted for presentation."""
        with self._lock:
            ordered = sorted(self._sessions.values(), key=lambda s: s.display_name().lower())
            return [copy.deepcopy(session) for session in ordered]

    def get(self, session_id: str) -> Session | None:
        """Return a detached session copy owned by the caller."""
        with self._lock:
            current = self._sessions.get(session_id)
            return copy.deepcopy(current) if current is not None else None

    def get_copy(self, session_id: str) -> Session | None:
        """Compatibility alias for :meth:`get`."""
        return self.get(session_id)

    def update(self, session_id: str, mutator) -> Session | None:
        """Atomically mutate one session with snapshot → save → commit semantics.

        The mutator receives a detached copy. If it raises, or if the
        subsequent save fails, in-memory state is left untouched (unlike
        mutating ``get()`` results in place and then calling ``upsert()``).
        Returns a detached copy of the committed session, or None if the id
        is unknown. The session id cannot be changed by the mutator.
        """
        with self._lock:
            current = self._sessions.get(session_id)
            if current is None:
                return None
            candidate = copy.deepcopy(current)
            mutator(candidate)  # raises ⇒ no state change
            candidate.id = session_id
            candidate.updated_at = time.time()
            snapshot_groups = list(self._groups)
            self._sessions[session_id] = candidate
            if candidate.group and candidate.group not in self._groups:
                self._groups.append(candidate.group)
            try:
                self.save()
            except Exception:
                self._sessions[session_id] = current
                self._groups = snapshot_groups
                raise
            return copy.deepcopy(candidate)

    def bulk_update(self, session_ids: list[str], mutator) -> int:
        """Transactionally apply one edit to a set of saved sessions.

        The mutator receives detached candidates. A single save commits the
        batch; any mutator or persistence failure leaves memory untouched.
        """
        ids = list(dict.fromkeys(session_id for session_id in session_ids if session_id))
        with self._lock:
            candidates = {
                session_id: copy.deepcopy(self._sessions[session_id])
                for session_id in ids
                if session_id in self._sessions
            }
            if not candidates:
                return 0
            now = time.time()
            for session_id, candidate in candidates.items():
                mutator(candidate)
                candidate.id = session_id
                candidate.updated_at = now
            old_sessions = {session_id: self._sessions[session_id] for session_id in candidates}
            old_groups = list(self._groups)
            self._sessions.update(candidates)
            for candidate in candidates.values():
                if candidate.group and candidate.group not in self._groups:
                    self._groups.append(candidate.group)
            try:
                self.save()
            except Exception:
                self._sessions.update(old_sessions)
                self._groups = old_groups
                raise
            return len(candidates)

    def upsert(self, session: Session) -> None:
        with self._lock:
            owned = copy.deepcopy(session)
            owned.updated_at = time.time()
            # Snapshot what we are about to change so a failed save can be
            # rolled back (same transactional contract as update()/delete():
            # memory must never run ahead of disk).
            had_previous = owned.id in self._sessions
            previous = self._sessions.get(owned.id)
            snapshot_groups = list(self._groups)
            self._sessions[owned.id] = owned
            if owned.group and owned.group not in self._groups:
                self._groups.append(owned.group)
            try:
                self.save()
            except Exception:
                if had_previous:
                    self._sessions[owned.id] = previous
                else:
                    self._sessions.pop(owned.id, None)
                self._groups = snapshot_groups
                raise

    def delete(self, session_id: str) -> None:
        with self._lock:
            removed = self._sessions.pop(session_id, None)
            if removed is not None:
                try:
                    self.save()
                except Exception:
                    # Memory must never run ahead of disk: restore the
                    # deleted session so a failed save can't silently lose it.
                    self._sessions[session_id] = removed
                    raise

    def duplicate(self, session_id: str) -> Session | None:
        s = self.get(session_id)
        if not s:
            return None
        dup = s.copy()
        self.upsert(dup)
        return dup

    # --- templates -----------------------------------------------------
    def templates(self) -> list[ConnectionTemplate]:
        with self._lock:
            return [
                copy.deepcopy(template)
                for template in sorted(self._templates.values(), key=lambda item: item.name.lower())
            ]

    def get_template(self, template_id: str) -> ConnectionTemplate | None:
        with self._lock:
            template = self._templates.get(template_id)
            return copy.deepcopy(template) if template is not None else None

    def put_template(self, template: ConnectionTemplate) -> ConnectionTemplate:
        candidate = ConnectionTemplate.from_dict(template.to_dict())
        if not candidate.name.strip():
            raise ValueError("template name must not be empty")
        with self._lock:
            if not candidate.id:
                candidate.id = new_id()
            previous = self._templates.get(candidate.id)
            self._templates[candidate.id] = candidate
            try:
                self.save()
            except Exception:
                if previous is None:
                    self._templates.pop(candidate.id, None)
                else:
                    self._templates[candidate.id] = previous
                raise
            return copy.deepcopy(candidate)

    def create_template(
        self, session_id: str, name: str, description: str = ""
    ) -> ConnectionTemplate | None:
        session = self.get(session_id)
        if session is None:
            return None
        return self.put_template(ConnectionTemplate.from_session(name, session, description))

    def delete_template(self, template_id: str) -> bool:
        with self._lock:
            previous = self._templates.pop(template_id, None)
            if previous is None:
                return False
            try:
                self.save()
            except Exception:
                self._templates[template_id] = previous
                raise
            return True

    def preview_template(
        self, template_id: str, target: Session
    ) -> TemplatePreview | None:
        template = self.get_template(template_id)
        return template.preview(target) if template is not None else None

    def apply_template(
        self,
        template_id: str,
        target: Session,
        approved_security_fields: set[str] | None = None,
    ) -> TemplatePreview | None:
        template = self.get_template(template_id)
        if template is None:
            return None
        return template.apply_to(target, approved_security_fields)

    # --- groups --------------------------------------------------------
    def groups(self) -> list[str]:
        with self._lock:
            return sorted(self._groups)

    def ensure_group(self, name: str) -> None:
        with self._lock:
            if not name or name in self._groups:
                return
            old_groups = list(self._groups)
            self._groups.append(name)
            try:
                self.save()
            except Exception:
                self._groups = old_groups
                raise

    def rename_group(self, old: str, new: str) -> None:
        with self._lock:
            if not new or old == new:
                return
            old_sessions = copy.deepcopy(self._sessions)
            old_groups = list(self._groups)
            try:
                for s in self._sessions.values():
                    if s.group == old:
                        s.group = new
                if old in self._groups:
                    if new in self._groups:
                        # Target group already exists: merge into it instead of
                        # ending up with the same group listed twice.
                        self._groups.remove(old)
                    else:
                        self._groups[self._groups.index(old)] = new
                elif new not in self._groups:
                    self._groups.append(new)
                self.save()
            except Exception:
                self._sessions = old_sessions
                self._groups = old_groups
                raise

    def delete_group(self, name: str, move_to: str = "") -> None:
        """Remove a group; its sessions move to ``move_to`` (top level if empty)."""
        with self._lock:
            old_sessions = copy.deepcopy(self._sessions)
            old_groups = list(self._groups)
            try:
                for s in self._sessions.values():
                    if s.group == name:
                        s.group = move_to
                if name in self._groups:
                    self._groups.remove(name)
                self.save()
            except Exception:
                self._sessions = old_sessions
                self._groups = old_groups
                raise

    def import_sessions(self, sessions: list[Session], on_conflict: str = "rename") -> int:
        """Bulk import without mutating inputs or replacing saved sessions.

        Returns the number imported.  Conflicting ids always receive a fresh
        id; when ``on_conflict`` is ``"rename"``, names receive a stable,
        unique ``(imported N)`` suffix even across repeated imports.
        """
        added = 0
        with self._lock:
            old_sessions = copy.deepcopy(self._sessions)
            old_groups = list(self._groups)
            try:
                existing_names = {s.display_name() for s in self._sessions.values()}
                for source in sessions:
                    if not isinstance(source, Session):
                        continue
                    # The store owns imported objects.  Without this copy, a
                    # caller retaining ``source`` could silently mutate persisted
                    # state after the import returned.  Sanitising here (the
                    # single import chokepoint) also strips anything that
                    # would auto-execute or disclose credentials — see
                    # ``Session.sanitized_for_import``.
                    session = source.sanitized_for_import()
                    # An import must never silently replace an existing session:
                    # exports (and third-party files) carry their own ids, so a
                    # colliding id gets a fresh one instead of overwriting.
                    while not session.id or session.id in self._sessions:
                        session.id = new_id()
                    name = session.display_name()
                    if name in existing_names and on_conflict == "rename":
                        session.name = unique_name(name, existing_names, IMPORT_SUFFIX)
                    self._sessions[session.id] = session
                    existing_names.add(session.display_name())
                    if session.group and session.group not in self._groups:
                        self._groups.append(session.group)
                    added += 1
                self.save()
            except Exception:
                self._sessions = old_sessions
                self._groups = old_groups
                raise
        return added

    def jump_hops(self, session: Session, *, max_hops: int = 16) -> list[Session]:
        """Return the ProxyJump chain for ``session``, stopping on cycles.

        The starting session is not included. Missing / non-SSH hops are
        ignored. ``max_hops`` is a hard ceiling so a corrupt file cannot
        walk forever even if ids somehow collide.
        """
        hops: list[Session] = []
        seen: set[str] = {session.id} if session.id else set()
        current = session
        for _ in range(max(0, int(max_hops))):
            jid = current.jump_session_id
            if not jid or jid in seen:
                break
            nxt = self.get(jid)
            if nxt is None or nxt.protocol != "ssh":
                break
            hops.append(nxt)
            if nxt.id:
                seen.add(nxt.id)
            current = nxt
        return hops

    def export_dict(self) -> dict:
        with self._lock:
            sessions = []
            for s in self._sessions.values():
                d = s.to_dict()
                d.pop("password", None)  # never leak saved passwords into exports
                sessions.append(d)
            return {
                "format": _FORMAT,
                "groups": list(self._groups),
                "sessions": sessions,
                "templates": [template.to_dict() for template in self._templates.values()],
            }
