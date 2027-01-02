"""Cycle 41: lite/reduced-motion scroll, performance-mode rollback,
enhanced-select sync, labelAll root, dropdown/planning focus, color
wheel cache, glass+lite readability, ponytail shadowed deletions."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")
STYLE = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")
PLAN = (ROOT / "web/js/planning.js").read_text(encoding="utf-8")
APPEAR = (ROOT / "web/js/appearance.js").read_text(encoding="utf-8")
INDEX = (ROOT / "web/index.html").read_text(encoding="utf-8")


def test_keyboard_scroll_respects_lite_and_reduced_motion():
    assert "function scrollBehavior()" in SCRIPT
    assert "behavior: scrollBehavior()" in SCRIPT
    assert "behavior: 'smooth'" not in SCRIPT
    assert 'behavior: "smooth"' not in SCRIPT
    lite = STYLE.split(':root:not([data-effects="full"]) * {')[1]
    assert "scroll-behavior: auto !important;" in lite.split("}")[0]


def test_performance_mode_rollback_and_label_sync():
    assert "let _performanceSaved = uiConfig.performance_mode;" in SCRIPT
    assert "if (seq === performanceModeRevision)" in SCRIPT
    assert "uiConfig.performance_mode = _performanceSaved;" in SCRIPT
    assert "function syncEnhancedSelect(sel)" in SCRIPT
    assert "syncEnhancedSelect(select)" in SCRIPT  # applyPerformanceMode
    assert "syncEnhancedSelect(sel);" in SCRIPT  # setSelectValue
    assert "wrap.dataset.purpose = purpose;" in SCRIPT
    assert "it.setAttribute('aria-selected', String(i === sel.selectedIndex));" in SCRIPT


def test_update_live_color_guarded_before_config_load():
    assert "uiConfig.colors && uiConfig.colors[currentActiveTheme]" in SCRIPT


def test_label_all_includes_added_root():
    assert "if (root.matches?.('[data-action]')) actionEls.unshift(root);" in UX


def test_card_and_pill_names_and_state():
    assert 'aria-label="Open ${escapeHtml(img.filename' in SCRIPT
    assert 'aria-label="Select ${escapeHtml(img.filename' in SCRIPT
    assert 'aria-label="Favourite ${escapeHtml(img.filename' in SCRIPT
    assert "aria-pressed=\"${img.favourite ? 'true' : 'false'}\"" in SCRIPT
    assert SCRIPT.count('aria-pressed="false" data-action="search-tag"') == 2
    assert 'aria-pressed="false" data-sel-dims=' in SCRIPT


def test_dropdown_close_syncs_aria_and_focus():
    assert "window._syncDropdownAria = _syncDropdownAria;" in SCRIPT
    assert "document.getElementById('planSrcBtn')" in SCRIPT
    assert "_syncDropdownAria(); btn.focus(); loadGallery(1);" in SCRIPT
    assert "if (window._syncDropdownAria) window._syncDropdownAria();" in SCRIPT
    assert "if (window._syncDropdownAria) window._syncDropdownAria();" in PLAN


def test_planning_focus_survives_edit_and_busy():
    body = PLAN.split("Entry updated")[1]
    assert body.index("close();") < body.index("await loadPlanning();")
    assert "_planBulkFocus" in PLAN
    assert "_planBulkFocus.focus()" in PLAN


def test_color_wheel_cache_and_listener_cleanup():
    assert "_discCache" in APPEAR and "_discL" in APPEAR
    assert "pointercancel" in APPEAR
    assert "oldPop._close" in APPEAR
    assert "pop._close" in APPEAR


def test_glass_lite_readability_and_frost_lite_blend():
    assert ':root:not([data-effects="full"])[data-surface="glass"] .settings-card' in SHELL
    assert "var(--surface) 84%" in SHELL
    # debanding is the mpv-style wallpaper shader now; no grain
    # overlay, no viewport-wide mix-blend layer (tile artifacts)
    assert ".wp-deband{" in SHELL
    assert ".deband-noise" not in SHELL
    assert "mix-blend-mode:overlay" not in SHELL
    assert "body::after" not in SHELL
    # final-stage dither: 1 LSB blue-noise threshold overlay above
    # the shell, below the viewer (exact image pixels), installed
    # from appearance.js; shader dithers amplified x2.4 so tints
    # compositing over them cannot scale them under +/-0.5 LSB
    assert ".final-dither{" in SHELL
    assert "mix-blend-mode:plus-lighter" in SHELL
    assert "z-index:999" in SHELL
    assert "_installFinalDither" in APPEAR
    assert "(bn-0.5)*2.4/255.0" in APPEAR
    # scale-aware tile: 64/dpr CSS px so one tile pixel is one
    # device pixel at fractional KDE scaling (windowed band strips);
    # worker-logs glass panel carries no backdrop blur of its own
    # (second 8-bit blur over debanded wallpaper = contour bands)
    assert "64 / dpr" in APPEAR
    assert "backgroundSize" in APPEAR
    assert ':root[data-surface="glass"] .console-wrapper {\n' \
        '    backdrop-filter: blur(var(--console-blur, 0px));' in SHELL
    # fixed 25% flat tint, restored to the old 20-30% range
    # (opacity slider removed 2026-12-31: 100% glass/frost is
    # just solid; blur is the user control)
    assert "background: color-mix(in srgb, var(--surface) 25%, transparent);" in SHELL
    assert "var(--surface) 62%" not in SHELL
    # Library tab removed from nav (Hanekawa 2026-12-31);
    # backend/content kept, no nav entry points at it
    assert 'data-arg="Library"' not in INDEX
    assert 'id="consoleOpacity"' not in INDEX
    assert "console-opacity" not in UX
    assert "changeConsoleOpacity" not in APPEAR
    # user-set blur intensity, live on slider input, persisted;
    # default 0px keeps the flat banding-safe look
    assert 'id="consoleBlur"' in INDEX
    assert "'console-blur': ['input'" in UX
    assert "function changeConsoleBlur" in APPEAR
    assert "applyConsoleBlur(uiConfig.console_blur)" in SCRIPT
    assert "blur(var(--console-blur,0px))" in SHELL
    # STOP colour stable on hover (no brightness filter)
    assert ".action-btn.stop-btn:hover{filter:none}" in SHELL
    glass_blur = SHELL.split(
        ':root[data-surface="glass"][data-effects="full"] '
        '.tab-buttons,', 1)[1].split("}", 1)[0]
    assert ".console-wrapper" not in glass_blur


def test_ponytail_shadowed_rules_deleted():
    # frost wp-bg shadowed by the !important deband rule (kept)
    assert SHELL.count(':root[data-surface="frost"] .wp-bg{inset:0') == 1
    assert "filter:blur(18px) brightness(1) saturate(1)!important" in SHELL
    # checkbox checked colors shadowed by pink !important rules (kept)
    assert "background-color: var(--title-color);\n    border-color: var(--title-color);" not in SHELL
    assert "input[type=\"checkbox\"]:checked{background-color:#ff9ff3!important" in SHELL
    # wp-box 46px shadowed by 52px (kept); 44px touch targets kept once
    assert "#Customize .wp-box { height: 46px; }" not in SHELL
    assert "#Customize .wp-box{height:52px" in SHELL
    assert SHELL.count("button,.action-btn,.gallery-dropdown-btn{min-height:44px}") == 1
    assert "blur-icon" not in INDEX


def test_cv_indet_transform_not_left():
    assert "@keyframes cvSlide { from { transform: translateX(0); } to { transform: translateX(257%); } }" in STYLE
    assert "from { left: 0; }" not in STYLE
