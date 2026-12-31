"""Cycle 22 pins: CSP tranches 1+2 (lookup-coupled + simple value handlers)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = (ROOT / "web/index.html").read_text(encoding="utf-8")
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")
JS = {p.name: p.read_text(encoding="utf-8") for p in (ROOT / "web/js").glob("*.js")}

EXPECTED_COUNTS = {
    "open-tab": 26,  # + Library tab (2026-12-31)
    "toggle-dropdown": 19,  # +1: All Stars filter (2026-12-31)
    "toggle-menu": 3,
    "select-sort": 4,  # + Most/Fewest Stars (2026-12-31)
    "select-history-sort": 2,
    "open-history-picker": 2,
    "theme-mode": 3,
    "surface-style": 3,
    "render-planning": 2,
    "history-search": 1,
    "enter": 13,  # cycle29 extensions repo input
}


def test_tranche_handlers_gone_from_index():
    for pat in ('onclick="openTab(', 'onclick="toggleDropdown(',
                'onclick="toggleMenu(', 'onclick="selectSort(',
                'onclick="selectHistorySort(', 'onclick="openHistoryPicker(',
                'onchange="changeThemeMode(', 'onchange="changeSurfaceStyle(',
                'renderPlanning()"', 'oninput="historySearchInput(',
                "onkeydown=\"if(event.key==='Enter')"):
        assert pat not in INDEX, pat
    for action, count in EXPECTED_COUNTS.items():
        assert INDEX.count(f'data-action="{action}"') == count, action

# Cycle 47: the <=53 inline-handler ceiling that lived here is retired —
# test_cycle23_csp_complete.py now asserts zero handlers (full on* list).


def test_no_onclick_attribute_parsing_remains():
    for name, src in JS.items():
        assert "getAttribute('onclick')" not in src, name
        assert 'getAttribute("onclick")' not in src, name
        assert "[onclick=" not in src, name
    # dropdown-button label lookups go through the delegated attributes
    assert JS["script.js"].count('[data-action="toggle-dropdown"][data-arg=') >= 14
    assert "dataset.arg === tabName" in JS["script.js"]
    assert "activeTabBtn.dataset.arg" in JS["appearance.js"]


def test_every_index_action_has_a_dispatcher_entry():
    dispatcher = set(re.findall(r"^        '([\w-]+)': \[", UX, re.M))
    used = set(re.findall(r'data-action="([\w-]+)"', INDEX))
    assert used <= dispatcher, used - dispatcher
    for action in EXPECTED_COUNTS:
        assert action in dispatcher, action


def test_enter_args_all_in_fixed_allowlist():
    allowlist = set(re.findall(r"^        (\w+): \(\) =>", UX, re.M))
    used = set(re.findall(r'data-action="enter" data-arg="(\w+)"', INDEX))
    assert used and used <= allowlist, used - allowlist
    assert 'data-action="enter" data-arg="addGalleryRoot" data-prevent="1"' in INDEX
    assert "event.key !== 'Enter'" in UX


def test_tab_and_dropdown_args_point_at_real_ids():
    for action in ("open-tab", "toggle-dropdown"):
        for arg in re.findall(rf'data-action="{action}" data-arg="([^"]+)"', INDEX):
            assert f'id="{arg}"' in INDEX, (action, arg)


def test_dispatcher_still_fixed_allowlist_no_eval():
    assert "eval(" not in UX
    assert "window[el" not in UX and "window[dataset" not in UX
    assert "ENTER_ACTIONS[el.dataset.arg]" in UX  # fixed table, not window
    for event_type in ("'click'", "'input'", "'change'", "'keydown'"):
        assert event_type in UX
