"""Cycle 37: deep style/shell re-audit + a11y pins."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")
STYLE = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
INDEX = (ROOT / "web/index.html").read_text(encoding="utf-8")
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")
JXL = (ROOT / "web/js/jxl.js").read_text(encoding="utf-8")


def test_gallery_columns_js_owned():
    # revert 373c85a reintroduced this; !important beat JS inline columns
    assert "minmax(min(150px,100%),1fr)" not in SHELL


def test_frost_primary_button_theme_vars():
    assert "color:var(--btn-start-text)" in SHELL  # !important proven redundant cycle73
    assert "--btn-start-bg: #004d4d" in STYLE  # light override
    assert "background-color:var(--frost-soft)!important" in SHELL  # chevron survives


def test_console_clear_button_clearance():
    assert ".console-wrapper .console-log{padding-top:48px}" in SHELL


def test_dead_badge_and_lang_rules_gone():
    assert "gallery-card-badge" not in STYLE
    assert "gallery-card-badge" not in SCRIPT
    assert ":lang(ja)" not in STYLE


def test_headings_and_labels():
    assert INDEX.count("<h1>") == 1
    assert '<h2 class="u-visually-hidden">Gallery</h2>' in INDEX
    assert 'for="nekosapiTag"' not in INDEX  # hidden input is not labelable
    assert 'for="nekoCat"' not in INDEX
    assert INDEX.count('for="exGif"') == 1


def test_status_live_regions_and_dot_names():
    for el in ("colorSaveStatus", "wpSaveStatusUI", "pixivTokenStatus", "notifStatus"):
        assert f'id="{el}" role="status"' in INDEX
    assert "unread)`" in SCRIPT  # notif button name carries count
    assert "__syncSettingsLabel" in UX and "__syncSettingsLabel" in JXL
    assert 'aria-pressed' in SCRIPT  # viewer favourite state


def test_custom_select_trigger_purpose():
    assert "syncTriggerName" in SCRIPT
    assert "_syncDropdownAria();\n    function toggleDropdown" in SCRIPT
