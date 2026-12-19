"""Resource-bound fixes: cache pruning, timestamp eviction, tag debounce, close APIs."""
import os
import time

import pytest

import Rems_Dl
from core import database
from core.database import DatabaseManager


def test_prune_cache_dir_removes_oldest_until_under_cap(tmp_path):
    now = time.time()
    for i in range(3):
        path = tmp_path / f"f{i}.bin"
        path.write_bytes(b"x" * 60)
        os.utime(path, (now - 100 + i, now - 100 + i))
    removed = Rems_Dl._prune_cache_dir(str(tmp_path), 100)
    assert removed == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == ["f2.bin"]


def test_timestamp_cache_evicts_one_not_all(monkeypatch):
    cache = {}
    monkeypatch.setattr(Rems_Dl, "_TS_CACHE", cache)
    for i in range(20000):
        cache[(f"p{i}", "")] = 1.0
    ts = Rems_Dl._image_timestamp({"filepath": "new", "downloaded_at": ""})
    assert ts == 0
    assert len(cache) == 20000
    assert ("p0", "") not in cache
    assert ("new", "") in cache


def test_learned_tags_write_is_batched_and_flushed(tmp_path, monkeypatch):
    target = str(tmp_path / "learned.json")
    monkeypatch.setattr(database, "LEARNED_TAGS_FILE", target)
    monkeypatch.setattr(database, "_learned_cache", None)
    monkeypatch.setattr(database, "_learned_dirty", False)
    monkeypatch.setattr(database, "_learned_timer", None)
    try:
        DatabaseManager.add_learned_tags("danbooru", ["rem", "blue_eyes"])
        assert not os.path.exists(target)
        assert DatabaseManager.load_learned_tags()["danbooru"] == ["blue_eyes", "rem"]
        DatabaseManager.flush_learned_tags()
        assert os.path.exists(target)
        assert "blue_eyes" in open(target, encoding="utf-8").read()
        assert database._learned_dirty is False
    finally:
        if database._learned_timer is not None:
            database._learned_timer.cancel()
            database._learned_timer = None


def test_gallery_store_close_releases_singleton(tmp_path):
    from core import gallery_store
    gallery_store.use_store_path(str(tmp_path / "gallery.db"))
    try:
        assert gallery_store.get_store() is not None
        gallery_store.close_store()
        assert gallery_store._store is None
    finally:
        gallery_store.use_store_path(None)


def test_dedup_store_close_releases_singleton(tmp_path, monkeypatch):
    from core import dedup_store
    monkeypatch.setattr(dedup_store, "DEDUP_DB_FILE", str(tmp_path / "dedup.sqlite3"))
    monkeypatch.setattr(dedup_store, "_store_instance", None)
    try:
        assert dedup_store.get_store() is not None
        dedup_store.close_store()
        assert dedup_store._store_instance is None
    finally:
        dedup_store.close_store()
