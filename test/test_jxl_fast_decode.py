"""JXL fast decode: header dimensions, embedded-JPEG draft, merged probe.

Single-threaded by design (num_threads=1 everywhere here): the speed
comes from not decoding/probing repeatedly, not from more cores/GPU.
"""
import io
import pathlib

import pytest

# No Flask route is exercised here, so no bypass_access_guard: the real
# AccessGuard stays in place for this module (cycle-38 queue #2).
ROOT = pathlib.Path(__file__).resolve().parents[1]

from core import jxl_fast


def _encode(mode, w, h, container=True, jpeg=False):
    pillow_jxl = pytest.importorskip("pillow_jxl")
    from PIL import Image
    im = Image.new(mode, (w, h), (120, 40, 200, 255)[:len(mode)])
    if jpeg:
        buf = io.BytesIO()
        im.convert("RGB").save(buf, format="JPEG", quality=90)
        raw = buf.getvalue()
    else:
        raw = im.tobytes()
    return pillow_jxl.Encoder(mode=mode if not jpeg else "RGB", lossless=True,
                              use_container=container, num_threads=1)(
        raw, w, h, jpeg_encode=jpeg)


@pytest.mark.parametrize("mode", ["RGB", "RGBA", "L", "LA"])
@pytest.mark.parametrize("size", [(1, 1), (100, 80), (341, 256),
                                  (512, 513), (1920, 1080), (33, 17)])
@pytest.mark.parametrize("container", [True, False])
def test_header_dimensions_no_decode(mode, size, container):
    payload = _encode(mode, *size, container=container)
    assert jxl_fast.jxl_dimensions(payload[:65536]) == size


def test_header_dimensions_jpeg_repack():
    payload = _encode("RGB", 800, 600, jpeg=True)
    assert jxl_fast.jxl_dimensions(payload[:65536]) == (800, 600)


def test_header_dimensions_garbage():
    assert jxl_fast.jxl_dimensions(b"") is None
    assert jxl_fast.jxl_dimensions(b"\xff\xd8\xff\xe0not jxl") is None
    assert jxl_fast.jxl_dimensions(b"\x00" * 64) is None


def test_embedded_jpeg_draft_decodes_small():
    payload = _encode("RGB", 1600, 1200, jpeg=True)
    im = jxl_fast.decode_jxl_image(payload, 256, num_threads=1)
    assert im is not None
    # draft IDCT scale: decoded frame is far below the 1600px original
    assert max(im.size) <= 800
    im.load()
    thumb = jxl_fast.downscale(im, 256)
    assert max(thumb.size) <= 256


def test_native_decode_and_downscale():
    payload = _encode("RGBA", 640, 480)
    im = jxl_fast.decode_jxl_image(payload, 256, num_threads=1)
    assert im.mode == "RGBA" and im.size == (640, 480)
    assert max(jxl_fast.downscale(im, 256).size) <= 256


def test_media_worker_entry_before_heavy_imports():
    """--media-worker must dispatch before Flask/app imports (~0.9s/job)."""
    src = (ROOT / "Rems_Dl.py").read_text(encoding="utf-8")
    assert src.index("--media-worker") < src.index("from flask import")
    assert src.index("--media-worker") < src.index("import requests")


def test_display_thumb_jxl_worker_first_and_merged_probe():
    src = (ROOT / "core" / "display_thumb.py").read_text(encoding="utf-8")
    # one merged ffprobe (dims+pix_fmt), not separate spawns
    assert src.count('"ffprobe"') == 1
    assert "stream=width,height,pix_fmt" in src
    # JXL (and wide-gamut ffmpeg can't carry) go to the worker first
    assert 'if ext == ".jxl" or (wide and not ffmpeg_deep):' in src
    assert 'order = ("worker", "ffmpeg")' in src


def test_draft_box_is_aspect_shaped():
    assert jxl_fast.draft_box((6000, 4000), 256) == (256, 171)
    assert jxl_fast.draft_box((4000, 6000), 256) == (171, 256)
    assert jxl_fast.draft_box((6000, 4000), 2560) == (2560, 1707)
    assert jxl_fast.draft_box((100, 50), 256) == (100, 50)


def test_draft_decode_scales_jpeg_and_orientation_after():
    from PIL import Image
    im = Image.new("RGB", (6000, 4000), (200, 30, 30))
    exif = Image.Exif()
    exif[0x0112] = 6
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=90, exif=exif)
    src = Image.open(io.BytesIO(buf.getvalue()))
    orientation = src.getexif().get(0x0112)
    jxl_fast.draft_decode(src, 256)
    small = jxl_fast.downscale(src, 256)
    # draft decoded well below the full frame (square box: 1500x1000)
    assert max(small.size) == 256
    out = jxl_fast.apply_orientation(small, orientation)
    assert out.size == (171, 256)
    assert out.getexif().get(0x0112) in (None, 1)
