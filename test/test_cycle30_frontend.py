from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = (ROOT / "web/index.html").read_text(encoding="utf-8")
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")
STYLE = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
PLANNING = (ROOT / "web/js/planning.js").read_text(encoding="utf-8")


def test_extensions_panel_present():
    # landed cycle29 panel; cycle30 keeps it pinned
    assert 'id="extensionsList"' in INDEX
    for field in ("quarantined", "integrity", "verified"):
        assert field in SCRIPT


def test_light_contrast_leftovers():
    assert '[data-theme="light"] .autosuggest-item:hover' in SHELL
    assert '[data-theme="light"] ::selection{color:#ffffff}' in SHELL
    # dark light-theme select island deleted (shell themes bg/color)
    assert '[data-theme="light"] select { color: #ffffff' not in STYLE


def test_touch_and_narrow_leftovers():
    assert "@media (pointer:coarse)" in SHELL
    assert ".tab-group-title{min-height:44px" in SHELL
    assert "min-width:min(260px,100%)" in PLANNING
    assert "min-width: min(220px,100%)" in INDEX
    assert ".gallery-dropdown-menu{max-height:min(70dvh,480px)" in SHELL
    assert ".cs-menu{max-height:min(250px,60dvh)}" in SHELL
