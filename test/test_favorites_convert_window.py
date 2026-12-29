"""Cycle 11 contract tests.

1. Favorites: action=add/remove must be idempotent (retry/double-submit
   safe). The handler lives in Rems_Dl.py (Hanekawa's side); the
   idempotent primitive lives in core.database.DatabaseManager.set_favorite
   (our side) and is pinned here. Handler proposal is in the cycle report.
2. Convert window: a second finish_report for a site with conversions
   still held must not drop the first window's worker_finished payload.
"""
import threading
import time

import pytest

from core import shared
from core.database import DatabaseManager


@pytest.fixture
def fav_store(monkeypatch):
    store = {"favs": []}
    monkeypatch.setattr(DatabaseManager, "load_favorites",
                        staticmethod(lambda: list(store["favs"])))
    monkeypatch.setattr(DatabaseManager, "save_favorites",
                        staticmethod(lambda data: store.__setitem__("favs", list(data))))
    return store


def test_set_favorite_add_is_idempotent(fav_store):
    DatabaseManager.set_favorite("danbooru", "cat", True)
    favs = DatabaseManager.set_favorite("danbooru", "cat", True)  # retry
    assert favs == [{"site": "danbooru", "tag": "cat"}]


def test_set_favorite_remove_is_idempotent(fav_store):
    DatabaseManager.set_favorite("danbooru", "cat", True)
    DatabaseManager.set_favorite("danbooru", "cat", False)
    favs = DatabaseManager.set_favorite("danbooru", "cat", False)  # retry
    assert favs == []


def test_set_favorite_remove_absent_is_noop(fav_store):
    assert DatabaseManager.set_favorite("danbooru", "cat", False) == []


def test_toggle_favorite_legacy_unchanged(fav_store):
    DatabaseManager.toggle_favorite("danbooru", "cat")
    assert DatabaseManager.toggle_favorite("danbooru", "cat") == []


def test_convert_window_overwrite_preserves_worker_finished(monkeypatch):
    emitted = []
    monkeypatch.setattr(shared, "socketio_emit",
                        lambda event, data=None: emitted.append((event, data)))
    site = "cycle11site"
    with shared._PUBLISH_HOLD_LOCK:
        shared._PENDING_PUBLISH["/tmp/a.jxl"] = {"site": site}
        shared._PENDING_PUBLISH["/tmp/b.jxl"] = {"site": site}
        shared._CONVERT_STATE.pop(site, None)
    logs = []
    try:
        p1 = shared.finish_report(site, 1, 0, 0, False, logs.append)
        assert p1["converting"] is True
        # second window while first still held: must merge, not drop
        p2 = shared.finish_report(site, 1, 0, 0, False, logs.append)
        assert p2["converting"] is True
        with shared._PUBLISH_HOLD_LOCK:
            st = shared._CONVERT_STATE[site]
            assert st["total"] == 2
            assert st["payload"]["downloaded"] == 2
            assert st["payload"]["jobs"] == 2
            shared._PENDING_PUBLISH.pop("/tmp/a.jxl", None)
            shared._PENDING_PUBLISH.pop("/tmp/b.jxl", None)
        deadline = time.time() + 5
        while time.time() < deadline:
            if any(e == "worker_finished" for e, _ in emitted):
                break
            time.sleep(0.05)
        finished = [d for e, d in emitted if e == "worker_finished"]
        assert len(finished) == 1
        assert finished[0]["downloaded"] == 2
    finally:
        with shared._PUBLISH_HOLD_LOCK:
            shared._PENDING_PUBLISH.pop("/tmp/a.jxl", None)
            shared._PENDING_PUBLISH.pop("/tmp/b.jxl", None)
            shared._CONVERT_STATE.pop(site, None)
        shared.reset_batch(site)
