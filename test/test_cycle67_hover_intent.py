"""Cycle 67: context-menu submenu hover intent.

With a submenu open, crossing a sibling row diagonally toward it used
to instantly tear the submenu down or swap it. The switch now needs
the pointer to rest on the row; first open stays instant.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CTX = (ROOT / "web/js/contextmenu.js").read_text(encoding="utf-8")


def test_hover_intent_delay_and_guards():
    assert "function _ctxHoverIntent(row, action)" in CTX
    # no deeper menu open -> instant (first submenu must not lag)
    assert "if (!_ctxMenus.some(m => m._depth > row._depth)) { action(); return; }" in CTX
    # resting on the row that owns the open submenu is a no-op
    assert "if (_ctxMenus.some(m => m._parentRow === row)) return;" in CTX
    # switch fires only if the pointer is still resting there
    assert "row.matches(':hover')" in CTX
    assert "}, 250);" in CTX


def test_hover_intent_wired_and_cancelled():
    # leaf, submenu and disabled rows all route through intent
    assert CTX.count("_ctxHoverIntent(row, () =>") == 3
    # leaving the row cancels the pending switch
    assert "_ctxHoverRow === row) _ctxCancelHover()" in CTX
    # close/open/click paths cancel any pending switch
    assert CTX.count("_ctxCancelHover()") >= 6


def test_close_deeper_refocuses_surviving_ancestor():
    # focus >=2 levels deep must not refocus a row being torn down
    assert "m._parentRow._depth === depth" in CTX
