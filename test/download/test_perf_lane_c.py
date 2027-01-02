"""Perf tranche delta: embed pool + request pacing fail-safe
(pieces Rem's tranche did not include). Pacing never fails open
to unlimited; pool serves pure byte-embed formats only.
"""
import asyncio
import hashlib
import os
import sys
import threading
import time
import zlib

import pytest

from core import media_sandbox, shared


# --- request pacing ---------------------------------------------------------

@pytest.mark.parametrize("value,expected", [
    (None, 0.25),          # unset -> default 4 req/s
    ("4", 0.25),
    ("2.5", 0.4),          # explicit user value honored exactly
    ("1", 1.0),
    ("10", 0.1),
    ("0", 0.25),           # explicit 0 -> default (UI floor is 1)
    ("-3", 0.25),
    ("nan", 0.25),
    ("inf", 0.25),
    ("-inf", 0.25),
    ("fast", 0.25),
    ("", 0.25),
])
def test_rate_interval_fail_safe(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("REQ_RATE_LIMIT", raising=False)
    else:
        monkeypatch.setenv("REQ_RATE_LIMIT", value)
    assert shared._rate_interval() == pytest.approx(expected)


def _chunk(kind, payload):
    return (len(payload).to_bytes(4, "big") + kind + payload +
            (zlib.crc32(kind + payload) & 0xFFFFFFFF).to_bytes(4, "big"))


_IHDR = b"\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00"
_BODY = bytes(range(256)) * 40


def _riff(form, chunks):
    body = form + b"".join(chunks)
    return b"RIFF" + len(body).to_bytes(4, "little") + body


def _rchunk(kind, payload):
    return (kind + len(payload).to_bytes(4, "little") + payload +
            (b"\x00" if len(payload) & 1 else b""))


def _gif_image(data=_BODY):
    out = bytearray(b"\x2c" + b"\x00" * 8 + b"\x00\x02")
    for i in range(0, len(data), 255):
        c = data[i:i + 255]
        out.append(len(c))
        out += c
    out.append(0)
    return bytes(out)


FIXTURES = {
    "a.jpg": b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 9 +
             b"\xff\xda" + _BODY,
    "b.png": b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", _IHDR) +
             _chunk(b"IDAT", _BODY) + _chunk(b"IEND", b""),
    "c.webp": _riff(b"WEBP", [_rchunk(b"VP8 ", _BODY)]),
    "d.gif": b"GIF89a\x01\x00\x01\x00\x00\x00\x00" + _gif_image() + b"\x3b",
    "e.mkv": b"\x1a\x45\xdf\xa3\x84" + b"\x00" * 4 +
             b"\x18\x53\x80\x67\xff" + _BODY,
    "f.mp4": (24).to_bytes(4, "big") + b"ftypisom\x00\x00\x00\x00isomiso2" +
             (16).to_bytes(4, "big") + b"mdat" + b"\x11" * 8,
}


# --- embed pool --------------------------------------------------------------

def _pool_args(path):
    return {"filepath": path, "tags_list": ["solo"], "artists": [],
            "site": "zerochan"}


@pytest.fixture
def _clean_pool():
    media_sandbox._shutdown_embed_pool()
    yield
    media_sandbox._shutdown_embed_pool()


@pytest.mark.skipif(getattr(sys, "frozen", False), reason="pool off when frozen")
def test_embed_pool_reuses_child(tmp_path, _clean_pool):
    p = str(tmp_path / "x.jpg")
    for _ in range(2):
        with open(p, "wb") as f:
            f.write(FIXTURES["a.jpg"])
        res = media_sandbox.run_media_python("embed", _pool_args(p), timeout=60)
        assert res and res.get("ok")
        assert "tag:solo" in (shared.read_image_metadata(p) or "")
    assert len(media_sandbox._embed_pool_idle) == 1
    child = media_sandbox._embed_pool_idle[0]
    assert child.jobs == 2


@pytest.mark.skipif(getattr(sys, "frozen", False), reason="pool off when frozen")
def test_embed_pool_recycle_and_crash_respawn(tmp_path, monkeypatch, _clean_pool):
    monkeypatch.setattr(media_sandbox, "_EMBED_POOL_RECYCLE", 1)
    p = str(tmp_path / "x.jpg")
    with open(p, "wb") as f:
        f.write(FIXTURES["a.jpg"])
    assert media_sandbox.run_media_python(
        "embed", _pool_args(p), timeout=60).get("ok")
    assert media_sandbox._embed_pool_idle == []  # recycled, not kept

    monkeypatch.setattr(media_sandbox, "_EMBED_POOL_RECYCLE", 64)
    with open(p, "wb") as f:
        f.write(FIXTURES["a.jpg"])
    assert media_sandbox.run_media_python(
        "embed", _pool_args(p), timeout=60).get("ok")
    child = media_sandbox._embed_pool_idle[0]
    child.proc.kill()
    child.proc.wait(timeout=5)
    with open(p, "wb") as f:
        f.write(FIXTURES["a.jpg"])
    assert media_sandbox.run_media_python(
        "embed", _pool_args(p), timeout=60).get("ok")
    assert media_sandbox._embed_pool_idle[0].proc.pid != child.proc.pid


@pytest.mark.skipif(getattr(sys, "frozen", False), reason="pool off when frozen")
def test_embed_pool_timeout_kills_and_discards(tmp_path, monkeypatch, _clean_pool):
    monkeypatch.setattr(
        media_sandbox, "_EMBED_LOOP_CODE",
        "import sys, time\nfor line in sys.stdin:\n    time.sleep(30)\n")
    p = str(tmp_path / "x.jpg")
    with open(p, "wb") as f:
        f.write(FIXTURES["a.jpg"])
    t0 = time.monotonic()
    assert media_sandbox.run_media_python(
        "embed", _pool_args(p), timeout=1) is None
    assert time.monotonic() - t0 < 10
    assert media_sandbox._embed_pool_idle == []


def test_embed_pool_eligibility_pins(monkeypatch):
    assert media_sandbox._embed_pool_eligible({"filepath": "x.jpg"})
    assert media_sandbox._embed_pool_eligible({"filepath": "x.MKV"})
    # JXL keeps the disposable child; junk never pools
    assert not media_sandbox._embed_pool_eligible({"filepath": "x.jxl"})
    assert not media_sandbox._embed_pool_eligible({"filepath": "x.bmp"})
    assert not media_sandbox._embed_pool_eligible({"filepath": None})
    assert not media_sandbox._embed_pool_eligible({})
    monkeypatch.setenv("REM_DL_NO_EMBED_POOL", "1")
    assert not media_sandbox._embed_pool_eligible({"filepath": "x.jpg"})
    monkeypatch.delenv("REM_DL_NO_EMBED_POOL")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert not media_sandbox._embed_pool_eligible({"filepath": "x.jpg"})


def test_pool_child_env_scrubbed(monkeypatch):
    monkeypatch.setenv("REMS_ACCESS_TOKEN", "secret-value")
    env = media_sandbox._spawn_kwargs({})["env"]
    assert "REMS_ACCESS_TOKEN" not in env
    assert "secret-value" not in env.values()


