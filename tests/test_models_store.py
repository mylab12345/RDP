"""Session model + store persistence."""

from rdpstudio.core.models import Forward, Session
from rdpstudio.core.store import SessionStore


def test_session_roundtrip(tmp_path):
    store = SessionStore(tmp_path / "sessions.json")
    s = Session(name="web-1", protocol="ssh", host="10.0.0.5", port=2222, username="deploy")
    s.forwards.append(Forward(kind="dynamic", listen_port=1080))
    s.tags = ["prod", "web"]
    store.upsert(s)

    store2 = SessionStore(tmp_path / "sessions.json")
    loaded = store2.get(s.id)
    assert loaded is not None
    assert loaded.host == "10.0.0.5"
    assert loaded.port == 2222
    assert loaded.forwards[0].kind == "dynamic"
    assert loaded.tags == ["prod", "web"]


def test_no_secrets_in_store(tmp_path):
    store = SessionStore(tmp_path / "sessions.json")
    store.upsert(Session(name="x", host="h", auth="password"))
    raw = (tmp_path / "sessions.json").read_text()
    # the auth method name is stored, but no secret *values* are — a plain
    # password only ever appears if the user explicitly saves one
    assert '"auth": "password"' in raw
    assert "secret" not in raw
    assert '"password": ""' in raw  # empty field, nothing stored by default


def test_saved_password_and_fit_screen_roundtrip(tmp_path):
    store = SessionStore(tmp_path / "sessions.json")
    s = Session(
        name="win", protocol="rdp", host="10.0.0.9", username="admin",
        password="s3cret", rdp_fit_screen=True,
    )
    store.upsert(s)

    store2 = SessionStore(tmp_path / "sessions.json")
    loaded = store2.get(s.id)
    assert loaded is not None
    assert loaded.password == "s3cret"
    assert loaded.rdp_fit_screen is True

    # exports must never carry saved passwords
    export = store2.export_dict()
    assert "password" not in export["sessions"][0]


def test_groups(tmp_path):
    store = SessionStore(tmp_path / "sessions.json")
    store.ensure_group("Production")
    s = Session(name="db", group="Production")
    store.upsert(s)
    assert "Production" in store.groups()
    store.rename_group("Production", "Prod")
    assert store.get(s.id).group == "Prod"
    store.delete_group("Prod")
    assert store.get(s.id).group == ""


def test_duplicate_and_import(tmp_path):
    store = SessionStore(tmp_path / "sessions.json")
    s = Session(name="db", host="db1")
    store.upsert(s)
    dup = store.duplicate(s.id)
    assert dup is not None and dup.id != s.id and dup.name.startswith("db")
    added = store.import_sessions([Session(name="db", host="other")])
    assert added == 1
    names = [x.display_name() for x in store.sessions()]
    assert any("(imported)" in n for n in names)


def test_update_commits_and_persists(tmp_path):
    store = SessionStore(tmp_path / "sessions.json")
    s = Session(name="web", host="h", group="A")
    store.upsert(s)
    updated = store.update(s.id, lambda c: setattr(c, "group", "B"))
    assert updated is not None and updated.group == "B"
    assert store.get(s.id).group == "B"
    assert "B" in store.groups()
    reloaded = SessionStore(tmp_path / "sessions.json")
    assert reloaded.get(s.id).group == "B"


def test_update_unknown_id_returns_none(tmp_path):
    store = SessionStore(tmp_path / "sessions.json")
    assert store.update("missing", lambda c: None) is None


def test_update_mutator_error_leaves_state_untouched(tmp_path):
    store = SessionStore(tmp_path / "sessions.json")
    s = Session(name="web", host="h", group="A")
    store.upsert(s)

    def _boom(candidate):
        candidate.group = "B"
        raise RuntimeError("nope")

    try:
        store.update(s.id, _boom)
    except RuntimeError:
        pass
    assert store.get(s.id).group == "A"
    assert "B" not in store.groups()


def test_update_save_failure_rolls_back_memory(tmp_path, monkeypatch):
    store = SessionStore(tmp_path / "sessions.json")
    s = Session(name="web", host="h", group="A")
    store.upsert(s)

    def _fail(_text):
        raise OSError("disk gone")

    monkeypatch.setattr(store, "_atomic_write", _fail)
    try:
        store.update(s.id, lambda c: setattr(c, "group", "B"))
    except OSError:
        pass
    assert store.get(s.id).group == "A"
    assert "B" not in store.groups()


def test_get_copy_is_detached(tmp_path):
    store = SessionStore(tmp_path / "sessions.json")
    s = Session(name="web", host="h", group="A")
    store.upsert(s)
    dup = store.get_copy(s.id)
    assert dup is not None
    dup.group = "B"
    dup.options["pinned"] = True
    assert store.get(s.id).group == "A"
    assert "pinned" not in store.get(s.id).options


