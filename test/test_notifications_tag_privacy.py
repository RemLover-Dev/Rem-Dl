"""Cycle-19 hardening: notifications schema/copy, tag_excludes, privacy."""
import json

import pytest

from core import notifications, privacy, tag_excludes


@pytest.fixture()
def store(tmp_path, monkeypatch):
    f = tmp_path / "notifications.json"
    monkeypatch.setattr(notifications, "NOTIF_FILE", str(f))
    monkeypatch.setattr(notifications, "LEGACY_PIXIV_FILE",
                        str(tmp_path / "legacy.json"))
    notifications._cache.update(key=None, raw=None)
    notifications._migration_done = True
    yield f
    notifications._cache.update(key=None, raw=None)


def test_corrupt_schema_normalized_not_bricked(store):
    store.write_text(json.dumps({
        "items": [{"key": "pixiv::1", "source": "pixiv",
                   "external_id": "1", "metadata": "junk"},
                  "junk", 42],
        "seen": ["pixiv::9", 7, None],
        "last_check": {"pixiv": 5, "bad": "x"}}), encoding="utf-8")
    got = notifications.items()
    assert [i["key"] for i in got] == ["pixiv::1"]
    assert got[0]["metadata"] == {}
    assert notifications.seen_keys() == ["pixiv::9"]
    assert notifications.last_check("pixiv") == 5
    assert notifications.unread() == 1  # poll still works


def test_items_are_copies(store):
    notifications.ingest("pixiv", [{"external_id": "12345"}])
    got = notifications.items()
    got[0]["read"] = True
    got[0]["metadata"]["x"] = 1
    assert notifications.unread() == 1
    out, _, _ = notifications.summary()
    out[0]["read"] = True
    assert notifications.unread() == 1


def test_evicted_keys_remembered(store, monkeypatch):
    monkeypatch.setattr(notifications, "MAX_ITEMS", 2)
    notifications.ingest("pixiv", [{"external_id": "1111"},
                                   {"external_id": "2222"}])
    notifications.ingest("pixiv", [{"external_id": "3333"}])
    assert "pixiv::1111" in notifications.seen_keys()
    assert notifications.ingest("pixiv", [{"external_id": "1111"}]) == []


def test_short_id_no_false_positive_drop(store):
    notifications.ingest("pixiv", [{"external_id": "123"}])
    assert notifications.drop_downloaded(
        "pixiv", filename="2024/123/photo.jpg") == 0
    assert notifications.unread() == 1


def test_tag_excludes_string_not_char_split(tmp_path, monkeypatch):
    f = tmp_path / "tag_excludes.json"
    f.write_text(json.dumps({"dan": "foo", "kona": 42,
                             "safe": ["ok", 7, "a,b", "rating:safe"]}),
                 encoding="utf-8")
    monkeypatch.setattr(tag_excludes, "EXCLUDES_FILE", str(f))
    assert tag_excludes.get("dan") == ["foo"]
    assert tag_excludes.get("kona") == []
    assert tag_excludes.get("safe") == ["ok"]


def test_tag_excludes_save_rejects_injection(tmp_path, monkeypatch):
    monkeypatch.setattr(tag_excludes, "EXCLUDES_FILE",
                        str(tmp_path / "tag_excludes.json"))
    tags, err = tag_excludes.save("zero", ["a,b"])
    assert tags is None and "," in err
    tags, err = tag_excludes.save("dan", ["rating:safe"])
    assert tags is None and ":" in err
    tags, err = tag_excludes.save("dan", ["fine_tag"])
    assert tags == ["fine_tag"] and err == ""


@pytest.mark.parametrize("raw,secret", [
    ('{"password": "hunter2", "user": "x"}', "hunter2"),
    ("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
    ("Cookie: session=abc123; theme=dark", "abc123"),
    ("Set-Cookie: sid=xyz789; HttpOnly", "xyz789"),
    ("https://user:p@ss@host.example/x", "p@ss"),
    ("login password=hunter2 next", "hunter2"),
    ('{"api_key": "key12345"}', "key12345"),
])
def test_privacy_corpus(raw, secret):
    assert secret not in privacy.redact(raw)
