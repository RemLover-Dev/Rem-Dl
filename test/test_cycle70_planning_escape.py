"""Cycle 70: planning modal Escape actually closes the modal.

planModal overlays reuse the .custom-confirm-overlay class, and the
Escape handler yielded whenever that selector matched anything — it
always matched the modal's own overlay, so Escape never reached the
close handler and planning modals were un-Escapeable. The handler now
yields only to an overlay opened above it (later in document order):
a confirm stacked over a planning modal still eats the press, and a
stacked planning modal's top entry still owns it.

The nav filter also gets the shared _escBail guard every other
Escape handler has (IME composition / key repeat / modifiers).
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLAN = (ROOT / "web/js/planning.js").read_text(encoding="utf-8")
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")


def test_planning_escape_yields_only_to_later_overlay():
    assert "overlays.indexOf(ov) < overlays.length - 1" in PLAN
    # the self-matching plain selector yield is gone
    assert "if (document.querySelector('.custom-confirm-overlay')) return;" not in PLAN
    # top-of-stack ownership and select-first peeling stay
    assert "planModalStack[planModalStack.length - 1] === entry" in PLAN
    assert "openSel._csClose" in PLAN


def test_nav_filter_escape_bails_like_the_rest():
    assert "_escBail(event)" in UX
