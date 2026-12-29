"""Cycle 42: layered Escape, context-menu focus, custom-select
aria-activedescendant, date-picker focus trap, ponytail deletions."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
CTX = (ROOT / "web/js/contextmenu.js").read_text(encoding="utf-8")
SEL = (ROOT / "web/js/selection.js").read_text(encoding="utf-8")
PLAN = (ROOT / "web/js/planning.js").read_text(encoding="utf-8")
JXL = (ROOT / "web/js/jxl.js").read_text(encoding="utf-8")
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")
APPEAR = (ROOT / "web/js/appearance.js").read_text(encoding="utf-8")
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")


def test_layered_escape_guards():
    assert "function _topEscLayerOpen()" in SCRIPT
    assert "function _escBail(e)" in SCRIPT
    # select-mode and viewer yield to higher layers, then own the press
    assert SCRIPT.count("if (_topEscLayerOpen()) return;") >= 1
    assert "if (e.key === 'Escape' && (_escBail(e) || _topEscLayerOpen())) return;" in SCRIPT
    assert "_topEscLayerOpen()) ||" in SEL
    # planning modal: SIP, not SP, and closes select via central helper
    assert "openSel._csClose" in PLAN
    assert "e.stopImmediatePropagation();\n                if (openSel._csClose)" in PLAN
    # jxl yields to confirm overlay; color popover answers Escape itself
    assert "document.querySelector('.custom-confirm-overlay'))return" in JXL
    assert "pop._esc" in APPEAR
    # nav filter only eats Escape when it has text to clear
    assert "event.key === 'Escape' && navFilter.value" in UX
    # queue position edit does not also close the queue list
    assert "pos.value = String(n + 1); chip.focus();" in SCRIPT  # cycle45: blur stranded focus on body
    assert SCRIPT.count("e.stopPropagation(); pos.value") == 1


def test_context_menu_focus():
    assert "target.focus({ preventScroll: true })" in CTX  # cycle45: pre-focus restore
    assert "_ctxInvoker.tabIndex = -1;" in CTX
    assert "const stranded = _ctxMenus.find" in CTX
    assert "closeContextMenu(false);" in CTX  # click-away natural focus
    assert "startsWith(e.key.toLowerCase())" in CTX  # typeahead


def test_custom_select_activedescendant():
    assert "trigger.setAttribute('role', 'combobox');" in SCRIPT
    assert "trigger.setAttribute('aria-controls', menu.id);" in SCRIPT
    assert "item.id = menu.id + '-opt-' + i;" in SCRIPT
    assert "trigger.setAttribute('aria-activedescendant', items[kbIndex].id);" in SCRIPT
    assert "wrap._csClose = kbClose;" in SCRIPT
    assert "trigger.removeAttribute('aria-activedescendant');" in SCRIPT
    assert "if (e.key === 'Tab' && open) { kbClose(); return; }" in SCRIPT
    assert "item.onpointerenter" in SCRIPT
    assert "opt.disabled" in SCRIPT


def test_date_picker_trap():
    assert 'el.className = "hp-picker";' in SCRIPT
    assert 'el.setAttribute("aria-modal", "true");' in SCRIPT
    assert 'btn.setAttribute("aria-expanded", "true");' in SCRIPT
    assert 'btn.setAttribute("aria-expanded", "false");' in SCRIPT
    trap = SCRIPT.split("hp.onKey = (e) => {")[1].split("hp.onResize")[0]
    assert 'e.key === "Tab"' in trap
    assert "e.stopImmediatePropagation(); historyPickerClose();" in trap
    # month/year pick focus fallback
    assert '[data-action="hp-view"][data-arg="months"]' in SCRIPT


def test_ponytail_deletions():
    assert ".action-btn,.gallery-dropdown-btn{padding:0 18px" not in SHELL
    assert "const esc = (x)" not in SCRIPT
    assert "const pickCell = (label, pickAction" in SCRIPT
