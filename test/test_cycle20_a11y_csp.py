"""Cycle 20 pins: a11y auto-labeler, CSP delegation subset, dead CSS."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = (ROOT / "web/index.html").read_text(encoding="utf-8")
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")


def test_converted_handlers_are_gone_from_index():
    for pat in ("toggleDropdownCheck(this, event)", "toggleWorker('",
                "clearLog('", "updateLiveColor('"):
        assert pat not in INDEX, pat
    assert INDEX.count('data-action="dropdown-check"') >= 50
    assert INDEX.count('data-action="toggle-worker"') == 17
    assert INDEX.count('data-action="clear-log"') == 17
    assert INDEX.count('data-action="live-color"') == 10


def test_inline_handler_count_only_shrinks():
    handlers = re.findall(r'\bon(?:click|change|input|keydown|keyup|submit|blur|focus)="', INDEX)
    assert len(handlers) <= 126  # cycle 20 baseline; see docs/CSP_INLINE_PLAN.md


def test_dispatcher_is_fixed_allowlist_no_eval():
    assert "const ACTIONS = {" in UX
    assert "eval(" not in UX and "window[el" not in UX and "window[dataset" not in UX.replace("window[dataset] lookup", "")
    for action in ("dropdown-check", "toggle-worker", "clear-log", "live-color"):
        assert f"'{action}':" in UX


def test_a11y_labeler_present_and_conservative():
    assert "function labelControl" in UX
    assert "aria-labelledby" in UX  # existing names win
    assert "el.type === 'hidden'" in UX
    assert "MutationObserver" in UX  # dynamic controls get names too


def test_dead_css_block_removed():
    shell = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")
    # 980px settings-grid rule was fully covered by the later 1100px rule
    assert shell.count("#Customize .settings-cards-grid { grid-template-columns: 1fr; }") == 1  # only the 1100px rule
    assert "@media (max-width: 1100px)" in shell
