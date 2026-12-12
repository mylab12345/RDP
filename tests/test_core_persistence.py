"""Unit and integration coverage for durable state-file persistence."""

from __future__ import annotations

import json
import os
import stat

import pytest

from rdpstudio.core.persistence import (
    ConcurrentWriteError,
    UnsupportedStateFormatError,
    atomic_write_text,
    atomic_write_via_path,
    backup_state_file,
    migrate_state_document,
    quarantine_state_file,
)

pytestmark = [pytest.mark.unit, pytest.mark.regression]


def test_atomic_write_is_private_and_replaces_complete_content(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("old", encoding="utf-8")
    if os.name == "posix":
        path.chmod(0o644)

    atomic_write_text(path, '{"value": "✓"}')

    assert path.read_text(encoding="utf-8") == '{"value": "✓"}'
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_failed_replace_preserves_destination_and_removes_temp(tmp_path, monkeypatch):
    from rdpstudio.core import persistence

    path = tmp_path / "settings.json"
    path.write_text("known-good", encoding="utf-8")

    def fail_replace(_source, _destination):
        raise OSError("simulated full filesystem")

    monkeypatch.setattr(persistence.os, "replace", fail_replace)
    with pytest.raises(OSError, match="full filesystem"):
        atomic_write_text(path, "new", prefix=".settings-")

    assert path.read_text(encoding="utf-8") == "known-good"
    assert list(tmp_path.glob(".settings-*")) == []


def test_path_writer_failure_is_transactional(tmp_path):
    path = tmp_path / "known_hosts"
    path.write_text("trusted old key\n", encoding="utf-8")

    def broken_writer(temp_path):
        temp_path.write_text("partial", encoding="utf-8")
        raise OSError("serializer stopped")

    with pytest.raises(OSError, match="serializer stopped"):
        atomic_write_via_path(path, broken_writer, prefix=".known-hosts-")

    assert path.read_text(encoding="utf-8") == "trusted old key\n"
    assert list(tmp_path.glob(".known-hosts-*")) == []


def test_state_migration_registry_and_future_version_guard():
    upgraded, changed = migrate_state_document(
        {"format": 1, "value": "kept"},
        2,
        {1: lambda document: {**document, "new_field": True}},
    )
    assert changed is True
    assert upgraded == {"format": 2, "value": "kept", "new_field": True}

    with pytest.raises(UnsupportedStateFormatError):
        migrate_state_document({"format": 9}, 2, {})

    nested = {"format": 1, "items": [{"value": "original"}]}

    def mutate_nested(document):
        document["items"][0]["value"] = "migrated"
        return document

    copied, _ = migrate_state_document(nested, 2, {1: mutate_nested})
    assert copied["items"][0]["value"] == "migrated"
    assert nested["items"][0]["value"] == "original"


def test_state_backup_and_quarantine_preserve_private_original_bytes(tmp_path):
    source = tmp_path / "sessions.json"
    source.write_text("sensitive prior state", encoding="utf-8")

    backup = backup_state_file(source)
    assert backup == tmp_path / "sessions.json.bak"
    assert backup.read_text(encoding="utf-8") == "sensitive prior state"
    if os.name == "posix":
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600

    quarantined = quarantine_state_file(source, label="unsupported")
    assert quarantined is not None and not source.exists()
    assert quarantined.read_text(encoding="utf-8") == "sensitive prior state"
    assert "unsupported" in quarantined.name
    if os.name == "posix":
        assert stat.S_IMODE(quarantined.stat().st_mode) == 0o600


def test_settings_load_migrates_with_backup_and_detects_external_writer(tmp_path):
    from rdpstudio.core.settings import Settings

    path = tmp_path / "settings.json"
    legacy = '{"theme": "ocean", "font_size": 12}'
    path.write_text(legacy, encoding="utf-8")

    loaded = Settings.load(path)
    assert loaded.theme == "ocean"
    assert json.loads(path.read_text(encoding="utf-8"))["format"] == 2
    assert (tmp_path / "settings.json.bak").read_text(encoding="utf-8") == legacy

    second = Settings.load(path)
    loaded.theme = "contrast"
    loaded.save(path)
    second.theme = "dracula"
    with pytest.raises(ConcurrentWriteError):
        second.save(path)
    assert second.theme == "ocean"


def test_settings_write_failure_rolls_back_memory_and_preserves_disk(tmp_path, monkeypatch):
    from rdpstudio.core import settings as settings_module
    from rdpstudio.core.settings import Settings

    path = tmp_path / "settings.json"
    settings = Settings(theme="ocean")
    settings.save(path)
    original = path.read_text(encoding="utf-8")
    settings.theme = "contrast"

    def fail_write(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(settings_module, "atomic_write_text", fail_write)
    with pytest.raises(OSError, match="disk full"):
        settings.save(path)

    assert settings.theme == "ocean"
    assert path.read_text(encoding="utf-8") == original


def test_settings_quarantine_failure_does_not_overwrite_original(tmp_path, monkeypatch):
    from rdpstudio.core import settings as settings_module
    from rdpstudio.core.settings import Settings

    path = tmp_path / "settings.json"
    original = '{"format": 99, "theme": "future"}'
    path.write_text(original, encoding="utf-8")

    def fail_quarantine(*_args, **_kwargs):
        raise OSError("read-only state directory")

    monkeypatch.setattr(settings_module, "quarantine_state_file", fail_quarantine)
    settings = Settings.load(path)
    settings.theme = "contrast"
    with pytest.raises(ConcurrentWriteError):
        settings.save(path)

    assert settings.theme == "mremoteng"
    assert path.read_text(encoding="utf-8") == original


@pytest.mark.integration
def test_application_state_stores_roundtrip_through_shared_writer(tmp_path):
    """Settings, sessions, snippets, and the vault remain interoperable."""
    from rdpstudio.core.models import Session
    from rdpstudio.core.settings import Settings
    from rdpstudio.core.store import SessionStore
    from rdpstudio.core.vault import Credential, CredentialVault
    from rdpstudio.tools.snippets import Snippet, SnippetStore

    settings_path = tmp_path / "settings.json"
    settings = Settings(theme="ocean", copy_on_select=False)
    settings.save(settings_path)

    sessions_path = tmp_path / "sessions.json"
    sessions = SessionStore(sessions_path)
    sessions.upsert(Session(name="prod", host="prod.example", username="ops"))

    snippets_path = tmp_path / "snippets.json"
    snippets = SnippetStore(snippets_path)
    snippets.reset_defaults()
    custom = Snippet(name="Health", command="uptime", category="Ops")
    snippets.upsert(custom)

    vault_path = tmp_path / "vault.bin"
    vault = CredentialVault(vault_path, kdf_iterations=60_000)
    vault.create("correct horse")
    credential = vault.put(Credential(name="prod", username="ops", secret="battery staple"))
    vault.lock()

    assert Settings.load(settings_path).to_dict() == settings.to_dict()
    assert SessionStore(sessions_path).sessions()[0].host == "prod.example"
    assert SnippetStore(snippets_path).get(custom.id).command == "uptime"
    fresh_vault = CredentialVault(vault_path, kdf_iterations=60_000)
    fresh_vault.unlock("correct horse")
    assert fresh_vault.get(credential.id).secret == "battery staple"

    # All JSON-backed stores must contain complete parseable documents.
    json.loads(settings_path.read_text(encoding="utf-8"))
    json.loads(sessions_path.read_text(encoding="utf-8"))
    json.loads(snippets_path.read_text(encoding="utf-8"))
    json.loads(vault_path.read_text(encoding="utf-8"))
