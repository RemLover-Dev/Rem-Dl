from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STYLE = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")


def test_exact_dead_full_rules_removed_winners_kept():
    # cycle32 ponytail: 15 exact-selector fully-dead rules deleted
    # (every declaration overridden by a later same-selector rule in
    # load order style -> shell; fallback-risk rules kept).
    for dead in (
        ".tab-btn:hover { background: var(--tab-hover-bg); }",
        ".tab-btn:active { transform: scale(0.98); }",
        ".tab-content > h2 { margin-bottom: 32px; }",
        'input[type="checkbox"] { vertical-align: middle; }',
    ):
        assert dead not in STYLE
    # early frost block in shell.css was fully shadowed by the later
    # "frost, properly" block; only one copy of each winner remains
    assert "blur(28px)" not in SHELL
    assert "backdrop-filter: blur(12px) saturate(140%);" in SHELL  # glass winner, !important proven redundant cycle73
    assert ".gallery-tab, #Gallery { max-width: none !important; width: 100%; }" not in SHELL
    # winners still present
    assert ".tab-btn:hover" in SHELL
    assert ":root[data-surface=\"frost\"]" in SHELL
    assert "#Gallery, .gallery-tab" in SHELL


def test_custom_select_disabled_toggle_keeps_wrap_visible():
    script = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
    # forcing inline display:none on the native select made styleMo
    # mirror 'none' onto the wrap on any disabled/style toggle
    assert "do NOT set" in script
    assert "attributeFilter: ['style']" in script
    assert "attributeFilter: ['style', 'disabled']" not in script
    assert ".custom-select > select { display: none !important; }" in STYLE
