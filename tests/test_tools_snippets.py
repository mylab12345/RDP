"""Unit tests for snippet manager, macro storage, and variable rendering."""

from __future__ import annotations

import pytest

from rdpstudio.core.persistence import ConcurrentWriteError
from rdpstudio.tools import snippets as snippets_module
from rdpstudio.tools.snippets import DEFAULT_SNIPPETS, Snippet, SnippetStore


def test_snippet_model_and_render():
    s = Snippet(
        name="Uptime check",
        command="ssh $USER@$HOST -p $PORT uptime && echo '$SELECTION'",
        category="Admin",
    )
    rendered = s.render({"host": "10.0.0.1", "user": "ubuntu", "port": "2222", "selection": "important_log"})
    assert "ssh ubuntu@10.0.0.1 -p 2222 uptime" in rendered
    assert "'important_log'" in rendered


def test_snippet_store_persistence(tmp_path):
    p = tmp_path / "snippets.json"
    store = SnippetStore(p)
    assert len(store.snippets()) == len(DEFAULT_SNIPPETS)
    assert "System Info" in store.categories()

    custom = Snippet(name="Custom Test", command="echo hello", category="CustomCat")
    store.upsert(custom)

    store2 = SnippetStore(p)
    loaded = store2.get(custom.id)
    assert loaded is not None
    assert loaded.name == "Custom Test"
    assert "CustomCat" in store2.categories()

    assert store2.delete(custom.id) is True
    assert store2.get(custom.id) is None


def test_snippet_store_reset_defaults(tmp_path):
    p = tmp_path / "snippets.json"
    store = SnippetStore(p)
    store.delete(store.snippets()[0].id)
    assert len(store.snippets()) < len(DEFAULT_SNIPPETS)

    store.reset_defaults()
    assert len(store.snippets()) == len(DEFAULT_SNIPPETS)


def test_snippet_library_export_and_import_preserves_local_entries(tmp_path):
    source = SnippetStore(tmp_path / "source.json")
    shared = Snippet(name="Deploy", command="./deploy.sh", category="Release")
    source.upsert(shared)

    destination = SnippetStore(tmp_path / "destination.json")
    local = Snippet(name="Deploy", command="./deploy-local.sh", category="Local")
    destination.upsert(local)

    assert destination.import_dict(source.export_dict()) == len(source.snippets())
    imported = [snippet for snippet in destination.snippets() if snippet.command == "./deploy.sh"]
    assert len(imported) == 1
    assert imported[0].name == "Deploy (imported)"
    assert destination.get(local.id).command == "./deploy-local.sh"


def test_snippet_import_rejects_malformed_entries(tmp_path):
    store = SnippetStore(tmp_path / "snippets.json")
    before = len(store.snippets())
    assert store.import_dict({"snippets": [{"name": "", "command": "uptime"}, "bad"]}) == 0
    assert len(store.snippets()) == before


def test_legacy_snippet_list_migrates_and_keeps_backup(tmp_path):
    import json

    path = tmp_path / "snippets.json"
    legacy = json.dumps([{"id": "legacy", "name": "Old", "command": "uptime"}])
    path.write_text(legacy, encoding="utf-8")

    store = SnippetStore(path)

    assert store.get("legacy").command == "uptime"
    current = json.loads(path.read_text(encoding="utf-8"))
    assert current["format"] == 2
    assert (tmp_path / "snippets.json.bak").read_text(encoding="utf-8") == legacy


def test_snippet_mutations_are_transactional_and_detect_other_writers(tmp_path, monkeypatch):
    path = tmp_path / "snippets.json"
    store = SnippetStore(path)
    saved = Snippet(name="Known", command="uptime")
    store.upsert(saved)
    stale = SnippetStore(path)

    def fail_write(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(snippets_module, "atomic_write_text", fail_write)
    with pytest.raises(OSError, match="disk full"):
        store.delete(saved.id)
    assert store.get(saved.id) is not None
    monkeypatch.undo()

    store.upsert(Snippet(name="External", command="whoami"))
    with pytest.raises(ConcurrentWriteError):
        stale.upsert(Snippet(name="Stale", command="id"))
    assert all(item.name != "Stale" for item in stale.snippets())


def test_failed_snippet_quarantine_does_not_overwrite_original(tmp_path, monkeypatch):
    path = tmp_path / "snippets.json"
    original = '{"format": 99, "snippets": []}'
    path.write_text(original, encoding="utf-8")

    def fail_quarantine(*_args, **_kwargs):
        raise OSError("state directory is read-only")

    monkeypatch.setattr(snippets_module, "quarantine_state_file", fail_quarantine)
    store = SnippetStore(path)

    assert store.snippets()
    with pytest.raises(ConcurrentWriteError):
        store.upsert(Snippet(name="must-not-overwrite", command="id"))
    assert path.read_text(encoding="utf-8") == original


def test_snippet_duplicate_creates_a_persisted_independent_copy(tmp_path):
    store = SnippetStore(tmp_path / "snippets.json")
    source = Snippet(name="Deploy", command="./deploy.sh", category="Release", description="Production")
    store.upsert(source)

    duplicate = store.duplicate(source.id)
    assert duplicate is not None
    assert duplicate.id != source.id
    assert duplicate.name == "Deploy (copy)"
    assert duplicate.command == source.command
    assert duplicate.description == source.description
    assert SnippetStore(store.path).get(duplicate.id) == duplicate

    another = store.duplicate(source.id)
    assert another is not None
    assert another.name == "Deploy (copy 2)"
