"""Frost unification tranche: one material, blur only on large surfaces."""
from pathlib import Path

CSS = (Path(__file__).resolve().parents[1] / "web/css/shell.css").read_text(encoding="utf-8")
TRANCHE = CSS.split("Frost tranche (visible unification)", 1)[1]


def test_frost_tokens_and_single_control_size():
    for token in ("--frost:", "--frost-soft:", "--ctl-h:40px", "--ctl-r:12px", "--card-r:18px"):
        assert token in TRANCHE


def test_blur_only_on_large_surfaces_not_controls():
    assert "backdrop-filter:blur(16px) saturate(150%)!important" in TRANCHE
    # controls share the tint but carry no private backdrop blur
    assert TRANCHE.count("backdrop-filter:none!important") >= 3


def test_gallery_toolbar_and_customize_join_material():
    assert ".gallery-toolbar" in TRANCHE
    assert '#Customize .theme-mode-group input[type="radio"]' in TRANCHE
    assert "appearance:none" in TRANCHE
