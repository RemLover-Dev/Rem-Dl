from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")

def test_light_dark_islands_themed():
    for sel in (".queue-list", ".cs-menu", ".toast-item", ".gallery-select-bar"):
        assert sel in SHELL
    assert "background:var(--surface-2)" in SHELL
    assert '[data-theme="light"] select' in SHELL

def test_narrow_overflow_guards():
    assert "minmax(min(150px,100%),1fr)" not in SHELL  # JS owns gallery columns
    assert "minmax(min(230px,100%),1fr)" in SHELL
    assert ".field-row{flex-wrap:wrap}" in SHELL
    assert "max-width:min(340px,92vw)" in SHELL

def test_touch_targets():
    assert "min-height:44px" in SHELL

def test_mouse_only_controls_keyboard():
    assert "el.tabIndex = 0" in UX
    assert "setAttribute('role', 'button')" in UX
    assert "event.key !== 'Enter'" in UX

def test_shadowed_css_removed():
    assert "minmax(210px" not in SHELL
    assert "padding: 16px 18px 14px" not in SHELL
