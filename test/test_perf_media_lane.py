"""Perf tranche delta: ffmpeg tmp-file output, seekable fd input,
thumb routing by pixels (items Rem's lane A did not include).

Synthetic fixtures only, no live network, ffmpeg faked."""
import io
import os

import pytest
from PIL import Image

from core import display_thumb


def _photo(path, size=(1200, 800)):
    Image.new("RGB", size, (120, 60, 30)).save(path, quality=90)
    return path


@pytest.fixture()
def thumb_env(tmp_path, monkeypatch):
    import Rems_Dl
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr(Rems_Dl, "THUMB_CACHE", str(tmp_path / "thumbs"))
    monkeypatch.setattr(Rems_Dl, "DISPLAY_CACHE_DIR",
                        str(tmp_path / "display"))
    monkeypatch.setattr(Rems_Dl, "PREVIEW_CACHE_DIR",
                        str(tmp_path / "preview"))
    return tmp_path


# --- ffmpeg seekable input / tmp output / pixel routing -------------------

class _Proc:
    def __init__(self, returncode=0, stdout=b"", stderr=b""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


@pytest.mark.skipif(os.name != "posix", reason="fd input is POSIX")
def test_ffmpeg_seekable_fd_input(thumb_env, monkeypatch):
    src = thumb_env / "in.jpg"
    Image.new("RGB", (32, 32)).save(src)
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append((cmd, kwargs))
        return _Proc()

    monkeypatch.setattr(display_thumb.media_sandbox, "run_media", fake_run)
    with open(src, "rb") as fh:
        display_thumb._run_media_file_input(
            ["ffmpeg", "-protocol_whitelist", "file,pipe", "-y",
             "-i", "pipe:0", "out.jpg"], fh, timeout=10,
            stdout=display_thumb.subprocess.DEVNULL)
        cmd, kwargs = seen[0]
        assert kwargs["stdin"] is fh
    assert cmd[cmd.index("-protocol_whitelist") + 1] == "file,pipe,fd"
    # stdin is the seekable file; the sandbox strips pass_fds, so
    # the input must be fd 0, never a passed descriptor number
    assert cmd[cmd.index("-fd") + 1] == "0"
    assert cmd[cmd.index("-i") + 1] == "fd:"
    assert "pass_fds" not in kwargs


@pytest.mark.skipif(os.name != "posix", reason="fd input is POSIX")
def test_ffmpeg_fd_unsupported_retries_pipe(thumb_env, monkeypatch):
    src = thumb_env / "in.jpg"
    Image.new("RGB", (32, 32)).save(src)
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append((cmd, kwargs))
        if len(seen) == 1:
            return _Proc(1, stderr=b"Unrecognized option 'fd'.")
        return _Proc()

    monkeypatch.setattr(display_thumb.media_sandbox, "run_media", fake_run)
    with open(src, "rb") as fh:
        proc = display_thumb._run_media_file_input(
            ["ffmpeg", "-protocol_whitelist", "file,pipe", "-y",
             "-i", "pipe:0", "out.jpg"], fh, timeout=10)
    assert proc.returncode == 0
    assert len(seen) == 2
    assert "pipe:0" in seen[1][0] and "-fd" not in seen[1][0]


def test_display_ffmpeg_png_tmp_file_output(thumb_env, monkeypatch):
    src = thumb_env / "alpha.png"
    Image.new("RGBA", (3200, 2000), (1, 2, 3, 128)).save(src)
    cache = thumb_env / "display" / "copy.png"
    cache.parent.mkdir(exist_ok=True)
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append((cmd, kwargs))
        with open(cmd[-1], "wb") as fh:
            fh.write(b"png-bytes")
        return _Proc()

    monkeypatch.setattr(display_thumb.media_sandbox, "run_media", fake_run)
    assert display_thumb._display_copy_via_ffmpeg(str(src), str(cache))
    cmd, kwargs = seen[0]
    assert "pipe:1" not in cmd
    assert cmd[-1].endswith(".tmp.png")
    assert "-compression_level" in cmd
    assert not kwargs.get("capture_output")
    assert cache.read_bytes() == b"png-bytes"
    assert list(cache.parent.iterdir()) == [cache]  # tmp replaced away


def test_pixel_ffmpeg_tmp_file_output(thumb_env, monkeypatch):
    src = thumb_env / "deep.png"
    Image.new("I;16", (64, 48), 40000).save(src)
    info = {"path": str(src), "ext": ".png", "profile": None,
            "hdr": False, "wide": False, "deep": True,
            "primaries": "bt709", "transfer": "iec61966-2-1",
            "space": "gbr", "range": "pc", "natural": (64, 48),
            "hdr_meta": {}}
    base = str(thumb_env / "display" / "px")
    os.makedirs(os.path.dirname(base), exist_ok=True)
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append((cmd, kwargs))
        with open(cmd[-1], "wb") as fh:
            fh.write(b"\x00" * (64 * 48 * 8))
        return _Proc()

    monkeypatch.setattr(display_thumb.media_sandbox, "run_media", fake_run)
    staged = display_thumb._pixel_via_ffmpeg(info, base, 0)
    assert staged is not None
    tmp, meta = staged
    cmd, kwargs = seen[0]
    assert "pipe:1" not in cmd and cmd[-1] == tmp
    assert not kwargs.get("capture_output")
    assert os.path.getsize(tmp) == 64 * 48 * 8
    assert meta["width"] == 64


def test_thumb_routing_by_pixels_not_bytes(thumb_env, monkeypatch):
    # >12MiB JPEG (trailing padding), small pixels: worker draft
    # path, never ffmpeg. Old byte routing sent this to ffmpeg.
    src = _photo(thumb_env / "padded.jpg", (800, 600))
    with open(src, "ab") as fh:
        fh.write(b"\x00" * (13 * 1024 * 1024))
    worker_calls, ffmpeg_calls = [], []

    def fake_worker(task, args, timeout=None):
        worker_calls.append(task)
        Image.new("RGB", (256, 192)).save(args["out"], format="JPEG")
        return {"ok": True, "ext": ".jpg"}

    monkeypatch.setattr(display_thumb.media_sandbox, "run_media_python",
                        fake_worker)
    monkeypatch.setattr(
        display_thumb.media_sandbox, "run_media",
        lambda *a, **k: ffmpeg_calls.append(a) or _Proc(1))
    data, ext, _mime = display_thumb._generate_thumb_bytes(str(src), 256)
    assert ext == ".jpg" and data
    assert worker_calls == ["thumb"]
    assert ffmpeg_calls == []


def test_thumb_huge_pixels_small_bytes_uses_ffmpeg(thumb_env, monkeypatch):
    # 72MP flat PNG (tiny file): ffmpeg streaming scale, not a
    # full-frame worker decode. Old byte routing sent this to PIL.
    src = thumb_env / "huge.png"
    Image.new("RGB", (9000, 8000), (7, 7, 7)).save(src)
    assert os.path.getsize(src) < 12 * 1024 * 1024
    worker_calls = []
    monkeypatch.setattr(
        display_thumb.media_sandbox, "run_media_python",
        lambda *a, **k: worker_calls.append(a) or None)
    buf = io.BytesIO()
    Image.new("RGB", (256, 228)).save(buf, format="JPEG")
    monkeypatch.setattr(display_thumb.media_sandbox, "run_media",
                        lambda *a, **k: _Proc(0, stdout=buf.getvalue()))
    data, ext, _mime = display_thumb._generate_thumb_bytes(str(src), 256)
    assert ext == ".jpg" and data == buf.getvalue()
    assert worker_calls == []
