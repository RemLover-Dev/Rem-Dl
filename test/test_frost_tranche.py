"""Frost unification tranche: one material, blur only on large surfaces."""
from pathlib import Path

CSS = (Path(__file__).resolve().parents[1] / "web/css/shell.css").read_text(encoding="utf-8")
TRANCHE = CSS.split("Frost tranche (visible unification)", 1)[1]


def test_frost_tokens_and_single_control_size():
    for token in ("--frost:", "--frost-soft:", "--ctl-h:40px", "--ctl-r:12px", "--card-r:18px"):
        assert token in TRANCHE


def test_blur_only_on_large_surfaces_not_controls():
    # popovers over content keep a gentle backdrop blur
    assert "backdrop-filter:blur(14px) saturate(120%);" in TRANCHE  # !important proven redundant cycle73
    # controls share the tint but carry no private backdrop blur
    assert TRANCHE.count("backdrop-filter:none!important") >= 3


def test_frost_smooth_no_wavy_double_blur():
    # Wavy/contour frost: wallpaper scaled + blurred + saturated, then
    # large surfaces backdrop-blurred again at saturate(150%) under a
    # diagonal gradient. One blur at the wallpaper layer only, flat
    # tint on large surfaces, no transform scale, noise dither.
    # cycle41: pin the live !important deband rule (the shadowed
    # non-!important duplicate was deleted as zero-diff)
    assert "inset:0!important;transform:translateZ(0)!important;opacity:1!important" in TRANCHE
    assert "filter:blur(18px) brightness(1) saturate(1)!important" in TRANCHE
    assert "blur(16px) saturate(150%)" not in TRANCHE
    assert "background:linear-gradient(150deg" not in TRANCHE
    # anti-banding: mpv-style deband shader renders the wallpaper
    # itself (appearance.js, anime preset 4/35/16/4, blue-noise final
    # dither); the be471e7 grain overlay was visible grain and is gone
    assert ".wp-deband{" in TRANCHE
    assert ".deband-noise" not in TRANCHE
    appearance = (Path(__file__).resolve().parents[1] / "web/js/appearance.js").read_text(encoding="utf-8")
    assert "renderWallpaperDeband" in appearance
    assert "_WP_DEBAND = { iterations: 4, threshold: 35, range: 16, grain: 4 }" in appearance
    assert "_debandTileFor" not in appearance
    large = TRANCHE.split("large surfaces: flat tint", 1)[1].split("popovers float", 1)[0]
    assert "background:var(--frost)!important" in large
    assert "backdrop-filter:none!important" in large
    # lite effects: popovers lose backdrop blur, go more opaque
    assert ':root:not([data-effects="full"])[data-surface="frost"] .cs-menu' in TRANCHE


def test_gallery_toolbar_and_customize_join_material():
    assert ".gallery-toolbar" in TRANCHE
    assert '#Customize .theme-mode-group input[type="radio"]' in TRANCHE
    assert "appearance:none" in TRANCHE


def test_segmented_radio_dot_grow_animation_kept_and_fixed():
    # The dot-grow animation stays, but animates background-size (which
    # interpolates) instead of swapping gradient images under
    # transition:all (which looked stuck); no ::after dot (does not render
    # on radio inputs in every engine), no stacked box-shadow ring.
    assert "background-size .18s ease" in TRANCHE
    assert "center/0 0 no-repeat" in TRANCHE
    assert "background-size:100% 100%" in TRANCHE
    assert 'input[type="radio"]::after' not in TRANCHE


def test_frost_corners_smooth():
    # Blurred inset highlight (hard 0-blur line steps along the arc).
    # Hanekawa 2026-12-30 edge sweep: padding-box clip hard-clips the
    # tint inside the border, so corners stair-step like the saturated
    # buttons did; no padding-box clip on frost surfaces/controls.
    assert "--frost-hi:inset 0 1px 1px" in TRANCHE
    assert "background-clip:padding-box" not in TRANCHE
    # Hanekawa 2026-12-30: corners still traced a light outline; the
    # dark frost border/highlight are halved so no ring is drawn.
    assert "--frost-line:rgba(255,255,255,.07)" in TRANCHE
    assert "--frost-hi:inset 0 1px 1px rgba(255,255,255,.05)" in TRANCHE


