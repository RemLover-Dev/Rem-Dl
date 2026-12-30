"""Gallery grid must never scroll inside itself (Hanekawa, 2026-12-30).

Root cause was measureGalleryLayout guessing the grid gap from window
width (8/10px) while shell.css sets 12px, so every page rendered a few
px taller than the panel and #galleryGrid grew a scrollbar. The layout
now measures the computed gap/padding, floors the row height, and the
grid is overflow:hidden as the hard guarantee.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "web" / "css" / "style.css").read_text(encoding="utf-8")
JS = (ROOT / "web" / "js" / "script.js").read_text(encoding="utf-8")


def test_gallery_grid_overflow_hidden_no_scrollbar():
    block = CSS.split("#galleryGrid {", 1)[1].split("}", 1)[0]
    assert "overflow: hidden" in block
    assert "overflow-y: auto" not in block
    assert "#galleryGrid::-webkit-scrollbar" not in CSS


def test_gallery_layout_measures_computed_gap():
    measure = JS.split("function measureGalleryLayout()", 1)[1]
    measure = measure.split("function applyGalleryLayout", 1)[0]
    assert "parseFloat(cs.rowGap)" in measure
    # the old window-width gap guess must not come back
    assert "3840 ? 14" not in measure
    # fractional track heights round up per row and spill the last row
    assert "Math.floor((availH" in measure
