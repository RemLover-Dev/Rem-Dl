"""Glow corners + viewer glass panel (Hanekawa 2026-12-31).

Square corner noise on the gallery card glow: the card's own hover/
selected shadow still used positive spread (0 0 18px 2px) after the
negative-spread recipe landed for buttons, and the ::after ambient
shadow was clipped by the card's overflow:hidden, so the spread
plateau was the only outer glow — a square second arc at corners.

Expanded tags panel solid while the collapsed bar was glass: the
hover/pin rule repainted it rgba(15,18,25,.98) at higher specificity
than the glass rule. Glass values are the kwin-effects-glass default
recipe translated to CSS (see NOTICE.md).
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STYLE = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")


def test_no_positive_spread_glow_anywhere():
    # A blurred shadow with positive spread (0 0 <blur> <spread>0)
    # draws a hard plateau arc outside rounded corners. Tight rings
    # (blur 0) are exempt: they are meant to be a crisp ring.
    for name, css in (("style.css", STYLE), ("shell.css", SHELL)):
        bad = re.findall(r"box-shadow:[^;}]*\b0 0 [1-9]\d*px [1-9]\d*px", css)
        assert not bad, f"{name}: positive-spread glow {bad}"


def test_gallery_card_glow_on_card_not_clipped_pseudo():
    # Ambient glow on the card itself (overflow:hidden clips ::after's
    # outer shadow); ::after keeps only the inset ring.
    assert STYLE.count(
        "box-shadow: 0 0 14px -2px color-mix(in srgb, var(--title-color) 55%, transparent);"
    ) == 2  # hover + selected
    after = SHELL.split(".gallery-card::after{", 1)[1].split("}", 1)[0]
    assert "inset 0 0 0 2px var(--title-color)" in after
    assert "0 0 16px" not in after


def test_expanded_tags_panel_is_glass_like_collapsed_bar():
    assert "rgba(15, 18, 25, 0.98)" not in STYLE
    for sel in (".gallery-viewer-meta:hover", ".gallery-viewer-meta.menu-pin",
                ".gallery-viewer-meta.band-pin"):
        assert sel in SHELL.split("Expanded tags panel is the same glass", 1)[1]
    # lite effects / reduced transparency: near-solid fallback, since
    # backdrop-filter is killed there and tint alone is unreadable
    assert ':root:not([data-effects="full"]) .gallery-viewer-meta:hover' in SHELL
    assert "prefers-reduced-transparency" in SHELL


def test_glass_tokens_match_kwin_default_recipe():
    # kwin-effects-glass defaults: BlurStrength 6/15 every region +
    # finetune 3 -> dual-Kawase sigma ~15px; saturation compensation
    # 1.18 + 0.13*0.89 = 1.30; brightness/contrast 1.0 (no dimming).
    for tier in ("chip", "dock", "panel"):
        assert f"--glass-{tier}:blur(15px) saturate(1.3);" in SHELL
    assert "brightness(" not in SHELL.split("--glass-chip", 1)[1].split(";", 3)[0]
    # neutral dark tint fill carries readability (adaptive shader
    # tint follows the image; CSS fallback has no plum cast)
    assert "rgb(18 18 20/.66)" in SHELL
    notice = (ROOT / "NOTICE.md").read_text(encoding="utf-8")
    assert "kwin-effects-glass" in notice


def test_card_edge_is_single_not_double():
    # Dim teal border arc outside the bright inset ring read as two
    # parallel edges; border now matches the ring colour exactly and
    # the button/pill recipe has no tight outer ring second arc.
    cards = STYLE.split(".gallery-card.selected {", 1)[1].split(".gallery-card .gallery-card-select", 1)[0]
    assert cards.count("border-color: var(--title-color);") == 2
    assert "rgba(45, 212, 191, 0.55)" not in STYLE
    recipe = SHELL.split(".action-btn:hover,.gallery-dropdown-btn:hover{", 1)[1].split("}", 1)[0]
    assert "0 0 0 1px" not in recipe
