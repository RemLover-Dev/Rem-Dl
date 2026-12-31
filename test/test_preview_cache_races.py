"""Cycle 42: preview_cache evict/prune vs in-flight generation races."""
import os
import time

from core import preview_cache

FTYP = b"\x00\x00\x00\x14ftypmp42" + b"\x00" * 8 + b"\x00\x00\x00\x08mdat" + b"\x00\x00\x00\x08moov"


def _stub_media(monkeypatch, on_ffmpeg):
    """_has_audio -> True; ffmpeg writes a plausible MP4 to its output arg."""
    def run_media(cmd, **kwargs):
        if cmd[0] == "ffprobe":
            class Out:
                stdout = '{"streams": [{"index": 1}]}'
            return Out()
        on_ffmpeg(cmd)
        with open(cmd[-1], "wb") as fh:
            fh.write(FTYP)
    monkeypatch.setattr(preview_cache.media_sandbox, "run_media", run_media)


def test_evict_during_remux_prevents_resurrection(tmp_path, monkeypatch):
    src = tmp_path / "v.mp4"
    src.write_bytes(b"v")
    cache = tmp_path / "cache"
    seen = {}

    def on_ffmpeg(cmd):
        seen["tmp"] = cmd[-1]
        # Source deleted / cache cleared while the remux is running.
        preview_cache.evict(str(src), str(cache))

    _stub_media(monkeypatch, on_ffmpeg)
    assert preview_cache.preview_path(str(src), str(cache)) == str(src)
    dst = preview_cache._cache_path(str(src), str(cache))
    assert not os.path.exists(dst)          # not resurrected
    assert not os.path.exists(seen["tmp"])  # tmp cleaned up
    # A later call is a fresh generation and publishes normally.
    _stub_media(monkeypatch, lambda cmd: None)
    assert preview_cache.preview_path(str(src), str(cache)) == dst
    assert os.path.exists(dst)


def test_failure_after_evict_does_not_repin_fallback(tmp_path, monkeypatch):
    src = tmp_path / "v.mp4"
    src.write_bytes(b"v")
    cache = tmp_path / "cache"
    key = preview_cache._key(str(src))

    def run_media(cmd, **kwargs):
        if cmd[0] == "ffprobe":
            class Out:
                stdout = '{"streams": [{"index": 1}]}'
            return Out()
        preview_cache.evict(str(src), str(cache))
        raise RuntimeError("ffmpeg died")

    monkeypatch.setattr(preview_cache.media_sandbox, "run_media", run_media)
    try:
        assert preview_cache.preview_path(str(src), str(cache)) == str(src)
        assert key not in preview_cache._original_fallback
    finally:
        preview_cache._original_fallback.pop(key, None)
        preview_cache._no_audio.pop(key, None)


def test_remux_tmp_is_not_prunable_and_muxer_is_explicit(tmp_path, monkeypatch):
    src = tmp_path / "v.mp4"
    src.write_bytes(b"v")
    cache = tmp_path / "cache"
    seen = {}

    def on_ffmpeg(cmd):
        seen["cmd"] = cmd
        # Even a zero-day prune mid-remux must not delete the tmp file.
        assert preview_cache.prune_older_than(str(cache), days=0) == 0
        assert os.path.exists(cmd[-1])

    _stub_media(monkeypatch, on_ffmpeg)
    dst = preview_cache.preview_path(str(src), str(cache))
    assert os.path.exists(dst)
    assert not seen["cmd"][-1].endswith(".mp4")
    assert seen["cmd"][-3:-1] == ["-f", "mp4"]


def test_prune_skips_path_locked_by_generation(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    cold = cache / "cold.mp4"
    cold.write_bytes(FTYP)
    old = time.time() - 40 * 86400
    os.utime(str(cold), (old, old))
    lock = preview_cache._lock(str(cold))
    lock.acquire()
    try:
        assert preview_cache.prune_older_than(str(cache), days=30) == 0
        assert cold.exists()
    finally:
        lock.release()
    assert preview_cache.prune_older_than(str(cache), days=30) == 1
    assert not cold.exists()


def test_prune_sweeps_aged_part_orphans(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    orphan = cache / ".preview-x.mp4.part"
    orphan.write_bytes(FTYP)
    old = time.time() - 40 * 86400
    os.utime(str(orphan), (old, old))
    fresh = cache / ".preview-y.mp4.part"
    fresh.write_bytes(FTYP)
    assert preview_cache.prune_older_than(str(cache), days=30) == 1
    assert not orphan.exists()
    assert fresh.exists()


def test_prune_part_tmp_locks_dst_key(tmp_path):
    """The .part tmp must contend with the generator's dst lock, not
    lock its own name (which nobody else holds)."""
    from core import preview_cache as pc
    cache = tmp_path / "cache"
    cache.mkdir()
    dst = cache / "abc.mp4"
    part = cache / "abc.mp4.123.456.part"
    part.write_bytes(FTYP)
    old = time.time() - 40 * 86400
    os.utime(str(part), (old, old))
    lock = pc._lock(str(dst))
    lock.acquire()
    try:
        assert pc.prune_older_than(str(cache), days=30) == 0
        assert part.exists()
    finally:
        lock.release()
    assert pc.prune_older_than(str(cache), days=30) == 1
    assert not part.exists()


def test_evict_stamps_bounded(tmp_path):
    from core import preview_cache as pc
    for i in range(4200):
        pc.evict(str(tmp_path / f"v{i}.mp4"), str(tmp_path),
                 stat_info=(1, 2))
    assert len(pc._evicted_at) <= pc._EVICTED_MAX


def test_evict_stamp_kept_while_generator_in_flight(tmp_path, monkeypatch):
    """Bounding must never drop an in-flight generator's stamp: evict
    during the remux, then flood the table past its bound — publish
    must still be discarded, not resurrect the deleted source."""
    from core import preview_cache as pc
    src = tmp_path / "v.mp4"
    src.write_bytes(b"v")
    cache = tmp_path / "cache"

    def on_ffmpeg(cmd):
        pc.evict(str(src), str(cache))
        for i in range(pc._EVICTED_MAX + 100):
            pc.evict(str(tmp_path / f"flood{i}.mp4"), str(cache),
                     stat_info=(1, 2))
        assert pc._cache_path(str(src), str(cache)) in pc._evicted_at

    _stub_media(monkeypatch, on_ffmpeg)
    assert pc.preview_path(str(src), str(cache)) == str(src)
    assert not os.path.exists(pc._cache_path(str(src), str(cache)))
