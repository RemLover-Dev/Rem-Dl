"""JXL resource limits: pixel_hash bounds, restore dims, positive dims,
legacy fallback never zero-cost."""
import io
import subprocess

import pytest

from core.jxl import codec, highbit, resources


class _Proc:
    def __init__(self, data=b""):
        self.stdout = io.BytesIO(data)
        self._rc = None

    def poll(self):
        return self._rc

    def kill(self):
        self._rc = -9

    def wait(self, timeout=None):
        if self._rc is None:
            self._rc = 0
        return self._rc


def test_pixel_hash_passes_limits_and_discards_stderr(tmp_path, monkeypatch):
    src = tmp_path / "a.png"
    src.write_bytes(b"x")
    seen = {}

    def fake_popen(argv, **kwargs):
        seen.update(kwargs)
        return _Proc(b"\0" * 16)

    monkeypatch.setattr(highbit.media_sandbox, "popen_media", fake_popen)
    monkeypatch.setattr(highbit.shutil, "which", lambda _: "/usr/bin/ffmpeg")
    digest = highbit.pixel_hash(src, 2, 1, 1)
    assert len(digest) == 64
    assert seen["timeout"] == 600 and seen["mem_mb"] == 4096
    assert seen["stderr"] is subprocess.DEVNULL


@pytest.mark.parametrize("w,h", [(0, 1), (1, 0), (-2, -2), (True, 1), (10**9, 10**9)])
def test_pixel_hash_rejects_bad_dims(tmp_path, w, h):
    with pytest.raises(ValueError):
        highbit.pixel_hash(tmp_path / "a.png", w, h, 1)


def test_restore_rejects_bogus_decoder_dims(tmp_path, monkeypatch):
    # No open_still pre-check: pillow_jxl decodes fully in _open, so a
    # "header" check would decode twice. Bogus dims from the Decoder
    # (two negatives multiply positive) must still be rejected.
    src = tmp_path / "a.jxl"
    src.write_bytes(b"x")
    info = type("I", (), {"width": -2, "height": -2})()
    monkeypatch.setattr(codec.pillow_jxl, "Decoder",
                        lambda **k: (lambda data: (True, info, b"\xff\xd8", None, [])))
    with pytest.raises(ValueError):
        codec.convert(src, tmp_path, codec.Options(mode="restore"))


def test_plan_negative_record_dims_exclusive_not_zero(tmp_path, monkeypatch):
    src = tmp_path / "a.jxl"
    src.write_bytes(b"x")
    monkeypatch.setattr("core.jxl.metadata.read_record",
                        lambda p: {"width": -100000, "height": -100000})
    # Pin the budget: memory_budget() samples live available memory, so
    # comparing plan's return against a second sample flakes under load.
    monkeypatch.setattr(resources, "memory_budget", lambda: 123456789)
    cost, pixels, kind = resources.plan(src, "display", budget=0)
    assert cost == 123456789 and pixels == 0


def test_plan_legacy_header_failure_exclusive(tmp_path, monkeypatch):
    src = tmp_path / "a.jxl"
    src.write_bytes(b"not a jxl")
    monkeypatch.setattr("core.jxl.metadata.read_record", lambda p: None)
    monkeypatch.setattr(resources, "memory_budget", lambda: 123456789)
    cost, pixels, kind = resources.plan(src, "display", budget=0)
    assert cost == 123456789 and pixels == 0
