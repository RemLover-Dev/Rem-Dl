from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
INDEX = (ROOT / "web/index.html").read_text(encoding="utf-8")
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")

def test_inline_style_count_ratchet():
    # cycle27: 442 -> 261 (non-display tranche); only decreases
    assert INDEX.count('style="') <= 141

def test_utility_layer_present():
    # u-va-icon retired by the .icon system
    for cls in ("u-flex1", "u-pt8", "u-w80", "u-mt0",
                "u-ai-start", "u-check18", "u-label-dim", "u-col-start4"):
        assert f".{cls}.{cls}.{cls}" in SHELL
        assert cls in INDEX

def test_display_state_still_inline():
    # cycle28: display tranche landed — initial hidden state is the
    # .u-hidden class and visibility reads use computed display
    assert INDEX.count("display: none") == 0
    assert 'class="tab-content u-hidden"' in INDEX

SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")
STYLE = (ROOT / "web/css/style.css").read_text(encoding="utf-8")

def test_dead_selects_fixed():
    # change-only derived from element type, not a name list that
    # omitted savePerformanceMode/loadTagExcludes/toggleGifExclusion
    assert "el.tagName === 'SELECT'" in UX
    assert "changeOnly.includes" not in UX

def test_subpath_urls():
    assert "withBase(`/api/gallery/file/" in SCRIPT
    assert "withBase(`/api/pixiv/notif_thumb" in SCRIPT
    assert "withBase(src.thumbRoute" in SCRIPT

def test_history_scroll_and_enter():
    assert "imgHistFiltered = filteredImageHistory(); appendHistoryRows" in SCRIPT
    assert "zeroTag: 'zero'" not in SCRIPT
    assert "function escJs" not in SCRIPT

def test_label_scan_scoped():
    assert "pendingRoots" in UX
    assert "labelAll(document); });" not in UX

def test_contrast_fixes():
    assert ".custom-select .cs-item{color:var(--text-color)}" in SHELL
    assert "minmax(230px, 1fr)) !important" not in SHELL
    # cycle 68: subtle 1px theme-matched keyboard ring, no mouse ring
    assert "outline: 1px solid color-mix(in srgb, var(--title-color) 60%, transparent) !important" in STYLE
    assert ".action-btn:disabled" in SHELL
