"""Thumb/pixel/folder-watch race fixes: publish-vs-evict generation
stamps, stale-reader deletion, prune vs in-flight tmps and touched
entries, pixel stampede/pair atomicity, watcher restart."""
import json
import os
import threading
import time

import pytest
from PIL import Image

import Rems_Dl
from core import display_thumb
from core.folder_watch import FolderWatcher


@pytest.fixture()
def thumb_env(tmp_path, monkeypatch):
    cache = tmp_path / "thumbs"
    cache.mkdir()
    display = tmp_path / "display"
    display.mkdir()
    preview = tmp_path / "preview"
    preview.mkdir()
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr(Rems_Dl, "THUMB_CACHE", str(cache))
    monkeypatch.setattr(Rems_Dl, "DISPLAY_CACHE_DIR", str(display))
    monkeypatch.setattr(Rems_Dl, "PREVIEW_CACHE_DIR", str(preview))
    src = tmp_path / "photo.png"
    Image.new("RGB", (64, 64), (255, 0, 0)).save(src)
    return tmp_path, cache, src


def _stub_generate(monkeypatch, side_effects):
    """_generate_thumb_bytes returning OLD, then NEW; side_effects[i]
    runs during call i (the mid-generation race window)."""
    calls = []

    def generate(full, px=display_thumb.THUMB_PX):
        idx = len(calls)
        calls.append(px)
        if idx < len(side_effects) and side_effects[idx]:
            side_effects[idx]()
        return (b"OLD" if idx == 0 else b"NEW"), ".jpg", "image/jpeg"

    monkeypatch.setattr(display_thumb, "_generate_thumb_bytes", generate)
    return calls


def test_thumb_publish_discarded_when_source_replaced(thumb_env, monkeypatch):
    _root, _cache, src = thumb_env

    def replace_source():
        Image.new("RGB", (32, 48), (0, 0, 255)).save(src)

    calls = _stub_generate(monkeypatch, [replace_source])
    path, _mime = display_thumb._cached_thumb(str(src))
    assert len(calls) == 2  # old pixels discarded, regenerated
    with open(path, "rb") as fh:
        assert fh.read() == b"NEW"
    # Hint carries the current source version, never the replaced one
    # stamped onto old pixels (that made the stale thumb trusted forever).
    with open(display_thumb._thumb_cache_path(str(src), ".json"),
              encoding="utf-8") as fh:
        hint = json.load(fh)
    assert hint["version"] == display_thumb._thumb_source_version(str(src))


def test_thumb_publish_discarded_after_evict(thumb_env, monkeypatch):
    _root, _cache, src = thumb_env
    calls = _stub_generate(
        monkeypatch, [lambda: display_thumb._evict_caches(str(src))])
    path, _mime = display_thumb._cached_thumb(str(src))
    assert len(calls) == 2  # eviction not undone by the first publish
    with open(path, "rb") as fh:
        assert fh.read() == b"NEW"


def test_stale_reader_cannot_delete_fresh_thumb(thumb_env):
    _root, _cache, src = thumb_env
    thumb = display_thumb._thumb_cache_path(str(src), ".jpg")
    hint_path = display_thumb._thumb_cache_path(str(src), ".json")
    # Stale entry on disk.
    with open(thumb, "wb") as fh:
        fh.write(b"STALE")
    with open(hint_path, "w", encoding="utf-8") as fh:
        json.dump({"version": [1, 1, 1], "suffix": ".jpg"}, fh)

    result = []
    # Hold the per-path lock as a publisher would, start the reader
    # (it must wait instead of acting on the stale hint), land the
    # fresh thumb+hint, then let the reader decide.
    with display_thumb._thumb_path_lock(str(src)):
        reader = threading.Thread(
            target=lambda: result.append(
                display_thumb._thumb_want(str(src))))
        reader.start()
        time.sleep(0.1)
        assert reader.is_alive()  # serialized, not deleting unlocked
        with open(thumb, "wb") as fh:
            fh.write(b"FRESH")
        with open(hint_path, "w", encoding="utf-8") as fh:
            json.dump({"version": display_thumb._thumb_source_version(str(src)),
                       "suffix": ".jpg"}, fh)
    reader.join(timeout=10)
    assert result and result[0][0] == thumb
    with open(thumb, "rb") as fh:
        assert fh.read() == b"FRESH"
    assert os.path.isfile(hint_path)


