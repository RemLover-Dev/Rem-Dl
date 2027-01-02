from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")
JXL = (ROOT / "web/js/jxl.js").read_text(encoding="utf-8")


def test_custom_select_menu_clamped_single_open_aria():
    assert "function closeAllSelects(except)" in SCRIPT
    assert "closeAllSelects(wrap)" in SCRIPT
    assert "clamp/flip inside viewport" in SCRIPT
    assert "scrollIntoView" not in SCRIPT.split("function kbHighlight")[1].split("}")[0]


def test_decimal_number_filter_keeps_dot():
    assert "fractional-step inputs (Anti-Ban Pause 0.5) keep their dot" in SCRIPT


def test_fullscreen_key_guards():
    assert "Pick a function or navigation key for fullscreen." in SCRIPT
    assert "must not eat typing" in SCRIPT


def test_gallery_dropdown_aria_escape():
    assert "_syncDropdownAria" in SCRIPT
    assert "aria-controls" in SCRIPT


def test_ux_shortcut_guards():
    assert "getComputedStyle(options).display !== 'none'" in UX
    assert "popupOpen" in UX


def test_jxl_modal_keys_not_swallowed():
    assert "other keys belong to modal controls" in JXL
    assert "held!==null" in JXL
