"""Encrypted credential vault.

Secrets (passwords, key passphrases) are AES-256-GCM encrypted under a master
passphrase. Nothing readable is ever written to disk; unlocking happens in
memory and the vault auto-locks after inactivity.

The vault also records *references*: SSH keys stored on disk are referenced by
path and their passphrases can live in vault entries.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .coerce import as_float, as_text
from .crypto import CryptoError, Envelope, open_envelope, seal
from .log import get_logger, redact_secret
from .persistence import (
    ConcurrentWriteError,
    StateFormatError,
    UnsupportedStateFormatError,
    atomic_write_text,
    backup_state_file,
    migrate_state_document,
    state_fingerprint,
)

log = get_logger("vault")


@dataclass
class Credential:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str = ""
    kind: str = "password"  # password | passphrase | secret
    username: str = ""
    secret: str = ""  # kept in memory only; encrypted at rest
    host_hint: str = ""
    notes: str = ""
    created_at: float = field(default_factory=time.time)
    last_rotated_at: float = 0.0
    expires_at: float = 0.0  # Unix timestamp; zero means no expiry metadata
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: object) -> Credential:
        """Repair an untrusted vault entry into the model's scalar schema."""
        if not isinstance(d, dict):
            return cls(id="")
        return cls(
            id=as_text(d.get("id")),
            name=as_text(d.get("name")),
            kind=as_text(d.get("kind"), "password"),
            username=as_text(d.get("username")),
            secret=as_text(d.get("secret")),
            host_hint=as_text(d.get("host_hint")),
            notes=as_text(d.get("notes")),
            created_at=as_float(d.get("created_at", time.time()), time.time(), minimum=0.0),
            last_rotated_at=as_float(d.get("last_rotated_at", 0.0), 0.0, minimum=0.0),
            expires_at=as_float(d.get("expires_at", 0.0), 0.0, minimum=0.0),
            updated_at=as_float(d.get("updated_at", time.time()), time.time(), minimum=0.0),
        )

    def is_expired(self, now: float | None = None) -> bool:
        return self.expires_at > 0 and self.expires_at <= (time.time() if now is None else now)

    def safe_summary(self) -> str:
        return f"{self.name or self.id} · {self.kind} · user={self.username or '—'}"


