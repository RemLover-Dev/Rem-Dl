"""Wide-gamut / deep-bit-depth / HDR viewer pipeline pins."""
import io
import struct
from pathlib import Path

from PIL import Image, ImageCms

from core import color, display_thumb
from core.ui_config import filter_ui_config_changes, validate_ui_config_changes

ROOT = Path(__file__).resolve().parent.parent


def _read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_p3_profile_known_conversions():
    # sRGB red in Display-P3 encoding is the known (234, 51, 35).
    srgb = ImageCms.createProfile("sRGB")
    im = Image.new("RGB", (1, 1), (255, 0, 0))
    im.info["icc_profile"] = ImageCms.ImageCmsProfile(srgb).tobytes()
    out, wide, deep = color.convert_for_display(im)
    assert not wide and not deep  # sRGB stays sRGB, pixels untouched
    assert out.getpixel((0, 0)) == (255, 0, 0)
    p3 = Image.new("RGB", (1, 1), (234, 51, 35))
    p3.info["icc_profile"] = color.display_p3_icc()
    assert color.is_wide_gamut(color.display_p3_icc())
    assert color.is_p3_like(color.display_p3_icc())
    out, wide, _ = color.convert_for_display(p3)
    assert wide and out.info.get("icc_profile")
    # P3 red survives P3->P3 (no sRGB flattening/clipping).
    r, g, b = out.getpixel((0, 0))
    assert r > 230 and g < 60 and b < 45


def test_srgb_profile_not_wide_and_deep_gray_preserved():
    srgb_icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    assert not color.is_wide_gamut(srgb_icc)
    im = Image.new("I;16", (2, 1))
    im.putdata([40000, 0])
    out, wide, deep = color.convert_for_display(im)
    assert deep and list(out.get_flattened_data()) if hasattr(out,'get_flattened_data') else list(out.getdata()) == [40000, 0]


def test_hdr_detection_gainmap_cicp_nclx(tmp_path):
    jpg = tmp_path / "uhdr.jpg"
    jpg.write_bytes(b"\xff\xd8\xff\xe1" + b"hdrgm:Version" + b"\0" * 64)
    assert display_thumb._is_hdr_source(str(jpg), ".jpg")
    plain = tmp_path / "plain.jpg"
    plain.write_bytes(b"\xff\xd8\xff\xe0" + b"\0" * 64)
    assert not display_thumb._is_hdr_source(str(plain), ".jpg")

    def chunk(ctype, payload):
        return (struct.pack(">I", len(payload)) + ctype + payload
                + b"\0\0\0\0")

    png = tmp_path / "hdr.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n"
                    + chunk(b"IHDR", b"\0" * 13)
                    + chunk(b"cICP", bytes([9, 16, 0, 1]))
                    + chunk(b"IDAT", b""))
    assert display_thumb._is_hdr_source(str(png), ".png")
    sdr_png = tmp_path / "sdr.png"
    sdr_png.write_bytes(b"\x89PNG\r\n\x1a\n"
                        + chunk(b"IHDR", b"\0" * 13)
                        + chunk(b"cICP", bytes([1, 13, 0, 1]))
                        + chunk(b"IDAT", b""))
    assert not display_thumb._is_hdr_source(str(sdr_png), ".png")

    avif = tmp_path / "hdr.avif"
    avif.write_bytes(b"\0" * 32 + b"colrnclx"
                     + struct.pack(">HHH", 9, 16, 0) + b"\x00")
    assert display_thumb._is_hdr_source(str(avif), ".avif")


def test_hdr_ui_config_bool():
    assert validate_ui_config_changes({"viewer_hdr": True}) is None
    assert validate_ui_config_changes({"viewer_hdr": "yes"}) is not None
    assert filter_ui_config_changes({"viewer_hdr": False}) == {"viewer_hdr": False}


def test_frontend_pipeline_pins():
    viewer = _read("web/js/viewer.js")
    assert "colorSpace: 'display-p3'" in viewer
    assert "colorType: 'float16'" in viewer
    assert "toneMapping: { mode: 'extended' }" in viewer
    assert "dynamic-range: high" in viewer
    # CPU float path decodes via curve, not the 8-bit table; HDR >1 kept
    assert "decode(pixels[i])" in viewer
    assert "!isFloat && lr > 1" in viewer
    gpu = _read("web/js/gpu-lanczos.js")
    assert "step(vec3(1e-6), enc)" in gpu  # dither never lifts pure black
    assert "clamp(c, 0.0, 1.0)" not in gpu  # HDR highlights not clipped
    script = _read("web/js/script.js")
    assert "viewerZoomFitWidth" in script
    assert "viewerZoomActualSize" in script
    assert "viewerCanvasContext(canvas)" in script
    assert "chrome-idle" in script  # OLED idle dim
    index = _read("web/index.html")
    assert 'data-arg="viewerZoomFitWidth"' in index
    assert 'data-arg="viewerZoomActualSize"' in index
    assert 'id="viewerHdr"' in index
    ux = _read("web/js/ux.js")
    assert "viewerZoomFitWidth" in ux and "saveViewerHdr" in ux
    css = _read("web/css/style.css")
    assert "background: #000" in css  # OLED true-black letterbox
    assert ".gallery-viewer.chrome-idle" in css


def test_display_copy_hdr_serves_original(tmp_path, monkeypatch):
    # HDR original is served; no SDR copy is generated/clipped.
    img = Image.new("RGB", (3000, 100), (10, 20, 30))
    path = tmp_path / "uhdr.jpg"
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    path.write_bytes(buf.getvalue() + b"hdrgm")
    monkeypatch.setattr(display_thumb, "_contained_path", lambda p: p)
    monkeypatch.setitem(display_thumb._cfg, "ext_video", set())
    assert display_thumb._make_display_copy(str(path)) is None
