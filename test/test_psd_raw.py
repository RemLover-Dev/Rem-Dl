"""Lane C T5: PSD flattened composite + RAW embedded-preview policy."""
import io
import os

import pytest
from PIL import Image

from core import psd_raw


def _jpeg_bytes(size, color):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


def _fake_raw(path):
    """TIFF-ish container: small thumb JPEG + large preview JPEG."""
    path.write_bytes(b"II*\x00" + b"\x00" * 64
                     + _jpeg_bytes((16, 12), (0, 0, 255))
                     + b"\x00" * 32
                     + _jpeg_bytes((120, 90), (255, 0, 0))
                     + b"\x00" * 16)
    return str(path)


def test_raw_embedded_preview_picks_largest(tmp_path):
    src = _fake_raw(tmp_path / "shot.cr2")
    image, source = psd_raw.decode(src)
    assert source == "embedded-preview"
    assert image.size == (120, 90)
    thumb, source = psd_raw.decode(src, max_edge=32, thumbnail=True)
    assert source == "embedded-preview" and max(thumb.size) == 32


def test_garbage_raw_is_graceful(tmp_path):
    src = tmp_path / "broken.nef"
    src.write_bytes(b"not a raw file at all" * 10)
    image, source = psd_raw.decode(str(src), thumbnail=True)
    assert image is None and source == "unavailable"
    assert psd_raw.render_cached(str(src), str(tmp_path / "c"),
                                 thumbnail=True) is None


def test_psd_flattened_composite(tmp_path):
    psd_tools = pytest.importorskip("psd_tools")
    from psd_tools import PSDImage
    doc = PSDImage.new("RGBA", (40, 30), color=(0, 128, 255, 255))
    path = str(tmp_path / "art.psd")
    doc.save(path)
    image, source = psd_raw.decode(path)
    assert image is not None and image.size == (40, 30)
    assert source in ("psd-tools", "pillow-psd")
    cached = psd_raw.render_cached(path, str(tmp_path / "cache"),
                                   max_edge=20)
    assert cached and Image.open(cached).size == (20, 15)
    assert psd_raw.render_cached(path, str(tmp_path / "cache"),
                                 max_edge=20) == cached  # cache hit


def test_ext_sets():
    assert ".psd" in psd_raw.PSD_EXTS and ".cr3" in psd_raw.RAW_EXTS
    assert psd_raw.decode("x.png") == (None, "unavailable")


@pytest.mark.usefixtures("bypass_access_guard")
def test_psd_raw_routes(tmp_path, monkeypatch):
    import Rems_Dl
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr(Rems_Dl.shared, "MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr(Rems_Dl, "DATABASE_DIR", str(tmp_path / "db"))
    _fake_raw(tmp_path / "shot.cr2")
    http = Rems_Dl.app.test_client()
    for url in ("/api/gallery/thumb/shot.cr2",
                "/api/gallery/display/shot.cr2",
                "/api/gallery/file/shot.cr2"):
        r = http.get(url)
        assert r.status_code == 200, (url, r.status_code)
        assert r.mimetype == "image/png"
        assert Image.open(io.BytesIO(r.data)).size[0] <= 120
    assert ".cr2" in Rems_Dl.EXTENSIONS_IMAGE
    assert ".psd" in Rems_Dl.EXTENSIONS_IMAGE
    assert os.path.isdir(tmp_path / "db" / "psd_raw_cache")