def test_prune_skips_inflight_tmps(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    old = time.time() - 10000
    for name in ("a.tmp.png", "b.tmp.jpg", "c.json.tmp", "d.part"):
        p = cache / name
        p.write_bytes(b"x" * 1000)
        os.utime(p, (old, old))
    real = cache / "real.jpg"
    real.write_bytes(b"x" * 100)
    os.utime(real, (old, old))
    removed = display_thumb._prune_cache_dir(str(cache), 50)
    assert removed == 1
    assert not real.exists()
    for name in ("a.tmp.png", "b.tmp.jpg", "c.json.tmp", "d.part"):
        assert (cache / name).exists(), name


def test_prune_skips_entry_touched_since_scan(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    a = cache / "a.jpg"
    b = cache / "b.jpg"
    a.write_bytes(b"x" * 100)
    b.write_bytes(b"x" * 100)
    now = time.time()
    os.utime(a, (now - 2000, now - 2000))
    os.utime(b, (now - 1000, now - 1000))
    real_remove = os.remove
    touched = []

    def remove_and_touch(path):
        if os.path.basename(path) == "a.jpg" and not touched:
            touched.append(True)
            os.utime(b)  # served after the scan measured it as LRU
        return real_remove(path)

    monkeypatch.setattr(display_thumb.os, "remove", remove_and_touch)
    removed = display_thumb._prune_cache_dir(str(cache), 50)
    assert removed == 1
    assert not a.exists()
    assert b.exists()  # not deleted on the stale scan timestamp


def test_generation_stamps_bounded_but_inflight_kept():
    stamps = display_thumb._GenerationStamps()
    captured = stamps.begin("keep")
    stamps.invalidate("keep")
    for i in range(stamps._MAX + 100):
        stamps.invalidate(f"flood{i}")
    assert len(stamps._stamps) <= stamps._MAX
    with stamps.guard:
        assert stamps.current_locked("keep") != captured
    stamps.end("keep")


def _pixel_info(src):
    return {"path": str(src), "ext": ".png", "gainmap": False,
            "profile": None, "hdr": False, "natural": (2, 1)}


def _stub_pixel_via(monkeypatch, on_generate=None):
    calls = []

    def via(info, cache_base, long_edge):
        calls.append(cache_base)
        if on_generate:
            on_generate()
        time.sleep(0.05)  # widen the stampede window
        tmp = f"{cache_base}.stub.tmp"
        with open(tmp, "wb") as fh:
            fh.write(b"x" * 16)
        meta = {"width": 2, "height": 1, "natural_width": 2,
                "natural_height": 1, "format": "p3-f16",
                "hdr": False, "wide": True, "deep": True}
        return tmp, meta

    monkeypatch.setattr(display_thumb, "_pixel_classify",
                        lambda full: _pixel_info(full))
    monkeypatch.setattr(display_thumb, "_pixel_via_ffmpeg", via)
    return calls


def test_pixel_buffer_coalesces_and_pair_consistent(thumb_env, monkeypatch):
    _root, _cache, src = thumb_env
    calls = _stub_pixel_via(monkeypatch)
    results = []
    threads = [threading.Thread(
        target=lambda: results.append(
            display_thumb.make_pixel_buffer(str(src), 0)))
        for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert len(calls) == 1, f"pixel decode stampeded: {calls}"
    assert len(results) == 6 and all(r == results[0] for r in results)
    path, meta = results[0]
    assert os.path.getsize(path) == meta["width"] * meta["height"] * 8
    with open(path[:-len(".f16")] + ".json", encoding="utf-8") as fh:
        assert json.load(fh) == meta


def test_pixel_publish_discarded_after_evict(thumb_env, monkeypatch):
    _root, _cache, src = thumb_env
    evict_once = [True]

    def maybe_evict():
        if evict_once[0]:
            evict_once[0] = False
            display_thumb._evict_caches(str(src))

    _stub_pixel_via(monkeypatch, on_generate=maybe_evict)
    assert display_thumb.make_pixel_buffer(str(src), 0) is None
    base = display_thumb._pixel_cache_path(str(src), 0)
    assert not os.path.exists(base + ".f16")
    assert not os.path.exists(base + ".json")
    # Next request is a fresh generation and publishes the pair.
    made = display_thumb.make_pixel_buffer(str(src), 0)
    assert made is not None and os.path.isfile(made[0])


def test_dedup_hook_regenerates_stale_thumb(thumb_env, monkeypatch):
    _root, _cache, src = thumb_env
    thumb = display_thumb._thumb_cache_path(str(src), ".jpg")
    with open(thumb, "wb") as fh:
        fh.write(b"STALE")
    with open(display_thumb._thumb_cache_path(str(src), ".json"),
              "w", encoding="utf-8") as fh:
        json.dump({"version": [1, 1, 1], "suffix": ".jpg"}, fh)
    calls = _stub_generate(monkeypatch, [])
    display_thumb._dedup_shared_decode_thumb(str(src), None)
    with open(thumb, "rb") as fh:
        assert fh.read() == b"OLD"  # first stub generation, not STALE
    assert len(calls) == 1
    # Fresh now: the hook is a no-op, no second generation.
    display_thumb._dedup_shared_decode_thumb(str(src), None)
    assert len(calls) == 1


def test_hdr_meta_cache_bounded(thumb_env, monkeypatch):
    _root, _cache, src = thumb_env
    monkeypatch.setattr(display_thumb, "_probe_cache", {})
    monkeypatch.setattr(display_thumb, "_hdr_meta_cache",
                        {("fake", i, i): {} for i in range(
                            display_thumb._ALPHA_HINT_MAX)})

    class Out:
        stdout = "width=2\nheight=2\npix_fmt=rgb24\nmax_luminance=1000/1\n"
        returncode = 0

    monkeypatch.setattr(display_thumb.media_sandbox, "run_media",
                        lambda *a, **k: Out())
    assert display_thumb._probe_hdr_meta(str(src)) == {
        "mastering_peak_nits": 1000}
    assert len(display_thumb._hdr_meta_cache) <= display_thumb._ALPHA_HINT_MAX


def _wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_folder_watcher_restart_and_double_start(tmp_path):
    events = []
    watcher = FolderWatcher(tmp_path, lambda e, root: events.append(e),
                            interval=0.05, extensions={".jpg"},
                            debounce_ms=0)
    watcher.start()
    first = watcher._thread
    watcher.start()  # idempotent while running: no second poller
    assert watcher._thread is first
    assert _wait_for(lambda: watcher._snap is not None)
    watcher.stop()
    watcher.stop()  # idempotent
    assert not first.is_alive()

    watcher.start()  # restart: _stop must not stay set
    second = watcher._thread
    assert second is not first and second.is_alive()
    assert _wait_for(lambda: watcher._snap is not None)
    (tmp_path / "new.jpg").write_bytes(b"1234")
    assert _wait_for(lambda: bool(events))
    assert events[-1]["added"] == ["new.jpg"]
    watcher.stop()
    assert not second.is_alive()


def test_folder_watcher_start_waits_for_stopping_thread(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    watcher = FolderWatcher(
        tmp_path,
        lambda e, root: (entered.set(), release.wait(timeout=10)),
        interval=0.05, extensions={".jpg"}, debounce_ms=0)
    watcher.start()
    old = watcher._thread
    assert _wait_for(lambda: watcher._snap is not None)
    (tmp_path / "a.jpg").write_bytes(b"1234")
    assert entered.wait(timeout=5)
    watcher.stop()  # join times out: callback still blocked
    assert old.is_alive() and watcher._thread is old

    started = threading.Thread(target=watcher.start)
    started.start()
    time.sleep(0.2)
    # Start waits for the old thread instead of double-polling.
    assert started.is_alive() and watcher._thread is old
    release.set()
    started.join(timeout=5)
    assert not started.is_alive()
    assert watcher._thread is not old and not old.is_alive()
    watcher.stop()
