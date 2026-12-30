"""Cycle 68: no focus ring on mouse click; subtle keyboard ring.

The bright teal outline around every clicked button (viewer eye
button screenshot) came from .gallery-viewer-top-btn:focus plus the
2px solid title-color :focus-visible rules. Mouse/programmatic focus
now draws nothing; keyboard focus keeps a 1px theme-matched ring.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")
STYLE = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
ALL = SHELL + STYLE


def test_no_ring_on_mouse_focus():
    assert "button:focus:not(:focus-visible)" in SHELL
    assert "[tabindex]:focus:not(:focus-visible)" in SHELL
    assert "outline: none !important" in SHELL
    # viewer top buttons must not outline on plain :focus (mouse click)
    assert ".gallery-viewer-top-btn:focus," not in STYLE
    assert ".gallery-viewer-top-btn:focus {" not in STYLE


def test_keyboard_ring_subtle_and_consistent():
    # no bright 2px solid ring anywhere
    assert not re.search(r"outline:\s*2px solid var\(--(title|accent)-color\)", ALL)
    # the one ring style, theme-matched via --title-color
    assert ALL.count("color-mix(in srgb, var(--title-color) 45%, transparent)") >= 3
    assert ":focus-visible {" in SHELL
