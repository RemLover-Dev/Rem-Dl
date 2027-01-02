"""Thread/claim safety for core.shared background loops and enqueue aborts.

Deep-read findings pinned here: the publish reaper was a single point of
silent death (one raising spec killed the sole daemon and the started flag
stayed True, so later UI cards never published); the dims backfill either
wedged on a transient store error or hot-looped re-probing the same rows
when set_dims_bulk kept failing; and enqueue_download leaked the source-md5
claim on queue-None / Stop aborts, blocking other workers until run end.
"""

import asyncio
import os
import time

import core.dedup_store
import core.shared as shared
from core.shared import BaseDownloader
from workers.sankaku import SankakuWorker
from workers.zerochan import ZerochanWorker

NET_CONFIG = {
    "anti_ban_pause": 0.0,
    "download_retries": 1,
    "use_proxy": False,
    "api_timeout": 5,
}


def _wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


# --- publish reaper -------------------------------------------------------

def test_reaper_bad_spec_does_not_block_good_spec(monkeypatch):
    attempts = []

    def fake_pop(filepath, converted_abs=None, expected=None):
        attempts.append(filepath)
        if filepath == "bad.jpg":
            raise RuntimeError("malformed spec")
        # like the real _pop_and_publish: a published spec leaves
        # the queue, so later scans do not re-attempt it (leaving
        # it queued made attempts grow past the expected list
        # between polls — the CI flake)
        shared._PENDING_PUBLISH.pop(filepath, None)
        return True

    monkeypatch.setattr(shared, "_pop_and_publish", fake_pop)
    shared._PENDING_PUBLISH["bad.jpg"] = {"site": "s", "grace_at": 0}
    shared._PENDING_PUBLISH["good.jpg"] = {"site": "s", "grace_at": 0}
    try:
        shared._start_publish_reaper()
        shared._PUBLISH_WAKE.set()

        assert _wait_for(lambda: attempts == ["bad.jpg", "good.jpg"])
        # the reaper survived the raising spec, and the bad spec
        # was dropped instead of retried every scan
        assert shared._publish_reaper_started is True
        assert "bad.jpg" not in shared._PENDING_PUBLISH
    finally:
        shared._PENDING_PUBLISH.clear()


def test_reaper_thread_start_failure_resets_flag(monkeypatch):
    class BoomThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("cannot start thread")

    monkeypatch.setattr(shared.threading, "Thread", BoomThread)
    monkeypatch.setattr(shared, "_publish_reaper_started", False)
    try:
        shared._start_publish_reaper()
    except RuntimeError:
        pass
    else:
        raise AssertionError("start failure should propagate")
    # flag reset, so a later start can retry instead of wedging forever
    assert shared._publish_reaper_started is False


# --- dims backfill --------------------------------------------------------

class _FailingStore:
    def __init__(self, fail_reads=False, fail_writes=False):
        self.fail_reads = fail_reads
        self.fail_writes = fail_writes
        self.reads = 0
        self.writes = 0

    def reset_dim_sentinels(self):
        pass

    def entries_missing_dims(self, limit):
        self.reads += 1
        if self.fail_reads:
            raise RuntimeError("store unavailable")
        return [("gid1", "x/a.png")]

    def set_dims_bulk(self, updates):
        self.writes += 1
        if self.fail_writes:
            raise RuntimeError("disk full")


def _run_backfill(monkeypatch, store):
    sleeps = []
    monkeypatch.setattr(shared, "_store", lambda: store)
    monkeypatch.setattr(shared, "probe_image_dims", lambda fp: (10, 10))
    _real_sleep = time.sleep
    def _fake_sleep(seconds):
        # shared.time is the stdlib module: _wait_for's 0.02 polls also land
        # here and busy-spin; only record backfill backoffs, really sleep polls
        if seconds >= 0.1:
            sleeps.append(seconds)
        else:
            _real_sleep(seconds)
    monkeypatch.setattr(shared.time, "sleep", _fake_sleep)
    monkeypatch.setattr(shared, "_dims_backfill_started", False)
    shared.start_dims_backfill()
    assert _wait_for(lambda: shared._dims_backfill_started is False)
    return sleeps