def test_first_class_favorite_roundtrips_legacy_pinned_value(tmp_path):
    legacy = Session.from_dict({"options": {"pinned": True}})
    assert legacy.favorite is True

    store = SessionStore(tmp_path / "sessions.json")
    store.upsert(legacy)
    loaded = SessionStore(store.path).get(legacy.id)
    assert loaded is not None and loaded.favorite is True
    assert loaded.options["pinned"] is True

    loaded.favorite = False
    store.upsert(loaded)
    assert SessionStore(store.path).get(legacy.id).favorite is False


def test_bulk_update_is_one_transaction_and_rolls_back_on_write_failure(tmp_path, monkeypatch):
    store = SessionStore(tmp_path / "sessions.json")
    first = Session(name="one", group="A")
    second = Session(name="two", group="A")
    store.upsert(first)
    store.upsert(second)

    assert store.bulk_update([first.id, second.id, "missing"], lambda item: setattr(item, "group", "B")) == 2
    assert {store.get(sid).group for sid in (first.id, second.id)} == {"B"}

    def fail_write(_text):
        raise OSError("disk gone")

    monkeypatch.setattr(store, "_atomic_write", fail_write)
    try:
        store.bulk_update([first.id, second.id], lambda item: setattr(item, "group", "C"))
    except OSError:
        pass
    assert {store.get(sid).group for sid in (first.id, second.id)} == {"B"}


def test_connection_template_strips_credentials_and_previews_security_changes(tmp_path):
    from rdpstudio.core.models import ConnectionTemplate

    store = SessionStore(tmp_path / "sessions.json")
    source = Session(
        name="prod", protocol="rdp", host="prod.example", username="ops",
        password="do-not-copy", auth="credential", credential_id="cred-id",
        rdp_clipboard=False, rdp_drives=True,
    )
    source.options["private_extension"] = "do-not-copy-options"
    store.upsert(source)

    template = store.create_template(source.id, "Production", "approved target settings")
    assert template is not None
    saved = store.get_template(template.id)
    assert saved is not None
    assert "password" not in saved.values
    assert "credential_id" not in saved.values
    assert "options" not in saved.values
    assert "do-not-copy" not in str(saved.to_dict())

    untrusted = ConnectionTemplate(
        name="Untrusted",
        values={
            "host": "safe.example",
            "password": "must-not-export",
            "credential_id": "private-id",
            "options": {"private": "option"},
            "plugin_private": "unapproved field",
        },
    )
    assert untrusted.to_dict()["values"] == {"host": "safe.example"}

    target = Session(name="draft", protocol="ssh", host="old.example", password="keep-me")
    preview = store.preview_template(template.id, target)
    assert preview is not None
    assert preview.session.host == "prod.example"
    assert preview.session.protocol == "ssh"  # protocol is explicit/previewable
    assert preview.session.password == "keep-me"
    assert preview.security_changes["protocol"] == "rdp"
    assert preview.security_changes["rdp_clipboard"] is False
    assert preview.security_changes["rdp_drives"] is True

    applied = store.apply_template(template.id, target, {"protocol", "rdp_clipboard"})
    assert applied is not None
    assert applied.session.protocol == "rdp"
    assert applied.session.rdp_clipboard is False
    assert applied.session.rdp_drives is False


def test_store_detects_external_writer_and_keeps_candidate_rollback(tmp_path):
    import pytest

    from rdpstudio.core.persistence import ConcurrentWriteError

    path = tmp_path / "sessions.json"
    first = SessionStore(path)
    session = Session(name="prod", host="prod.example")
    first.upsert(session)
    stale = SessionStore(path)

    first.update(session.id, lambda item: setattr(item, "host", "new.example"))
    with pytest.raises(ConcurrentWriteError):
        stale.update(session.id, lambda item: setattr(item, "host", "stale.example"))

    assert stale.get(session.id).host == "prod.example"
    stale.load()
    assert stale.get(session.id).host == "new.example"


def test_update_concurrent_readers_and_writers(tmp_path):
    import threading

    store = SessionStore(tmp_path / "sessions.json")
    s = Session(name="web", host="h")
    store.upsert(s)
    errors: list = []

    def _writer(n):
        try:
            for i in range(25):
                store.update(s.id, lambda c, v=f"w{n}-{i}": c.options.update(tag=v))
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    def _reader():
        try:
            for _ in range(50):
                store.get(s.id)
                store.get_copy(s.id)
                store.sessions()
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=_writer, args=(n,)) for n in range(4)]
    threads += [threading.Thread(target=_reader) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert store.get(s.id) is not None