def test_gallery_black_background_and_no_stray_low_priority():
    # Gallery failed to load: a stray `if (lowPriority)` copied into
    # pumpGalleryThumbnails (no such variable there) threw ReferenceError
    # on every thumbnail pump. lowPriority belongs to preloadViewerRaster.
    script = (Path(__file__).resolve().parents[1] / "web/js/script.js").read_text(encoding="utf-8")
    pump = script.split("function pumpGalleryThumbnails()")[1].split("\nfunction ")[0]
    assert "lowPriority" not in pump
    preload = script.split("function preloadViewerRaster(url, lowPriority)")[1].split("\nfunction ")[0]
    assert "image.fetchPriority = 'low'" in preload
    # solid black gallery background restored (light theme keeps surface)
    assert ".gallery-tab{background:#000}" in CSS


def test_progressbars_and_unique_worker_button_names():
    import pathlib, re
    root = pathlib.Path(__file__).resolve().parent.parent
    html = (root / "web/index.html").read_text(encoding="utf-8")
    js = (root / "web/js/script.js").read_text(encoding="utf-8")
    # every static download fill is a progressbar; JS keeps valuenow in sync
    assert html.count('role="progressbar"') == html.count('class="progress-bar-fill dl-fill"')
    assert "function setProgressFill" in js and 'aria-valuenow' in js
    # no duplicate bare START/Clear accessible names across worker tabs
    starts = re.findall(r'aria-label="Start ([^"]+) download"', html)
    clears = re.findall(r'aria-label="Clear ([^"]+) log"', html)
    assert len(starts) == len(set(starts)) >= 16
    assert len(clears) == len(set(clears)) >= 16


def test_reset_ring_red_family_glow_kept_and_pending_submit_state():
    # Danger surroundings: border/ring pink-family, no white-mixed border
    # or white frost highlight; pink glow (all red buttons pink).
    stop = TRANCHE.split('.action-btn.stop-btn,', 1)[1].split('}', 1)[0]
    assert "var(--btn-stop-bg)" in stop
    assert "#e05252" not in stop and "#c0392b" not in stop
    assert "#ffffff" not in stop and "var(--frost-hi)" not in stop
    assert "0 8px 30px" not in stop  # glow hover-only symmetric now
    assert "background-clip:padding-box" not in stop  # hard clip stair-steps the edge
    # pending START/Add-to-queue ack is visible, not a silent ignored click
    js = (Path(__file__).resolve().parents[1] / "web/js/script.js").read_text(encoding="utf-8")
    assert "function _setWorkerSubmitPending" in js
    assert js.count("_setWorkerSubmitPending(workerName, false)") == 2
    assert 'btn.setAttribute("aria-busy", "true")' in js


def test_stale_lanczos_worker_job_never_queues_ahead_of_current():
    js = (Path(__file__).resolve().parents[1] / "web/js/viewer.js").read_text(encoding="utf-8")
    assert "_viewerLanczosWorkerBusy = jobId" in js
    assert "if (_viewerLanczosWorker && _viewerLanczosWorkerBusy) terminateViewerLanczosWorker();" in js


def test_all_danger_buttons_pink():
    # Hanekawa 2026-12-30: every red button pink like Reset
    # (--btn-stop-bg #ff9ff3 on main): STOP, delete, clear, cancel,
    # uninstall, confirm. No danger red left in the CSS.
    html = (Path(__file__).resolve().parents[1] / "web/index.html").read_text(encoding="utf-8")
    assert html.count('class="action-btn reset-btn"') == 2
    assert 'class="action-btn stop-btn"' in html
    assert ".action-btn.stop-btn,:root" in CSS or ".stop-btn," in CSS
    assert "var(--btn-stop-bg)" in CSS and "var(--btn-stop-text)" in CSS
    assert "#e05252" not in CSS and "#c0392b" not in CSS
    assert "224,82,82" not in CSS and "224, 82, 82" not in CSS


