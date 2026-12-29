"""Cycle 38: tag-pill roving tabindex, narrow video bar."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")


def test_tag_pills_roving_tabindex_and_arrows():
    # one tab stop per pill group; arrows/Home/End walk it
    assert "pillGroups" in UX
    assert "p.tabIndex = p === current ? 0 : -1" in UX
    assert "el.classList.contains('g-tag-pill')" in UX
    assert ".g-tag-pill[data-action]:focus-visible" in SHELL


def test_video_controls_fit_narrow_viewport():
    assert "@media (max-width:420px)" in SHELL
    assert ".gallery-video-ctrls{width:calc(100vw - 24px)" in SHELL
