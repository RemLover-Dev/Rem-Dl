"""Cycle 69: one Escape layer map; one autosuggest click-away registry.

Escape handlers used to hand-roll selector lists that drifted apart:
a context menu over the JXL compare modal closed the modal instead
of the menu, and the color popover ignored the JXL modal, queue list
and autosuggest layers above it. All handlers now ask the named
_ESC_LAYERS map via _escAnyOpen/_escLayerOpen.

Autosuggest click-away was a hardcoded id list (setupAutosuggest
boxes) plus a per-box listener (initAutosuggest boxes); the list had
already drifted from the boxes created. Both engines now register
with registerSuggestBox and share one document click handler.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
APPEARANCE = (ROOT / "web/js/appearance.js").read_text(encoding="utf-8")
JXL = (ROOT / "web/js/jxl.js").read_text(encoding="utf-8")
SELECTION = (ROOT / "web/js/selection.js").read_text(encoding="utf-8")


def test_escape_layer_map_is_the_single_source():
    assert "const _ESC_LAYERS = {" in SCRIPT
    for name in ("confirm", "ctx", "customSelect", "galleryDropdown",
                 "colorPop", "datePicker", "queueList", "jxlModal"):
        assert f"{name}:" in SCRIPT
    assert "function _escAnyOpen(...names)" in SCRIPT
    # _topEscLayerOpen is defined in terms of the map, not selectors
    top = SCRIPT.split("function _topEscLayerOpen()")[1].split("}")[0]
    assert "_escAnyOpen(" in top
    assert "querySelector" not in top


def test_escape_handlers_use_the_map_not_selector_lists():
    # JXL modal yields to a context menu / dropdown / popover above it
    assert "_escAnyOpen('customSelect','confirm','ctx'" in JXL
    # color popover yields to JXL modal, queue list, autosuggest
    assert "'jxlModal','queueList','autosuggest'" in APPEARANCE
    # history date picker yields to selects/dropdowns/popovers above it
    assert "_escAnyOpen('confirm', 'ctx', 'customSelect'" in SCRIPT
    # tag selection and viewer go through the map too
    assert "_escAnyOpen('ctx', 'confirm', 'jxlModal')" in SELECTION
    assert "_escAnyOpen('ctx', 'jxlModal')" in SCRIPT
    # the old drifted selector lists are gone
    assert "'.custom-confirm-overlay, .custom-select.open, .hp-picker" not in APPEARANCE
    assert "modal.querySelector('.custom-select.open')" not in JXL


def test_autosuggest_click_away_registry():
    assert "function registerSuggestBox(input, dropdown, closeFn)" in SCRIPT
    # both engines register; neither keeps its own click-away
    assert SCRIPT.count("registerSuggestBox(input, dropdown, close)") == 2
    # hardcoded id list is gone
    assert "eshuushuuAutosuggest\", \"nekosiaAutosuggest" not in SCRIPT
    assert "let dropdowns = [" not in SCRIPT
    # setupAutosuggest shares one close() for Tab/Escape/click-away:
    # it bumps the seq so a late response cannot reopen a dismissed list
    setup = SCRIPT.split("function setupAutosuggest")[1].split(
        "// ponytail: a box showing spaces")[0]
    assert "function close() {" in setup
    assert setup.count("close();") >= 2  # Tab/Escape-closed and Escape-open