def test_saturated_buttons_no_white_ring():
    # Hanekawa 2026-12-30: white ring around Add to queue. Frost primary
    # and Reset borders were fill mixed 38% toward white plus a white
    # inset highlight; border/highlight now stay in the fill's family.
    primary = TRANCHE.split('.action-btn{', 1)[1].split('}', 1)[0]
    assert "border:1px solid color-mix(in srgb,color-mix(in srgb,var(--btn-bg,var(--btn-start-bg)) 82%,#000) 55%,transparent)" in primary
    # hover derives from the button's own colour, never title accent
    assert "background-color:var(--accent-soft)" not in CSS
    assert "var(--btn-bg,var(--title-color))" in CSS
    assert "background-clip:padding-box" not in primary  # hard clip = pixelated edge
    assert "#ffffff" not in primary and "var(--frost-hi)" not in primary
    reset = CSS.split('.action-btn.reset-btn{', 1)[1].split('}', 1)[0] if '.action-btn.reset-btn{' in CSS else CSS.split('.action-btn.stop-btn,', 1)[1].split('}', 1)[0]
    assert "border:1px solid color-mix(in srgb,color-mix(in srgb,var(--btn-stop-bg) 82%,#000) 55%,transparent)" in reset
    assert "background-clip:padding-box" not in reset
    assert "62%,#ffffff" not in reset and "rgba(255,255,255" not in reset


def test_no_hard_shadow_rings_anywhere():
    # Hanekawa 2026-12-30: "check everything, fix whatever has this
    # problem" (Search tags input hard bright outline). The defect
    # family: transparent border + `box-shadow: 0 0 0 1px COLOR`
    # hard ring outside the radius. Edges are real borders now
    # (one anti-aliased boundary); saturated/focus borders softened.
    root = Path(__file__).resolve().parents[1]
    for rel in ("web/css/style.css", "web/css/shell.css", "web/index.html",
                "web/js/script.js", "web/js/planning.js"):
        text = (root / rel).read_text(encoding="utf-8")
        assert "box-shadow: 0 0 0 1px" not in text, rel
        assert "box-shadow:0 0 0 1px" not in text, rel
        assert "box-shadow: 0 0 0 2px" not in text, rel
        assert "box-shadow: 0 0 0 3px" not in text, rel
        assert "box-shadow:0 0 0 3px" not in text, rel
    # focused inputs: title border softened to 55%, soft halo kept
    assert CSS.count("border-color: color-mix(in srgb, var(--title-color) 55%, transparent)") >= 2
    assert "border-color:color-mix(in srgb,var(--title-color) 55%,transparent)!important" in CSS


def test_glow_hover_only_symmetric_gallery_and_pills():
    # Hanekawa 2026-12-30: glow only on hover, equal all directions
    # (resting 0 8px offset was stronger below); gallery cards glow on
    # hover/selected, rounded not square, not cropped; queue pill ends soft.
    root = Path(__file__).resolve().parents[1]
    style = (root / "web/css/style.css").read_text(encoding="utf-8")
    assert "0 8px 30px" not in CSS and "0 4px 14px" not in style
    assert ".action-btn:hover{filter:brightness(1.07);box-shadow:" in CSS
    # Hanekawa 2026-12-31: positive spread drew a square second arc
    # outside rounded corners; every glow is blur + negative spread now
    assert "0 0 18px -4px" in CSS
    assert ".gallery-card:hover {\n    box-shadow: 0 0 14px -2px" in style
    assert ".gallery-card.selected {" in style
    assert "contain: layout paint;\n    cursor: pointer;\n    background: #0a0e17" not in style
    assert "padding: 14px;" in style  # grid room so glow not cropped
    assert "border: 1px solid rgba(0, 210, 211, 0.28);" in style  # queue pill
    assert ".queue-chip:hover { background: rgba(0, 210, 211, 0.22); box-shadow: 0 0 14px -3px" in style
