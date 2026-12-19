"""Ugoira → GIF must bound decoded frames (memory) and downscale."""
import io
import zipfile
from types import SimpleNamespace

from PIL import Image

from workers.pixiv import _encode_ugoira


def _zip_resp(frames):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        meta = []
        for i, (w, h) in enumerate(frames):
            img = Image.new("RGB", (w, h), (i * 40 % 256, 100, 150))
            b = io.BytesIO()
            img.save(b, format="PNG")
            name = f"{i:03d}.png"
            zf.writestr(name, b.getvalue())
            meta.append({"file": name, "delay": 80})
    return SimpleNamespace(content=buf.getvalue()), meta


def test_ugoira_frames_are_downscaled(tmp_path):
    resp, meta = _zip_resp([(2000, 1500), (2000, 1500)])
    out = str(tmp_path / "a.gif")
    assert _encode_ugoira(resp, meta, out) is True
    with Image.open(out) as gif:
        assert gif.size == (720, 540)
        assert getattr(gif, "n_frames", 1) == 2


def test_ugoira_frame_count_is_capped(tmp_path):
    resp, meta = _zip_resp([(100, 100)] * 320)
    out = str(tmp_path / "b.gif")
    assert _encode_ugoira(resp, meta, out) is True
    with Image.open(out) as gif:
        assert getattr(gif, "n_frames", 1) == 300
