"""Cycle 45: log-flood dedup + cookie Max-Age (web_security), Escape
layering / ctx focus / render focus preservation, index.html re-audit
(siteMap id, fonts unicode-range, static aria-labels, input hygiene)."""
import json
import pathlib
import re

import pytest

werkzeug = pytest.importorskip("werkzeug")
from werkzeug.test import Client
from werkzeug.wrappers import Response

from core.web_security import AccessGuard

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
CTX = (ROOT / "web/js/contextmenu.js").read_text(encoding="utf-8")
SEL = (ROOT / "web/js/selection.js").read_text(encoding="utf-8")
PLAN = (ROOT / "web/js/planning.js").read_text(encoding="utf-8")
APPEAR = (ROOT / "web/js/appearance.js").read_text(encoding="utf-8")
INDEX = (ROOT / "web/index.html").read_text(encoding="utf-8")
FONTS = (ROOT / "web/vendor/fonts.css").read_text(encoding="utf-8")
STYLE = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
ENTRY = (ROOT / "Rems_Dl.py").read_text(encoding="utf-8")

TOK = "Ab3-" * 10


def _app(environ, start_response):
    body = b"protected"
    start_response("200 OK", [("Content-Type", "text/plain"),
                              ("Content-Length", str(len(body)))])
    return [body]


def _client():
    guard = AccessGuard(_app, token=TOK)
    return guard, Client(guard, Response)


# --- log flood / cookie ---

def test_blocked_origin_logs_once_per_window(capsys):
    _, client = _client()
    for _ in range(50):
        r = client.get("/api/private", headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
    out = capsys.readouterr().out
    assert out.count("blocked request: Origin") == 1
    assert "evil.example" in out  # first hit still diagnosable


def test_blocked_origin_userinfo_redacted_and_truncated(capsys):
    _, client = _client()
    client.get("/api/private",
               headers={"Origin": "https://user:hunter2pw@evil.example/" + "a" * 500})
    out = capsys.readouterr().out
    assert "hunter2pw" not in out
    assert all(len(line) < 320 for line in out.splitlines())


def test_auth_failures_logged_once_without_candidate(capsys):
    _, client = _client()
    for _ in range(4):
        r = client.post("/auth", data=json.dumps({"token": "wrong-guess-value"}),
                        content_type="application/json")
        assert r.status_code == 401
    out = capsys.readouterr().out
    assert out.count("failed sign-in attempt") == 1
    assert "wrong-guess-value" not in out


def test_cookie_max_age_30_days():
    _, client = _client()
    r = client.post("/auth", data=json.dumps({"token": TOK}),
                    content_type="application/json")
    assert r.status_code == 204
    assert "Max-Age=2592000" in r.headers["Set-Cookie"]


def test_access_log_suppressed():
    assert "def log_request(self, code=" in ENTRY


# --- Escape layering / focus ---

def test_jxl_in_top_esc_layer():
    assert "jxlModal: '#jxlCompareModal:not([hidden])'" in SCRIPT
    assert "'jxlModal'" in SCRIPT.split("function _topEscLayerOpen()")[1][:400]
    assert "_escAnyOpen('ctx', 'confirm', 'jxlModal')" in SEL  # cycle69


def test_hp_and_plan_yield_to_confirm():
    assert "_escAnyOpen('confirm', 'ctx'" in SCRIPT.split("hp.onKey = ")[1][:300]
    assert "overlays.indexOf(ov) < overlays.length - 1" in PLAN  # cycle70: yield only upward


def test_ctx_hover_flag_and_pre_focus():
    assert "_ctxFocus(parentRow, _ctxKeyboard)" in CTX
    assert "closeContextMenu('pre')" in CTX
    assert "_ctxPreFocus" in CTX
    assert "aria-haspopup', 'menu'" in CTX
    # click-away swallow, left button only, never inside a fresh menu
    assert "if (e.button !== 0) return;" in CTX
    assert "z-index: 10020" in STYLE  # ctx above hp/color-pop


def test_render_focus_preservation():
    assert "function _focusSnapshot(container)" in SCRIPT
    assert "function _focusRestore(container, snap)" in SCRIPT
    assert SCRIPT.count("_focusRestore(") >= 4  # def + gallery/history/favorites
    assert "document.activeElement !== document.body" in SCRIPT


def test_color_pop_focusout_and_escape_yield():
    assert "focusout" in APPEAR
    assert "_escAnyOpen('confirm','customSelect','datePicker'" in APPEAR  # cycle69


def test_scroll_handlers_yield_to_popups():
    assert SCRIPT.count("_escAnyOpen(") >= 2  # cycle69 layer map
    assert "if (e.defaultPrevented) return;" in SCRIPT


def test_viewer_alt_and_guard_whitelist():
    assert "viewerImg.alt = filename" in SCRIPT
    assert "viewerImg.alt = img.filename" in SCRIPT
    assert ".color-pop, .custom-select.open, .hp-picker, .ctx-menu" in SCRIPT


# --- index.html re-audit ---

def test_sitemap_and_console_ids_exist():
    ids = set(re.findall(r'id="([^"]+)"', INDEX))
    site_map = re.search(r"const siteMap = \{(.+?)\};", SCRIPT).group(1)
    for input_id in re.findall(r'input: "([^"]+)"', site_map):
        assert input_id in ids, input_id
    console_map = re.search(r"const CONSOLE_BOX_MAP = \{(.+?)\};", SCRIPT).group(1)
    for box_id in re.findall(r': "([^"]+)"', console_map):
        assert box_id in ids, box_id
    assert '"consoleLog_main"' not in SCRIPT


def test_fonts_unicode_range_no_shadowed_faces():
    faces = re.findall(r"@font-face \{([^}]+)\}", FONTS)
    seen = set()
    for face in faces:
        if "AppSymbols" in face:
            continue
        assert "unicode-range:" in face, face
        key = (re.search(r"font-family: '([^']+)'", face).group(1),
               re.search(r"font-weight: (\d+)", face).group(1),
               re.search(r"unicode-range: ([^;]+);", face).group(1))
        assert key not in seen, key
        seen.add(key)


def test_static_aria_labels_and_input_hygiene():
    for idv in ("nekosiaRating", "planStatusFilter", "pixivRankingMode",
                "pixivRating", "rule34SortOrder", "gallerySearch",
                "historySearch", "galleryRootInput"):
        tag = re.search(r'<[^>]*\bid="' + idv + r'"[^>]*>', INDEX).group(0)
        assert "aria-label=" in tag, idv
    for idv in ("danLogin", "gelUid", "konaLogin", "r34Uid", "sankaLogin",
                "xUsername", "zeroLogin", "eshuushuuUser"):
        tag = re.search(r'<[^>]*\bid="' + idv + r'"[^>]*>', INDEX).group(0)
        assert 'autocomplete="off"' in tag and 'spellcheck="false"' in tag, idv
    for tag in re.findall(r'<input[^>]*\bid="[A-Za-z]+Tag"[^>]*>', INDEX):
        assert 'spellcheck="false"' in tag, tag
    assert '<span class="brand-text"><h1>' not in INDEX
