"""Cycle 25: dispatcher double-fire, fullscreen capture, CSP base meta,
viewer close overlap, light-theme text, keyboard-reachable row actions."""
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
def read(p): return (ROOT/p).read_text(encoding="utf-8")

def test_call_dispatcher_per_arg_event():
    ux = read("web/js/ux.js")
    assert "'click change keydown blur'" not in ux
    assert "changeOnly" in ux and "saveViewerZoomStep" in ux
    assert "Object.hasOwn(CALL_ACTIONS" in ux

def test_fullscreen_single_action():
    html = read("web/index.html")
    assert html.count('id="fullscreenKey"') == 1
    assert 'data-action="fullscreen-key"' in html
    assert "startFullscreenKeyCapture\" data-action" not in html

def test_base_path_meta_not_inline_script():
    src = read("Rems_Dl.py")
    assert 'name="rems-base"' in src
    assert "<script>window.REMS_BASE=" not in src
    assert 'meta[name="rems-base"]' in read("web/js/script.js")

def test_viewer_focus_toggle_not_covering_close():
    css = read("web/css/style.css")
    assert ".gallery-viewer-top-btn.focus-mode,\n.gallery-viewer-top-btn.focus-mode:hover," not in css

def test_light_theme_text_and_keyboard_actions():
    css = read("web/css/style.css")
    light = css.split('[data-theme="light"]',1)[1].split('}',1)[0]
    assert "--text-color:" in light
    assert ".hist-item:focus-within .hist-actions" in css
    assert ".plan-toggle { display: none; }" not in css

def test_watcher_interval_escaped():
    assert "escapeHtml(String(w.interval_minutes))" in read("web/js/script.js")

def test_jxl_auto_log_lines_do_not_toast():
    # the bottom-right "image -> x.jxl (tags, dates kept)" popup came from
    # unmapped-worker log lines falling through to showToast
    js = read("web/js/script.js")
    guard = js.index('=== "jxl-auto") return;')
    toast = js.index("showToast(hideFileNames(String(msg)))")
    assert guard < toast
    # notification toasts in general stay
    assert "function showToast" in js