@dataclass
class CredentialProfile:
    """A named set of credential bindings with optional parent inheritance."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str = ""
    parent_id: str = ""
    bindings: dict[str, str] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: object) -> CredentialProfile:
        if not isinstance(data, dict):
            return cls(id="")
        raw_bindings = data.get("bindings", {})
        bindings = {}
        if isinstance(raw_bindings, dict):
            bindings = {
                str(key)[:80]: str(value)[:80]
                for key, value in list(raw_bindings.items())[:64]
                if isinstance(key, str) and isinstance(value, str)
            }
        return cls(
            id=as_text(data.get("id")),
            name=as_text(data.get("name")),
            parent_id=as_text(data.get("parent_id")),
            bindings=bindings,
            created_at=as_float(data.get("created_at", time.time()), time.time(), minimum=0.0),
            updated_at=as_float(data.get("updated_at", time.time()), time.time(), minimum=0.0),
        )


_VAULT_FORMAT = 1


def _migrate_vault_v0(data: dict) -> dict:
    data.setdefault("entries", [])
    data.setdefault("profiles", [])
    return data


_VAULT_MIGRATIONS = {0: _migrate_vault_v0}
_KEYRING_SERVICE = "kb-remote.credential-vault"
_VAULT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class VaultLockedError(RuntimeError):
    pass


class VaultBusyError(RuntimeError):
    pass


class CredentialVault:
    """In-memory unlocked vault backed by an encrypted file."""

    def __init__(self, path: Path, kdf_iterations: int = 310_000) -> None:
        self.path = path
        self.kdf_iterations = kdf_iterations
        self._entries: dict[str, Credential] = {}
        self._profiles: dict[str, CredentialProfile] = {}
        self._disk_fingerprint: str | None = None
        self.unlocked = False
        self.last_activity = time.monotonic()
        # The master passphrase is kept in memory *only* while unlocked so the
        # vault can re-encrypt on every change without re-prompting. It never
        # touches disk and is wiped on lock().
        self._master: str | None = None

    # ------------------------------------------------------------------
    @property
    def exists(self) -> bool:
        return self.path.exists() and self.path.stat().st_size > 0

    def create(self, master_passphrase: str) -> None:
        if self.exists:
            # Never silently overwrite an existing vault — its secrets would
            # be unrecoverable. Callers must unlock/change/delete instead.
            raise VaultBusyError("vault already exists")
        if not master_passphrase:
            raise ValueError("master passphrase must not be empty")
        previous = (
            self._entries, self._profiles, self.unlocked, self._master,
            self.last_activity, self._disk_fingerprint,
        )
        self._entries = {}
        self._profiles = {}
        self.unlocked = True
        self._master = master_passphrase
        self.last_activity = time.monotonic()
        self._disk_fingerprint = state_fingerprint(self.path)
        try:
            self._save_locked(master_passphrase)
        except BaseException:
            # A failed first write must not leave an apparently usable,
            # unlocked vault that has no durable backing file.
            (
                self._entries, self._profiles, self.unlocked, self._master,
                self.last_activity, self._disk_fingerprint,
            ) = previous
            raise

    def unlock(self, master_passphrase: str) -> None:
        if not self.exists:
            raise CryptoError("vault does not exist")
        try:
            raw_bytes = self.path.read_bytes()
            raw_text = raw_bytes.decode("utf-8")
            env = Envelope.from_json(raw_text)
            raw = open_envelope(env, master_passphrase)
            data = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            # Same class as a wrong passphrase: do not distinguish why open failed.
            raise CryptoError("wrong passphrase or vault corrupted") from exc
        try:
            data, migrated = migrate_state_document(
                data, _VAULT_FORMAT, _VAULT_MIGRATIONS
            )
        except UnsupportedStateFormatError as exc:
            raise CryptoError("vault data format is not supported") from exc
        except StateFormatError as exc:
            raise CryptoError("wrong passphrase or vault corrupted") from exc

        raw_entries = data.get("entries", [])
        raw_profiles = data.get("profiles", [])
        if not isinstance(raw_entries, list) or not isinstance(raw_profiles, list):
            raise CryptoError("wrong passphrase or vault corrupted")
        entries: dict[str, Credential] = {}
        for raw_c in raw_entries:
            if not isinstance(raw_c, dict):
                continue
            try:
                cred = Credential.from_dict(raw_c)
            except Exception:  # noqa: BLE001 - one bad entry must not lock the vault
                log.exception("skipping corrupt vault entry")
                continue
            if not cred.id:
                continue
            redact_secret(cred.secret)
            entries[cred.id] = cred

        profiles: dict[str, CredentialProfile] = {}
        for raw_profile in raw_profiles:
            profile = CredentialProfile.from_dict(raw_profile)
            if profile.id and profile.name.strip():
                profiles[profile.id] = profile

        self._entries = entries
        self._profiles = profiles
        self.unlocked = True
        self._master = master_passphrase
        self.last_activity = time.monotonic()
        self._disk_fingerprint = hashlib.sha256(raw_bytes).hexdigest()
        if migrated:
            try:
                self._save_locked(master_passphrase)
            except Exception:  # noqa: BLE001 — retain unlocked, readable legacy data
                log.exception("could not persist upgraded vault payload")
        log.info("vault unlocked (%d entries)", len(self._entries))

    def lock(self) -> None:
        for cred in self._entries.values():
            redact_secret(cred.secret)
        self._entries = {}
        self._profiles = {}
        self.unlocked = False
        self._master = None
        log.info("vault locked")

    def save_if_master(self) -> bool:
        """Persist changes if the vault holds the in-memory master key."""
        if self.unlocked and self._master:
            self._save_locked(self._master)
            return True
        return False

    # -- autolock --------------------------------------------------------
    def touch(self) -> None:
        self.last_activity = time.monotonic()

    def lock_if_due(self, idle_minutes: int) -> bool:
        if self.unlocked and idle_minutes > 0:
            if time.monotonic() - self.last_activity > idle_minutes * 60:
                self.lock()
                return True
        return False

    # -- entries ---------------------------------------------------------
    def _require_unlocked(self) -> None:
        if not self.unlocked:
            raise VaultLockedError("vault is locked")

    def entries(self) -> list[Credential]:
        """Detached copies of every entry.

        Callers (UI editors included) must not hold live objects: mutating one
        in place used to change in-memory state without persisting it and
        defeated the rollback snapshot taken by :meth:`put` (SR-15).
        """
        self._require_unlocked()
        self.touch()
        return [
            Credential.from_dict(c.to_dict())
            for c in sorted(self._entries.values(), key=lambda c: c.name.lower())
        ]

    def get(self, credential_id: str) -> Credential | None:
        """Detached copy of one entry (see :meth:`entries`)."""
        self._require_unlocked()
        self.touch()
        stored = self._entries.get(credential_id)
        return None if stored is None else Credential.from_dict(stored.to_dict())

    def put(self, cred: Credential) -> Credential:
        """Insert/update an entry and persist immediately (auto-save).

        Persistence requires the in-memory master (set by create/unlock);
        otherwise the change lives only in memory until an explicit save().
        A failed auto-save rolls the in-memory mutation back so callers never
        observe state that was reported as unsuccessfully persisted.
        """
        self._require_unlocked()
        if not isinstance(cred, Credential):
            cred = Credential.from_dict(cred)
        if not cred.id or cred.id == "new":
            cred.id = uuid.uuid4().hex[:12]
        cred.updated_at = time.time()
        # Store a snapshot, not the caller's object: a later in-place edit of
        # the caller's instance must not silently diverge from what is on disk.
        stored = Credential.from_dict(cred.to_dict())
        missing = object()
        previous = self._entries.get(stored.id, missing)
        if previous is not missing and stored.secret != previous.secret:
            stored.last_rotated_at = time.time()
        self._entries[stored.id] = stored
        try:
            self.save_if_master()
        except BaseException:
            if previous is missing:
                self._entries.pop(stored.id, None)
            else:
                self._entries[stored.id] = previous
            raise
        return Credential.from_dict(stored.to_dict())

    def delete(self, credential_id: str) -> None:
        self._require_unlocked()
        previous = self._entries.pop(credential_id, None)
        try:
            self.save_if_master()
        except BaseException:
            if previous is not None:
                self._entries[credential_id] = previous
            raise

    def rotate(
        self, credential_id: str, new_secret: str, *, expires_at: float | None = None
    ) -> Credential | None:
        """Replace one secret and record the rotation/expiry timestamps."""
        credential = self.get(credential_id)
        if credential is None:
            return None
        credential.secret = new_secret
        credential.last_rotated_at = time.time()
        if expires_at is not None:
            credential.expires_at = max(0.0, float(expires_at))
        return self.put(credential)

    def profiles(self) -> list[CredentialProfile]:
        self._require_unlocked()
        self.touch()
        return [
            copy.deepcopy(profile)
            for profile in sorted(self._profiles.values(), key=lambda item: item.name.lower())
        ]

    def get_profile(self, profile_id: str) -> CredentialProfile | None:
        self._require_unlocked()
        self.touch()
        profile = self._profiles.get(profile_id)
        return copy.deepcopy(profile) if profile is not None else None

    def _profile_chain(self, profile_id: str) -> list[CredentialProfile]:
        chain: list[CredentialProfile] = []
        seen: set[str] = set()
        current_id = profile_id
        while current_id:
            if current_id in seen:
                raise ValueError("credential profile inheritance cycle")
            if len(chain) >= 16:
                raise ValueError("credential profile inheritance exceeds 16 levels")
            seen.add(current_id)
            profile = self._profiles.get(current_id)
            if profile is None:
                break
            chain.append(profile)
            current_id = profile.parent_id
        return chain

    def put_profile(self, profile: CredentialProfile) -> CredentialProfile:
        self._require_unlocked()
        candidate = CredentialProfile.from_dict(profile.to_dict())
        if not candidate.id or candidate.id == "new":
            candidate.id = uuid.uuid4().hex[:12]
        if not candidate.name.strip():
            raise ValueError("credential profile name must not be empty")
        if candidate.parent_id and candidate.parent_id not in self._profiles and candidate.parent_id != candidate.id:
            raise ValueError("parent credential profile does not exist")
        candidate.updated_at = time.time()
        previous = self._profiles.get(candidate.id)
        self._profiles[candidate.id] = candidate
        try:
            self._profile_chain(candidate.id)
            self.save_if_master()
        except BaseException:
            if previous is None:
                self._profiles.pop(candidate.id, None)
            else:
                self._profiles[candidate.id] = previous
            raise
        return copy.deepcopy(candidate)

    def delete_profile(self, profile_id: str) -> None:
        self._require_unlocked()
        if any(profile.parent_id == profile_id for profile in self._profiles.values()):
            raise VaultBusyError("credential profile is inherited by another profile")
        previous = self._profiles.pop(profile_id, None)
        if previous is None:
            return
        try:
            self.save_if_master()
        except BaseException:
            self._profiles[profile_id] = previous
            raise

    def resolve_profile(self, profile_id: str) -> dict[str, Credential]:
        """Resolve inherited bindings to detached credentials, parent first."""
        self._require_unlocked()
        self.touch()
        chain = self._profile_chain(profile_id)
        binding_ids: dict[str, str] = {}
        for profile in reversed(chain):
            for name, credential_id in profile.bindings.items():
                if credential_id:
                    binding_ids[name] = credential_id
                else:
                    binding_ids.pop(name, None)
        resolved: dict[str, Credential] = {}
        for name, credential_id in binding_ids.items():
            credential = self.get(credential_id)
            if credential is not None:
                resolved[name] = credential
        return resolved

    def _keyring_backend(self, backend=None):
        if backend is not None:
            return backend
        try:
            import keyring
        except ImportError as exc:
            raise RuntimeError("OS keyring support requires the optional 'keyring' package") from exc
        return keyring

    def enable_keyring_unlock(self, backend=None) -> None:
        """Explicitly store the unlocked master in the platform keyring."""
        self._require_unlocked()
        if not self._master:
            raise VaultLockedError("vault master is unavailable")
        service = self._keyring_backend(backend)
        service.set_password(_KEYRING_SERVICE, str(self.path.resolve()), self._master)

    def unlock_from_keyring(self, backend=None) -> bool:
        """Unlock from an opt-in OS keyring entry; return False when absent."""
        service = self._keyring_backend(backend)
        master = service.get_password(_KEYRING_SERVICE, str(self.path.resolve()))
        if not master:
            return False
        self.unlock(master)
        return True

    def disable_keyring_unlock(self, backend=None) -> None:
        """Remove this vault's optional OS keyring entry without touching disk."""
        service = self._keyring_backend(backend)
        try:
            service.delete_password(_KEYRING_SERVICE, str(self.path.resolve()))
        except Exception as exc:  # noqa: BLE001 — missing entry is already disabled
            if type(exc).__name__ not in {"PasswordDeleteError", "NoEntry"}:
                raise

    # -- persistence -----------------------------------------------------
    def save(self, master_passphrase: str) -> None:
        self._require_unlocked()
        if not master_passphrase:
            raise ValueError("master passphrase must not be empty")
        self._save_locked(master_passphrase)
        # Explicit save establishes the key used by subsequent auto-saves.
        # Otherwise a save with a newly supplied key could be silently
        # overwritten by the stale in-memory master on the next put().
        self._master = master_passphrase

    def _save_locked(self, master_passphrase: str) -> None:
        current = state_fingerprint(self.path)
        if current != self._disk_fingerprint:
            raise ConcurrentWriteError(
                f"vault file changed on disk since it was unlocked: {self.path}"
            )
        if current is not None:
            backup_state_file(self.path)
        raw = json.dumps(
            {
                "format": _VAULT_FORMAT,
                "entries": [credential.to_dict() for credential in self._entries.values()],
                "profiles": [profile.to_dict() for profile in self._profiles.values()],
            },
            ensure_ascii=False,
        ).encode("utf-8")
        env = seal(master_passphrase, raw, self.kdf_iterations)
        atomic_write_text(self.path, env.to_json(), prefix=".vault-")
        self._disk_fingerprint = state_fingerprint(self.path)

    def change_master(self, old_passphrase: str, new_passphrase: str) -> None:
        """Re-encrypt under a new master passphrase (verifies old first).

        While unlocked, the in-memory master is updated so later auto-saves
        keep using the *new* passphrase. While locked, the file is re-encrypted
        from a throwaway probe so this instance stays locked and never writes
        an empty entry list over existing secrets.
        """
        if not new_passphrase:
            raise ValueError("master passphrase must not be empty")
        if self.unlocked:
            if self.exists:
                probe = CredentialVault(self.path, self.kdf_iterations)
                probe.unlock(old_passphrase)
                probe.lock()
            self._save_locked(new_passphrase)
            self._master = new_passphrase
            return
        if not self.exists:
            raise CryptoError("vault does not exist")
        probe = CredentialVault(self.path, self.kdf_iterations)
        probe.unlock(old_passphrase)
        try:
            probe._save_locked(new_passphrase)
        finally:
            probe.lock()


