"""Icon system: every inline SVG is .icon, glyphs are drawn not typed."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
SOURCES = [WEB / "index.html", *sorted((WEB / "js").glob("*.js"))]
CSS = (WEB / "css/shell.css").read_text(encoding="utf-8")


def test_every_inline_svg_uses_icon_class():
    for f in SOURCES:
        for m in re.finditer(r"<svg([^>]*)>", f.read_text(encoding="utf-8")):
            attrs = m.group(1)
            if "viewBox" not in attrs:  # data-URI placeholders
                continue
            assert 'class="icon' in attrs, (f.name, attrs[:80])
            assert 'aria-hidden="true"' in attrs and 'focusable="false"' in attrs
            assert "width=" not in attrs and "height=" not in attrs
            assert "style=" not in attrs


def test_icon_css_normalizes_size_and_stroke_per_grid():
    assert ".icon{width:1.125em;height:1.125em" in CSS
    for grid, width in (("14", "1.4"), ("16", "1.6"), ("24", "2"), ("48", "4")):
        assert f'.icon[data-grid="{grid}"]' in CSS
        assert f"stroke-width:{width}" in CSS
    assert "button:has(>.icon)" in CSS


def test_no_text_glyph_icons_left():
    banned = "▼✕▶✔♪♫🎬▾›«»‹›○"  # ⚠ stays only in the input-sanitizing regex
    for f in SOURCES:
        text = f.read_text(encoding="utf-8")
        # comments may mention the old glyphs; rendered strings may not
        code = re.sub(r"//[^\n]*", "", text)
        for glyph in banned:
            assert glyph not in code, (f.name, glyph)


def test_icon_files_current_color_no_fixed_size():
    for f in sorted((WEB / "icons").glob("*.svg")):
        text = f.read_text(encoding="utf-8")
        assert "#000000" not in text, f.name
        head = re.search(r"<svg[^>]*>", text).group(0)
        assert "width=" not in head and "height=" not in head, f.name
