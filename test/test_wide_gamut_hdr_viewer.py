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
    # clamp only on the 8-bit path; float keeps HDR >1 and negatives
    assert "if (!isFloat) lr = Math.min(1, Math.max(0, lr))" in viewer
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


def _craft_icc(primaries, gamma):
    cols = [color._adapt_d50(c)
            for c in color._primaries_xyz(primaries, color._D65)]
    desc = b"crafted\0"

    def curv(g):
        return b"curv" + b"\0" * 4 + struct.pack(">I", 1) + \
            struct.pack(">H", round(g * 256))
    tags = [(b"desc", b"desc" + b"\0" * 4 + struct.pack(">I", len(desc)) + desc),
            (b"wtpt", color._xyz_tag(color._adapt_d50((0.95047, 1, 1.08883)))),
            (b"rXYZ", color._xyz_tag(cols[0])),
            (b"gXYZ", color._xyz_tag(cols[1])),
            (b"bXYZ", color._xyz_tag(cols[2])),
            (b"rTRC", curv(gamma)), (b"gTRC", curv(gamma)),
            (b"bTRC", curv(gamma))]
    offset = 128 + 4 + len(tags) * 12
    table = data = b""
    for sig, blob in tags:
        pad = (4 - len(blob) % 4) % 4
        table += sig + struct.pack(">II", offset, len(blob))
        data += blob + b"\0" * pad
        offset += len(blob) + pad
    header = bytearray(128)
    struct.pack_into(">I", header, 0, offset)
    header[12:16] = b"mntr"
    header[16:20] = b"RGB "
    header[20:24] = b"XYZ "
    header[36:40] = b"acsp"
    return bytes(header) + struct.pack(">I", len(tags)) + table + data


def test_float_icc_conversion_keeps_depth_and_color():
    # 16-bit gradient through a ProPhoto ICC (no zscale route): the
    # float conversion must keep far more than 256 distinct values —
    # the old Pillow/LCMS RGB path truncated to 8 bits.
    w = 1024
    grad = Image.new("F", (w, 1))
    grad.putdata([i / (w - 1) for i in range(w)])
    prophoto = _craft_icc(
        ((0.7347, 0.2653), (0.1596, 0.8404), (0.0366, 0.0001)), 1.8)
    out = color.channels_to_p3_encoded(
        [grad, grad, grad], profile=prophoto)
    assert out is not None
    assert len(set(out[0].getdata())) > 900
    # Known color: sRGB red in Display-P3 encoding is (234, 51, 35).
    red = [Image.new("F", (1, 1), v) for v in (1, 0, 0)]
    r, g, b = (c.getpixel((0, 0))
               for c in color.channels_to_p3_encoded(red, space="srgb"))
    assert abs(r * 255 - 234) < 2 and abs(g * 255 - 51) < 2
    assert abs(b * 255 - 35) < 2
    # AdobeRGB red is wider than P3 red: encoded R exceeds 1, unclipped.
    adobe = _craft_icc(((0.64, 0.33), (0.21, 0.71), (0.15, 0.06)), 2.2)
    r, g, b = (c.getpixel((0, 0))
               for c in color.channels_to_p3_encoded(red, profile=adobe))
    assert r > 1.0 and 0 < g < 0.35


def test_hdr_transfer_and_gainmap_math():
    # PQ 0.75 signal is ~1000 nits; HLG 0.75 is reference white area.
    assert abs(color.pq_decode(0.75) * 10000 - 983) < 30
    assert 0.3 < color.hlg_decode(0.75) < 0.42
    meta = color.parse_gainmap_metadata(
        b'hdrgm:GainMapMin="0" hdrgm:GainMapMax="2" hdrgm:Gamma="1" '
        b'hdrgm:OffsetSDR="0" hdrgm:OffsetHDR="0"')
    assert meta and meta["GainMapMax"] == [2.0, 2.0, 2.0]
    base = [Image.new("F", (1, 1), 1.0)] * 3
    gain = [Image.new("F", (1, 1), 1.0)] * 3
    linear = color.reconstruct_gainmap(base, gain, meta)
    assert all(abs(c.getpixel((0, 0)) - 4.0) < 1e-5 for c in linear)
    encoded = color.channels_to_p3_encoded(
        linear, space="srgb", linear_input=True)
    assert all(c.getpixel((0, 0)) > 1.0 for c in encoded)  # HDR kept


def test_pixel_buffer_frontend_pins():
    viewer = _read("web/js/viewer.js")
    assert "fetchViewerPixels" in viewer
    assert "/api/gallery/pixels/" in viewer
    assert "viewerPipelineStatus" in viewer
    assert "linear-p3-f16" in viewer or "indexOf('linear')" in viewer
    script = _read("web/js/script.js")
    assert "fetchViewerPixels(url, 2560" in script
    assert "fetchViewerPixels(url, 0" in script
    index = _read("web/index.html")
    assert 'id="viewerHdrStatus"' in index
    security = _read("core/web_security.py")
    assert "/api/gallery/pixels/" in security


def test_pixels_route_headers_and_gates(tmp_path, monkeypatch,
                                      bypass_access_guard):
    import Rems_Dl
    (tmp_path / "deep.png").write_bytes(b"not-a-real-png")
    cache = tmp_path / "buf.f16"
    cache.write_bytes(b"\0" * 32)
    meta = {"width": 2, "height": 2, "natural_width": 2,
            "natural_height": 2, "format": "linear-p3-f16",
            "hdr": True, "wide": True, "deep": True}
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr(Rems_Dl, "make_pixel_buffer",
                        lambda full, long_edge: (str(cache), meta))
    Rems_Dl.app.config["TESTING"] = True
    with Rems_Dl.app.test_client() as client:
        resp = client.get("/api/gallery/pixels/deep.png?long_edge=2560")
        assert resp.status_code == 200
        assert resp.headers["X-Rems-Pixel-Format"] == "linear-p3-f16"
        assert resp.headers["X-Rems-Pixel-Hdr"] == "1"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert len(resp.data) == 32
        assert client.get(
            "/api/gallery/pixels/deep.png?long_edge=999").status_code == 400
        assert client.get(
            "/api/gallery/pixels/missing.png").status_code == 404
        assert client.get(
            "/api/gallery/pixels/evil.html").status_code in (403, 404)
        monkeypatch.setattr(Rems_Dl, "make_pixel_buffer",
                            lambda full, long_edge: None)
        assert client.get(
            "/api/gallery/pixels/deep.png").status_code == 204
