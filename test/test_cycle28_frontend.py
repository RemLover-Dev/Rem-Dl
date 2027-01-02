import re
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
INDEX = (ROOT / "web/index.html").read_text(encoding="utf-8")
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")

def test_display_tranche_ratchet():
    # cycle28: 261 -> 141 style attrs; only decreases
    assert INDEX.count('style="') <= 141
    assert INDEX.count("display: none") == 0
    assert INDEX.count("display:none") == 0
    for cls in ("u-hidden", "u-right0",  # u-block retired by .icon "u-w175",
                "u-col-gap5-mt10", "u-row-between12", "u-col-gap4",
                "u-row-gap6-rel", "u-col-center5", "u-row-center8-ptr"):
        assert f".{cls}.{cls}.{cls}" in SHELL
        assert cls in INDEX

def test_visibility_reads_computed():
    # initial hidden state is class-based; reads that can run before
    # any JS inline write must not trust inline '' as visible
    assert "const displayOf" in SCRIPT
    for bad in ("tab.style.display ===", "tab.style.display !==",
                "viewer.style.display ===", "viewer.style.display !==",
                "gal.style.display", "histTab.style.display",
                "canvas.style.display ==="):
        assert bad not in SCRIPT

def test_label_for_coverage():
    labels = re.findall(r"<label[^>]*>", INDEX)
    with_for = [t for t in labels if "for=" in t]
    assert len(with_for) >= 90
    ids = set(re.findall(r'\bid="([^"]+)"', INDEX))
    for t in with_for:
        assert re.search(r'for="([^"]+)"', t).group(1) in ids

def test_custom_select_keyboard():
    for needle in ("aria-haspopup", "aria-expanded", "role', 'listbox'",
                   "role', 'option'", "kbHighlight", "ArrowDown",
                   "Home", "Escape", "typeBuf", "kb-active"):
        assert needle in SCRIPT
    assert ".cs-item.kb-active" in SHELL

def test_dead_css_removed():
    assert ".u-mt10" not in SHELL
    # fully shadowed early wp-bg opacity trio gone, later rules stay
    assert SHELL.count("\n.wp-bg { opacity:") == 1
