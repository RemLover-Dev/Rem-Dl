"""Deterministic race regressions for core/shared.py + workers lane.

Each test pins one audit finding: cancellation orphaning to_thread
writers, history lost updates, publish identity by filepath only,
fixed .meta tmp, .part resume trusting foreign bytes, blocking DNS
on the event loop, shared sync-session concurrency, relocate
overwrite, sankaku claim / X stitch on the loop, pixiv ugoira
exists->replace.
"""
import asyncio
import json
import os
import threading
import time

import pytest

from core import shared
from core.shared import BaseDownloader


@pytest.fixture(autouse=True)
def _clean_publish():
    with shared._PUBLISH_HOLD_LOCK:
        shared._PENDING_PUBLISH.clear()
        shared._PENDING_OVERFLOW.clear()
        shared._PUBLISHING.clear()
        shared._LAST_PUBLISHED_GEN.clear()
    yield
    with shared._PUBLISH_HOLD_LOCK:
        shared._PENDING_PUBLISH.clear()
        shared._PENDING_OVERFLOW.clear()
        shared._PUBLISHING.clear()
        shared._LAST_PUBLISHED_GEN.clear()


def _downloader(tmp_path, monkeypatch, name="race_worker"):
    monkeypatch.setattr(shared, "MASTER_FOLDER", str(tmp_path))
    return BaseDownloader(name, "RaceSite", 10,
                          {"anti_ban_pause": 0, "download_retries": 1})


# --- (1) cancellation must not orphan the writer thread ----------------

def test_await_thread_cancellation_waits_for_thread():
    started = threading.Event()
    release = threading.Event()
    order = []

    def writer():
        started.set()
        release.wait(5)
        order.append("thread-done")

    async def run():
        task = asyncio.create_task(shared.await_thread(writer))
        await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done()  # still shielding the thread
        order.append("cleanup-would-run")
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    # cleanup (after the await) can only run once the thread finished
    assert order == ["cleanup-would-run", "thread-done"] or \
        order[-1] == "thread-done"


def test_await_thread_result_and_exception_pass_through():
    async def run():
        assert await shared.await_thread(lambda: 41 + 1) == 42
        with pytest.raises(ValueError):
            await shared.await_thread(
                lambda: (_ for _ in ()).throw(ValueError("x")))
    asyncio.run(run())


# --- (2) history lost entries ------------------------------------------