class CredentialVaultCollection:
    """Manage multiple encrypted vault files while retaining ``vault.bin``.

    The existing file is the ``default`` vault and remains the migration
    source. Additional vaults live under a private ``vaults/`` directory;
    only validated single-component names are accepted.
    """

    def __init__(self, default_vault: CredentialVault) -> None:
        self.default_vault = default_vault
        self.kdf_iterations = default_vault.kdf_iterations
        self.directory = default_vault.path.parent / "vaults"

    def _path_for(self, name: str) -> Path:
        if name == "default":
            return self.default_vault.path
        if not isinstance(name, str) or not _VAULT_NAME_RE.fullmatch(name) or name in {".", ".."}:
            raise ValueError("vault name must be 1–64 safe filename characters")
        return self.directory / f"{name}.vault"

    def names(self) -> list[str]:
        names = ["default"]
        if self.directory.exists():
            names.extend(
                path.stem
                for path in self.directory.glob("*.vault")
                if path.is_file() and not path.is_symlink() and _VAULT_NAME_RE.fullmatch(path.stem)
            )
        return sorted(set(names), key=str.lower)

    def open(self, name: str) -> CredentialVault:
        if name == "default":
            return self.default_vault
        return CredentialVault(self._path_for(name), self.kdf_iterations)

    def create(self, name: str, master_passphrase: str) -> CredentialVault:
        if name == "default":
            raise VaultBusyError("the default vault already exists or is reserved")
        path = self._path_for(name)
        if path.exists():
            raise VaultBusyError("vault already exists")
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name == "posix":
            try:
                self.directory.chmod(0o700)
            except OSError:
                pass
        vault = CredentialVault(path, self.kdf_iterations)
        vault.create(master_passphrase)
        return vault
