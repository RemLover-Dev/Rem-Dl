"""Rem cycle 28 takeover: watcher scheduler persist-failure backoff
and junk-row guards, adapted to current code."""
import time

import pytest

from core import watchers


@pytest.fixture(autouse=True)
def _clean_backoff():
    watchers._FAIL_BACKOFF.clear()
    yield
    watchers._FAIL_BACKOFF.clear()


def _watcher(**over):
    w = {"watcher_id": "w1", "source": "danbooru", "enabled": True,
         "interval_minutes": 5, "last_checked_at": 0.0, "tags": ["x"],
         "ratings": [], "initialized": True,
         "last_seen_post_id": "10", "scan_pid": 0}
    w.update(over)
    return w


def test_check_watcher_never_raises_on_bad_record():
    for bad in (None, "x", {}, {"watcher_id": 123}, {"watcher_id": ""},
                {"watcher_id": ["unhashable"]}):
        assert watchers.check_watcher(bad)["error"]


def test_due_at_survives_junk_rows():
    now = time.time()
    for junk in ({"last_checked_at": "x", "interval_minutes": None},
                 {"last_checked_at": float("inf"),
                  "interval_minutes": float("nan")},
                 {"last_checked_at": -5, "interval_minutes": 10 ** 9},
                 "not-a-dict"):
        due = watchers._due_at(junk)
        assert due == due and abs(due) != float("inf")
    # interval clamped to a day at most
    assert watchers._due_at(
        {"last_checked_at": now, "interval_minutes": 10 ** 9}) <= now + 86400


def test_persist_failure_backs_off_instead_of_hammering(monkeypatch):
    w = _watcher()
    monkeypatch.setattr(watchers, "list_watchers", lambda source=None: [w])

    def boom(*a, **k):
        raise OSError("disk full")

    # adapter fetch fails AND the error persist fails: the unmoved
    # last_checked_at must not leave the watcher due every tick
    monkeypatch.setattr(watchers, "_set_runtime", boom)
    monkeypatch.setattr(watchers, "_source",
                        lambda src: (_ for _ in ()).throw(RuntimeError("net")))
    res = watchers.check_watcher(w)
    assert res["error"]
    assert watchers._idle_due() == []
    assert watchers._due_at(w) > time.time() + 60


def test_success_clears_backoff(monkeypatch):
    w = _watcher()
    watchers._FAIL_BACKOFF["w1"] = time.time() + 600
    monkeypatch.setattr(watchers, "_check_watcher",
                        lambda w: {"new": 0, "error": ""})
    assert watchers.check_watcher(w) == {"new": 0, "error": ""}
    assert "w1" not in watchers._FAIL_BACKOFF


def test_submit_releases_claim_without_pool(monkeypatch):
    monkeypatch.setattr(watchers, "_POOL", None)
    assert watchers._submit(_watcher()) is False
    assert not watchers._in_flight("w1")


def test_submit_releases_claim_on_pool_failure(monkeypatch):
    class BadPool:
        def submit(self, fn):
            raise RuntimeError("pool dead")

    monkeypatch.setattr(watchers, "_POOL", BadPool())
    assert watchers._submit(_watcher()) is False
    assert not watchers._in_flight("w1")


def test_load_drops_non_string_ids_and_clamps_future(monkeypatch):
    future = time.time() + 10 * 86400
    raw = {"watchers": [
        {"watcher_id": ["x"], "enabled": True},
        {"watcher_id": 7, "enabled": True},
        {"watcher_id": "ok", "enabled": True,
         "last_checked_at": future, "baseline_at": future,
         "interval_minutes": 5},
    ]}
    monkeypatch.setattr(watchers.DatabaseManager, "load_json",
                        staticmethod(lambda path: raw))
    loaded = watchers._load()["watchers"]
    assert [w["watcher_id"] for w in loaded] == ["ok"]
    # future last_checked clamps to due-now, not to a moving "now"
    assert watchers._due_at(loaded[0]) <= time.time() + 1
    assert loaded[0]["baseline_at"] is None


def test_start_scheduler_failure_does_not_wedge(monkeypatch):
    monkeypatch.setitem(watchers._STATE, "running", False)

    class BadThread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("no threads")

    monkeypatch.setattr(watchers.threading, "Thread", BadThread)
    with pytest.raises(RuntimeError):
        watchers.start_scheduler(lambda msg: None)
    assert watchers._STATE["running"] is False
    assert watchers._POOL is None


def test_healthy_capped_check_clears_backoff(monkeypatch):
    # capped/re-baselined checks persisted fine; their informational
    # error must not leave an old persist-failure backoff parked
    w = _watcher()
    watchers._FAIL_BACKOFF["w1"] = time.time() + 600
    monkeypatch.setattr(
        watchers, "_check_watcher",
        lambda w: {"new": 3, "error": "Too many new posts", "healthy": True})
    assert watchers.check_watcher(w)["healthy"] is True
    assert "w1" not in watchers._FAIL_BACKOFF


def test_unhealthy_error_keeps_backoff(monkeypatch):
    w = _watcher()
    watchers._FAIL_BACKOFF["w1"] = time.time() + 600
    monkeypatch.setattr(watchers, "_check_watcher",
                        lambda w: {"new": 0, "error": "HTTP 500"})
    watchers.check_watcher(w)
    assert "w1" in watchers._FAIL_BACKOFF
