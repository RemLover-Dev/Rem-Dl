"""Cycle 40: media_worker caps/atomic outputs, preview_cache validation."""
import os

import pytest

from core import media_worker, preview_cache

FTYP = (b"\x00\x00\x00\x14ftypmp42" + b"\x00" * 8 + b"\x00\x00\x00\x08mdat" + b"\x00\x00\x00\x08moov")


def test_validate_size_rejects_huge_and_nonpositive():
    assert media_worker._validate_size((100, 50)) == (100, 50)
    for bad in [(0, 10), (-5, -5), (20000, 20000), (None, 10), "x"]:
        with pytest.raises(ValueError):
            media_worker._validate_size(bad)


class _FakeImage:
    def __init__(self, fail=False):
        self.fail = fail

    def save(self, path, **kwargs):
        with open(path, "wb") as fh:
            fh.write(b"partial" if self.fail else b"complete")
        if self.fail:
            raise OSError("disk full")


def test_save_atomic_replaces_and_cleans_tmp(tmp_path):
    out = tmp_path / "thumb.jpg"
    out.write_bytes(b"old")
    media_worker._save_atomic(_FakeImage(), str(out), format="JPEG")
    assert out.read_bytes() == b"complete"
    assert [p.name for p in tmp_path.iterdir()] == ["thumb.jpg"]


def test_save_atomic_failure_keeps_old_file(tmp_path):
    out = tmp_path / "thumb.jpg"
    out.write_bytes(b"old")
    with pytest.raises(OSError):
        media_worker._save_atomic(_FakeImage(fail=True), str(out), format="JPEG")
    assert out.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["thumb.jpg"]


def _plant(src, cache, data):
    cache.mkdir(exist_ok=True)
    dst = preview_cache._cache_path(str(src), str(cache))
    with open(dst, "wb") as fh:
        fh.write(data)
    return dst


def test_ready_for_rejects_zero_byte_and_planted_cache(tmp_path):
    src = tmp_path / "v.mp4"
    src.write_bytes(b"v")
    cache = tmp_path / "cache"
    for data in (b"", b"x" * 64, b"\x00" * 64):
        dst = _plant(src, cache, data)
        assert preview_cache.ready_for(str(src), str(cache)) is None
        assert not os.path.exists(dst)  # dropped, not served/touched forever


def test_ready_for_serves_plausible_mp4(tmp_path):
    src = tmp_path / "v.mp4"
    src.write_bytes(b"v")
    cache = tmp_path / "cache"
    dst = _plant(src, cache, FTYP)
    assert preview_cache.ready_for(str(src), str(cache)) == dst


def test_evict_clears_fallback_and_no_audio_state(tmp_path):
    src = tmp_path / "v.mp4"
    src.write_bytes(b"v")
    cache = tmp_path / "cache"
    key = preview_cache._key(str(src))
    preview_cache._original_fallback[key] = True
    preview_cache._no_audio[key] = True
    try:
        assert preview_cache.ready_for(str(src), str(cache)) == str(src)
        assert preview_cache.evict(str(src), str(cache)) is True
        assert key not in preview_cache._original_fallback
        assert key not in preview_cache._no_audio
        assert preview_cache.ready_for(str(src), str(cache)) is None
        assert preview_cache.evict(str(src), str(cache)) is False
    finally:
        preview_cache._original_fallback.pop(key, None)
        preview_cache._no_audio.pop(key, None)


def test_prune_rejects_negative_and_nan_days(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    keep = cache / "keep.mp4"
    keep.write_bytes(FTYP)
    for days in (-1, float("nan"), True, "30"):
        assert preview_cache.prune_older_than(str(cache), days=days) == 0
        assert keep.exists()