def test_remember_filename_concurrent_no_lost_increments(tmp_path, monkeypatch):
    dl = _downloader(tmp_path, monkeypatch)
    barrier = threading.Barrier(8)

    def remember(n):
        barrier.wait(5)
        for i in range(25):
            dl._remember_filename(f"f{n}_{i}.jpg")

    threads = [threading.Thread(target=remember, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(dl.dl_history) == 200
    dl._flush_history()
    # history is an append journal now: names land in the .journal
    # sidecar (base folds in on compaction), load unions both
    assert shared.load_history(dl.site_root) == dl.dl_history


def test_save_history_stale_instance_cannot_erase_newer(tmp_path):
    root = str(tmp_path)
    shared.save_history(root, {"a.jpg", "b.jpg"})
    shared.save_history(root, {"c.jpg"})  # staler set, later save
    saved = json.loads(open(os.path.join(root, "download_history.json")).read())
    assert set(saved) == {"a.jpg", "b.jpg", "c.jpg"}
    # no fixed-name tmp left behind
    assert not os.path.exists(os.path.join(root, "download_history.json.tmp"))


# --- (3) publish identity: generation / overflow / retract -------------

def _spec(fp, site="s", gen=None):
    spec = {"filepath": fp, "rel_path": os.path.basename(fp),
            "filename": os.path.basename(fp), "site": site,
            "tags_list": [], "artists": [], "characters": [],
            "copyrights": [], "metadata_tags": [], "outfits": [],
            "groups": [], "hair": [], "eyes": [], "rating": None,
            "count_head": "", "top_tags": "", "tagd": "",
            "log": lambda m: None, "write_metadata": False, "held": 0.0}
    if gen is not None:
        spec["_gen"] = gen
    return spec


def test_pop_and_publish_expected_identity_never_pops_fresh_spec(tmp_path):
    fp = str(tmp_path / "a.jpg")
    (tmp_path / "a.jpg").write_bytes(b"x")
    stale, fresh = _spec(fp, gen=1), _spec(fp, gen=2)
    with shared._PUBLISH_HOLD_LOCK:
        shared._PENDING_PUBLISH[fp] = fresh  # stale was released+replaced
    assert shared._pop_and_publish(fp, expected=stale) is False
    assert shared._PENDING_PUBLISH[fp] is fresh


def test_pending_overflow_queues_second_spec_and_promotes(tmp_path):
    fp = str(tmp_path / "a.jpg")
    first, second = _spec(fp, gen=1), _spec(fp, gen=2)
    with shared._PUBLISH_HOLD_LOCK:
        shared._PENDING_PUBLISH[fp] = first
        shared._PENDING_OVERFLOW[fp] = [second]
    assert shared._pop_pending_publish(fp) is first
    assert shared._PENDING_PUBLISH[fp] is second  # promoted, not lost
    assert fp not in shared._PENDING_OVERFLOW


def test_publishing_marker_generation_keyed(tmp_path, monkeypatch):
    fp = str(tmp_path / "a.jpg")
    (tmp_path / "a.jpg").write_bytes(b"x")
    seen = []
    real_publish = shared._publish_spec

    def spy(spec):
        with shared._PUBLISH_HOLD_LOCK:
            seen.append(dict(shared._PUBLISHING.get(fp) or {}))
        real_publish(spec)

    monkeypatch.setattr(shared, "_publish_spec", spy)
    monkeypatch.setattr(shared, "send_tags", lambda *a, **k: None)
    monkeypatch.setattr(shared, "add_to_gallery", lambda *a, **k: None)
    with shared._PUBLISH_HOLD_LOCK:
        shared._PUBLISHING[fp] = {99: "other"}  # another gen in flight
        shared._PENDING_PUBLISH[fp] = _spec(fp, gen=3)
    assert shared._pop_and_publish(fp) is True
    assert seen[0] == {99: "other", 3: "s"}  # no clobber
    assert shared._PUBLISHING[fp] == {99: "other"}  # only own gen removed


def test_retract_skips_when_newer_generation_owns_path(tmp_path, monkeypatch):
    fp = str(tmp_path / "a.jpg")
    deleted = []
    monkeypatch.setattr(shared, "history_delete_hook", deleted.append)
    with shared._PUBLISH_HOLD_LOCK:
        shared._LAST_PUBLISHED_GEN[fp] = 5
    assert shared._retract_published("a.jpg", "a.jpg", gen=3,
                                     filepath=fp) is None
    assert deleted == []


# --- (4) .meta tmp / .part foreign bytes / sessions / relocate ---------

def test_meta_tmp_names_unique_per_writer(tmp_path):
    fp = str(tmp_path / "a.jpg")
    names = {shared._unique_meta_tmp(fp) for _ in range(50)}
    assert len(names) == 50
    assert fp + ".meta" not in names


def test_concurrent_metadata_writes_not_torn(tmp_path):
    p = tmp_path / "a.jpg"
    p.write_bytes(b"\xff\xd8\xff\xda" + b"\x00" * 64 + b"\xff\xd9")
    barrier = threading.Barrier(2)

    def write(tag):
        barrier.wait(5)
        for _ in range(20):
            shared.write_image_metadata(str(p), [tag], [], "danbooru")

    threads = [threading.Thread(target=write, args=(t,))
               for t in ("alpha", "beta")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    text = shared.read_image_metadata(str(p))
    assert text is not None
    assert ("tag:alpha" in text) != ("tag:beta" in text)


def test_part_sidecar_rejects_foreign_bytes(tmp_path):
    part = str(tmp_path / "a.jpg.part")
    with open(part, "wb") as f:
        f.write(b"foreign")
    # no sidecar (legacy/foreign): never trusted
    assert shared._read_part_sidecar(part, "https://x/a.jpg") is None
    shared._write_part_sidecar(part, "https://x/a.jpg?sig=secret", etag='"e1"')
    # raw signed URL never parked on disk
    assert b"secret" not in open(shared._part_sidecar(part), "rb").read()
    assert shared._read_part_sidecar(part, "https://x/other.jpg") is None
    got = shared._read_part_sidecar(part, "https://x/a.jpg?sig=secret")
    assert got["etag"] == '"e1"'
    shared._discard_part(part)
    assert not os.path.exists(part)
    assert not os.path.exists(shared._part_sidecar(part))


def test_pace_session_serializes_request_initiation(monkeypatch):
    monkeypatch.setenv("REQ_RATE_LIMIT", "0")
    active = []
    peak = [0]
    lock = threading.Lock()

    class FakeSession:
        def request(self, *a, **k):
            with lock:
                active.append(1)
                peak[0] = max(peak[0], len(active))
            time.sleep(0.02)
            with lock:
                active.pop()
            return "ok"

    session = shared.pace_session(FakeSession())
    threads = [threading.Thread(target=session.request) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert peak[0] == 1


def test_relocate_refuses_existing_destination(tmp_path, monkeypatch):
    monkeypatch.setattr(shared, "MASTER_FOLDER", str(tmp_path))
    old, new = tmp_path / "old.jpg", tmp_path / "new.jpg"
    old.write_bytes(b"old")
    new.write_bytes(b"keep-me")
    with pytest.raises(FileExistsError):
        shared.relocate_gallery_file(str(old), str(new))
    assert new.read_bytes() == b"keep-me"
    assert old.read_bytes() == b"old"


def test_pixiv_ugoira_publish_is_no_clobber():
    import inspect
    from workers import pixiv
    src = inspect.getsource(pixiv.PixivWorker._process_ugoira)
    assert "publish_no_clobber(tmp_gif, gif_path)" in src
    assert "os.replace(tmp_gif, gif_path)" not in src


# --- (5) blocking work off the event loop ------------------------------

def test_validated_session_get_validates_off_loop(monkeypatch):
    threads = []
    real_validate = shared.validate_public_url

    def spy(url, resolve=True):
        threads.append(threading.get_ident())
        return real_validate(url, resolve=False)

    monkeypatch.setattr(shared, "validate_public_url", spy)

    class Resp:
        status = 200
        headers = {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

    class Session:
        def get(self, url, headers=None, timeout=None, allow_redirects=False):
            return Resp()

    async def run():
        main_thread = threading.get_ident()
        async with shared.validated_session_get(
                Session(), "https://example.com/a.jpg") as resp:
            assert resp.status == 200
        assert threads and threads[0] != main_thread

    asyncio.run(run())


def test_sankaku_claim_and_x_stitch_off_loop():
    import inspect
    from workers import sankaku, x_twitter
    assert "await await_thread(\n                self._claim_source_md5" in \
        inspect.getsource(sankaku.SankakuWorker.enqueue_download)
    assert "await_thread(stitch_strips" in \
        inspect.getsource(x_twitter.XWorker._handle_tweet)
