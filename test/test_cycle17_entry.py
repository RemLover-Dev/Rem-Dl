import pathlib
ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = (ROOT / "Rems_Dl.py").read_text(encoding="utf-8")
HTML = (ROOT / "web/index.html").read_text(encoding="utf-8")
SPEC = (ROOT / "Rems_Dl.spec").read_text(encoding="utf-8")

def test_no_unsafe_request_json():
    assert "request.json or {}" not in SRC.replace("`request.json or {}` crashes", "")

def test_media_routes_gate_extensions():
    # file, preview, display, thumb, warm_thumbs
    assert SRC.count("EXTENSIONS_IMAGE | EXTENSIONS_VIDEO") >= 4
    assert "not in EXTENSIONS_VIDEO" in SRC

def test_empty_notification_ids_not_mark_all():
    assert "keys if isinstance(keys, list) else None" in SRC
    assert "ids if isinstance(ids, list) else None" in SRC

def test_x_cookies_masked():
    assert 'type="password" autocomplete="off" spellcheck="false" id="xCookies"' in HTML

def test_spec_no_upx_and_hidden_workers():
    assert "upx=True" not in SPEC
    assert "'workers.zerochan'" in SPEC and "'core.web_security'" in SPEC
