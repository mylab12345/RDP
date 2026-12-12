"""Credential vault behaviour."""

from __future__ import annotations

import json
import time

import pytest

from rdpstudio.core.crypto import Envelope, open_envelope, seal
from rdpstudio.core.persistence import ConcurrentWriteError
from rdpstudio.core.vault import (
    Credential,
    CredentialProfile,
    CredentialVault,
    CredentialVaultCollection,
    VaultBusyError,
    VaultLockedError,
)


def make_vault(tmp_path):
    return CredentialVault(tmp_path / "vault.bin", kdf_iterations=60_000)


def test_create_unlock_cycle(tmp_path):
    vault = make_vault(tmp_path)
    vault.create("master1")
    cred = Credential(name="prod root", kind="password", username="root", secret="hunter2")
    vault.put(cred)
    vault.lock()

    assert not vault.unlocked
    with open(vault.path, "rb") as fh:
        blob = fh.read()
    assert b"hunter2" not in blob  # encrypted at rest

    vault2 = make_vault(tmp_path)
    vault2.unlock("master1")
    got = vault2.get(cred.id)
    assert got is not None and got.secret == "hunter2"


def test_wrong_master_fails(tmp_path):
    from rdpstudio.core.crypto import CryptoError

    vault = make_vault(tmp_path)
    vault.create("right")
    vault.lock()
    vault2 = make_vault(tmp_path)
    with open("/dev/null", "w") as _:  # silence any output
        pass
    try:
        vault2.unlock("wrong")
        raised = False
    except CryptoError:
        raised = True
    assert raised


def test_locked_operations_raise(tmp_path):
    vault = make_vault(tmp_path)
    with __import__("pytest").raises(VaultLockedError):
        vault.entries()


def test_autolock_after_idle(tmp_path):
    vault = make_vault(tmp_path)
    vault.create("m")
    vault.last_activity = time.monotonic() - 99999
    assert vault.lock_if_due(15) is True
    assert not vault.unlocked


def test_rotation_and_expiry_metadata_roundtrip(tmp_path):
    vault = make_vault(tmp_path)
    vault.create("master")
    credential = vault.put(
        Credential(name="prod", secret="old-secret", expires_at=time.time() + 10)
    )
    rotated = vault.rotate(credential.id, "new-secret", expires_at=123.0)
    assert rotated is not None
    assert rotated.secret == "new-secret"
    assert rotated.last_rotated_at > 0
    assert rotated.is_expired(now=124.0)

    vault.lock()
    reopened = make_vault(tmp_path)
    reopened.unlock("master")
    persisted = reopened.get(credential.id)
    assert persisted is not None
    assert persisted.last_rotated_at == rotated.last_rotated_at
    assert persisted.expires_at == 123.0


def test_credential_profiles_inherit_and_reject_cycles(tmp_path):
    vault = make_vault(tmp_path)
    vault.create("master")
    inherited = vault.put(Credential(name="shared", secret="base-secret"))
    override = vault.put(Credential(name="prod", secret="override-secret"))
    parent = vault.put_profile(
        CredentialProfile(name="Base", bindings={"ssh": inherited.id, "rdp": inherited.id})
    )
    child = vault.put_profile(
        CredentialProfile(name="Production", parent_id=parent.id, bindings={"ssh": override.id})
    )

    resolved = vault.resolve_profile(child.id)
    assert resolved["ssh"].secret == "override-secret"
    assert resolved["rdp"].secret == "base-secret"
    with pytest.raises(VaultBusyError):
        vault.delete_profile(parent.id)

    parent.parent_id = child.id
    with pytest.raises(ValueError, match="cycle"):
        vault.put_profile(parent)

    vault.lock()
    reopened = make_vault(tmp_path)
    reopened.unlock("master")
    assert reopened.resolve_profile(child.id)["ssh"].secret == "override-secret"


def test_multiple_vault_collection_keeps_default_and_validates_names(tmp_path):
    default = make_vault(tmp_path)
    default.create("default-master")
    collection = CredentialVaultCollection(default)
    team = collection.create("team-ops", "team-master")
    team.put(Credential(name="team", secret="team-secret"))

    assert collection.names() == ["default", "team-ops"]
    assert collection.open("default") is default
    reopened = collection.open("team-ops")
    reopened.unlock("team-master")
    assert reopened.entries()[0].secret == "team-secret"
    with pytest.raises(ValueError):
        collection.create("../outside", "master")


def test_keyring_unlock_is_explicit_and_scoped_to_vault_path(tmp_path):
    class MemoryKeyring:
        def __init__(self):
            self.values = {}

        def set_password(self, service, account, password):
            self.values[(service, account)] = password

        def get_password(self, service, account):
            return self.values.get((service, account))

        def delete_password(self, service, account):
            self.values.pop((service, account), None)

    keyring = MemoryKeyring()
    vault = make_vault(tmp_path)
    vault.create("master")
    vault.enable_keyring_unlock(keyring)
    vault.lock()

    reopened = make_vault(tmp_path)
    assert reopened.unlock_from_keyring(keyring) is True
    assert reopened.unlocked
    reopened.lock()
    reopened.disable_keyring_unlock(keyring)
    assert reopened.unlock_from_keyring(keyring) is False


def test_legacy_vault_payload_migrates_inside_encrypted_envelope(tmp_path):
    path = tmp_path / "vault.bin"
    payload = json.dumps(
        {"entries": [{"id": "legacy", "name": "Legacy", "secret": "old-secret"}]}
    ).encode("utf-8")
    legacy_envelope = seal("master", payload, 60_000)
    path.write_text(legacy_envelope.to_json(), encoding="utf-8")

    vault = CredentialVault(path, kdf_iterations=60_000)
    vault.unlock("master")

    migrated = json.loads(open_envelope(Envelope.from_json(path.read_text()), "master"))
    assert migrated["format"] == 1
    assert migrated["profiles"] == []
    assert vault.get("legacy").secret == "old-secret"
    assert (tmp_path / "vault.bin.bak").exists()


def test_vault_detects_external_writer_and_rolls_back_memory(tmp_path):
    first = make_vault(tmp_path)
    first.create("master")
    original = first.put(Credential(name="original", secret="one"))
    stale = make_vault(tmp_path)
    stale.unlock("master")

    first.put(Credential(name="external", secret="two"))
    with pytest.raises(ConcurrentWriteError):
        stale.put(Credential(name="stale", secret="three"))
    assert all(item.name != "stale" for item in stale.entries())

    stale.lock()
    stale.unlock("master")
    assert {item.name for item in stale.entries()} == {"original", "external"}
    assert stale.get(original.id).secret == "one"


def test_change_master(tmp_path):
    vault = make_vault(tmp_path)
    vault.create("old")
    cred = Credential(name="x", secret="s3cret")
    vault.put(cred)
    vault.change_master("old", "new")
    vault.lock()
    fresh = make_vault(tmp_path)
    fresh.unlock("new")
    assert fresh.get(cred.id).secret == "s3cret"
