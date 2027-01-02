"""Cycle 46: notifications legacy-migration/ingest/mark_read hardening,
folder_policy symlink-preserving merge + missing-table retitle."""
import json
import os
import sqlite3

import pytest

from core import folder_policy, notifications


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(notifications, "NOTIF_FILE", str(tmp_path / "n.json"))
    monkeypatch.setattr(notifications, "LEGACY_PIXIV_FILE", str(tmp_path / "legacy.json"))
    monkeypatch.setattr(notifications, "_migration_done", False)
    monkeypatch.setattr(notifications, "_cache", {"key": None, "raw": None})
    return tmp_path


def test_legacy_migration_normalizes_metadata_and_seen(store):
    (store / "legacy.json").write_text(json.dumps({
        "items": [{"work_id": 1, "metadata": "junk"}, {"work_id": 2}],
        "seen": [3, "3", None, "", {"x": 1}],
    }))
    items = notifications.items("pixiv")
    assert [i["external_id"] for i in items] == ["1", "2"]
    assert all(isinstance(i["metadata"], dict) for i in items)
    assert notifications.seen_keys("pixiv") == ["pixiv::3"]  # deduped, junk dropped
    # drop_downloaded must not crash on migrated metadata
    assert notifications.drop_downloaded("pixiv", filename="1.jpg") == 0


def test_legacy_migration_eviction_lands_in_seen(store, monkeypatch):
    monkeypatch.setattr(notifications, "MAX_ITEMS", 1)
    (store / "legacy.json").write_text(json.dumps({
        "items": [{"work_id": 1}, {"work_id": 2}], "seen": []}))
    assert len(notifications.items("pixiv")) == 1
    assert "pixiv::2" in notifications.seen_keys("pixiv")


def test_ingest_skips_non_dict_entries(store):
    fresh = notifications.ingest("gelbooru", [None, "x", {"external_id": "g1"}])
    assert [e["external_id"] for e in fresh] == ["g1"]
    assert notifications.ingest("gelbooru", None) == []


def test_mark_read_bare_string_key(store):
    notifications.ingest("pixiv", [{"external_id": "12345"}, {"external_id": "67890"}])
    assert notifications.mark_read("pixiv", "12345") == 1
    assert notifications.mark_read("pixiv", "pixiv::67890") == 0


def test_known_excludes_missing_ids(store):
    notifications.ingest("pixiv", [{"external_id": "1"}])
    assert notifications.known("pixiv") == {"1"}


def test_merge_dir_preserves_symlinked_subdir(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir(); dst.mkdir()
    os.symlink(outside, src / "linkdir")
    (src / "a.txt").write_text("a")
    (dst / "a.txt").write_text("old")
    folder_policy._merge_dir(str(src), str(dst))
    assert os.path.islink(dst / "linkdir")
    assert (dst / "linkdir" / "keep.txt").read_text() == "keep"
    assert (outside / "keep.txt").read_text() == "keep"  # target untouched
    assert (dst / "a.txt").read_text() == "old"          # never overwritten
    assert (dst / "a (2).txt").read_text() == "a"
    assert not src.exists()


def test_unique_path_sees_dangling_symlink(tmp_path):
    os.symlink(tmp_path / "gone", tmp_path / "x.txt")
    assert folder_policy._unique_path(str(tmp_path / "x.txt")).endswith("x (2).txt")


def test_retitle_paths_missing_table_is_not_fatal(tmp_path, monkeypatch):
    db = tmp_path / "g.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE gallery (filepath TEXT)")
    con.commit(); con.close()  # no image_history table
    monkeypatch.setattr(folder_policy, "GALLERY_DB_FILE", str(db))
    assert folder_policy._retitle_paths(str(tmp_path), lambda n: n) == (0, 0)


def test_failed_save_leaves_no_phantom_cache(store, monkeypatch):
    """A _save failure must not leave the in-place mutation in the cache:
    the watcher would dedup against an item that never reached disk."""
    notifications.ingest("pixiv", [{"external_id": "1"}])
    real_save = notifications.DatabaseManager.save_json
    failing = {"on": True}

    def flaky_save(path, data):
        if failing["on"]:
            raise OSError("disk full")
        return real_save(path, data)

    monkeypatch.setattr(notifications.DatabaseManager, "save_json", flaky_save)
    with pytest.raises(OSError):
        notifications.ingest("pixiv", [{"external_id": "2"}])
    failing["on"] = False
    # phantom item is gone, and re-ingesting it is not deduped away
    assert [i["external_id"] for i in notifications.items("pixiv")] == ["1"]
    fresh = notifications.ingest("pixiv", [{"external_id": "2"}])
    assert [e["external_id"] for e in fresh] == ["2"]


def test_failed_legacy_migration_retries_on_next_access(store, monkeypatch):
    (store / "legacy.json").write_text(json.dumps({
        "items": [{"work_id": 7}], "seen": []}))
    real_save = notifications.DatabaseManager.save_json
    failing = {"on": True}

    def flaky_save(path, data):
        if failing["on"]:
            raise OSError("disk full")
        return real_save(path, data)

    monkeypatch.setattr(notifications.DatabaseManager, "save_json", flaky_save)
    with pytest.raises(OSError):
        notifications.items("pixiv")
    assert notifications._migration_done is False
    assert (store / "legacy.json").exists()
    failing["on"] = False
    assert [i["external_id"] for i in notifications.items("pixiv")] == ["7"]
    assert notifications._migration_done is True
    assert not (store / "legacy.json").exists()


def test_merge_dir_nested_symlink_target_not_adopted(tmp_path):
    """dst/sub/deep is a symlink to a dir outside the root: merging it
    must suffix, never move files through the link."""
    outside = tmp_path / "outside"
    outside.mkdir()
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "sub" / "deep").mkdir(parents=True)
    dst.mkdir()
    (src / "sub" / "a.txt").write_text("a")
    (src / "sub" / "deep" / "b.txt").write_text("b")
    (dst / "sub").mkdir()
    os.symlink(outside, dst / "sub" / "deep")
    moved, kept, failed, _deduped, _moves = folder_policy._merge_dir(
        str(src), str(dst))
    assert (moved, failed) == (2, 0)
    assert kept >= 1
    assert list(outside.iterdir()) == []          # nothing escaped the root
    assert os.path.islink(dst / "sub" / "deep")   # link itself untouched
    assert (dst / "sub" / "a.txt").read_text() == "a"
    assert (dst / "sub" / "deep (2)" / "b.txt").read_text() == "b"
    assert not src.exists()
