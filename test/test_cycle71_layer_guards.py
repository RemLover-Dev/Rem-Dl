"""Cycle 71: keyboard guards use the Escape layer map too.

Ctrl+A select-all, Delete, panel scrolling, Ctrl+S and the '/'
search shortcut each hand-rolled their own popup selector list;
Ctrl+A/Delete were missing custom-select, gallery dropdown and the
JXL modal, so they could fire behind those layers. All five guards
now ask _escAnyOpen/_escLayerOpen (cycle 69 map).
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")


def test_no_handrolled_popup_selector_lists_left():
    assert "querySelector('.custom-confirm-overlay," not in SCRIPT
    assert 'querySelector(".custom-confirm-overlay,' not in SCRIPT
    assert "querySelector('.custom-confirm-overlay," not in UX


def test_ctrl_a_and_delete_yield_to_all_layers():
    guard = ("_escAnyOpen('confirm', 'datePicker', 'ctx', 'colorPop', "
             "'customSelect', 'galleryDropdown', 'jxlModal')")
    assert SCRIPT.count(guard) == 2  # Ctrl+A and Delete


def test_ux_shortcuts_use_the_map():
    assert "_escLayerOpen('confirm')" in UX
    assert "_escAnyOpen('confirm', 'ctx', 'customSelect'" in UX