def test_backfill_store_read_failure_retries_bounded_and_resets(monkeypatch):
    store = _FailingStore(fail_reads=True)
    sleeps = _run_backfill(monkeypatch, store)
    # bounded retries with backoff, not a hot loop and not wedged
    assert store.reads == 5
    assert len(sleeps) == 4
    assert sleeps == sorted(sleeps)
    # flag reset: a later start runs again instead of no-op forever
    _run_backfill(monkeypatch, store)
    assert store.reads == 10


def test_backfill_write_failure_does_not_hot_loop(monkeypatch):
    store = _FailingStore(fail_writes=True)
    sleeps = _run_backfill(monkeypatch, store)
    # same rows are not re-probed forever: bounded attempts, then exit
    assert store.writes == 5
    assert store.reads == 5
    assert len(sleeps) == 4


# --- claim release on enqueue abort ---------------------------------------

def _worker(cls, tmp_path, monkeypatch, *args):
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    w = cls(*args, NET_CONFIG)
    w.log = lambda msg: None
    released = []

    def claim(filepath, *rest):
        w._src_claims.add(filepath)
        return True

    w._claim_source_md5 = claim
    w._release_source_claims = lambda filepaths=None: released.append(filepaths)
    return w, released


def test_base_enqueue_queue_none_releases_claim(tmp_path, monkeypatch):
    w, released = _worker(SankakuWorker, tmp_path, monkeypatch,
                          "rem", 10, "", [])
    w.download_queue = None
    filepath = os.path.join(str(tmp_path), "img.jpg")
    ok = asyncio.run(BaseDownloader.enqueue_download(
        w, "https://example.invalid/img.jpg", filepath, "img.jpg",
        ["tag_a"], source_md5="a" * 32))
    assert ok is False
    assert released == [(filepath,)]


def test_base_enqueue_stop_abort_releases_claim(tmp_path, monkeypatch):
    w, released = _worker(SankakuWorker, tmp_path, monkeypatch,
                          "rem", 10, "", [])
    w.download_queue = asyncio.Queue()
    w.stop_event.set()
    filepath = os.path.join(str(tmp_path), "img.jpg")
    ok = asyncio.run(BaseDownloader.enqueue_download(
        w, "https://example.invalid/img.jpg", filepath, "img.jpg",
        ["tag_a"], source_md5="a" * 32))
    assert ok is False
    assert released == [(filepath,)]


def test_zerochan_enqueue_queue_none_releases_claim(tmp_path, monkeypatch):
    w, released = _worker(ZerochanWorker, tmp_path, monkeypatch, "rem", 0)
    w.download_queue = None
    filepath = os.path.join(str(tmp_path), "img.jpg")
    ok = asyncio.run(w.enqueue_download(
        "https://example.invalid/img.jpg", filepath, "img.jpg",
        ["tag_a"], source_md5="b" * 32))
    assert ok is False
    assert released == [(filepath,)]


def test_zerochan_enqueue_stop_abort_releases_claim(tmp_path, monkeypatch):
    w, released = _worker(ZerochanWorker, tmp_path, monkeypatch, "rem", 0)
    w.download_queue = asyncio.Queue()
    w.stop_event.set()
    filepath = os.path.join(str(tmp_path), "img.jpg")
    ok = asyncio.run(w.enqueue_download(
        "https://example.invalid/img.jpg", filepath, "img.jpg",
        ["tag_a"], source_md5="b" * 32))
    assert ok is False
    assert released == [(filepath,)]


def test_release_source_claims_one_failure_does_not_abort_rest(monkeypatch):
    w = BaseDownloader.__new__(BaseDownloader)
    w._src_claims = {"bad.jpg", "good.jpg"}
    attempted = []

    class Store:
        def release_source_md5(self, fp):
            attempted.append(fp)
            if fp == "bad.jpg":
                raise RuntimeError("store hiccup")

    monkeypatch.setattr(core.dedup_store, "get_store", lambda: Store())
    w._release_source_claims()
    assert sorted(attempted) == ["bad.jpg", "good.jpg"]
    assert w._src_claims == set()


def test_release_source_claims_store_down_discards_requested(monkeypatch):
    w = BaseDownloader.__new__(BaseDownloader)
    w._src_claims = {"a.jpg", "b.jpg"}

    def boom():
        raise RuntimeError("store unavailable")

    monkeypatch.setattr(core.dedup_store, "get_store", boom)
    w._release_source_claims(("a.jpg",))
    assert w._src_claims == {"b.jpg"}
