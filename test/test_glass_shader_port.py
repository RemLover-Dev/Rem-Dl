"""WebGL2 glass shader port of kwin-effects-glass (Hanekawa 2026-12-31).

Pins the ported shader pieces and values, the GPL attribution, and
the fallback contract: data-glass-shader is only set after a
successful render, and while it is on the CSS border/inset edge and
edge is dropped so the shader rim is the single edge (no double
arc). No grain on the tag box/pills and no rim ring around the
round buttons (Hanekawa 2026-12-31).
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "web/js/glass-shader.js").read_text(encoding="utf-8")
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")
INDEX = (ROOT / "web/index.html").read_text(encoding="utf-8")
NOTICE = (ROOT / "NOTICE.md").read_text(encoding="utf-8")


def test_gpl_header_and_attribution():
    assert "GPL-3.0-only" in JS
    assert "kwin-effects-glass" in JS and "a589608" in JS
    assert "kwin-effects-glass" in NOTICE and "a589608" in NOTICE
    assert "web/js/glass-shader.js" in NOTICE
    # the old "no shader copied" record is superseded by the port
    assert "No shader or source code" not in NOTICE


def test_dual_kawase_chain_values():
    # clean liquid glass (kwin reference): 1 iteration offset 1.8,
    # centre clear instead of frosted (upstream was 3 / 3.2)
    assert "iterations: 1" in JS
    assert "blurOffset: 1.8" in JS
    assert "finetune: 0.89" in JS
    assert JS.count("sum / 16.0") == 1  # downsample kernel
    assert "sum /= 16.0" in JS  # upsample kernel
    assert "sum /= 12.0" in JS  # onscreen final tap set, no centre
    # luma-gated saturation compensation, i==2 upsample only
    assert "saturationCompensation: 1.18 + 0.13 * 0.89" in JS
    assert "smoothstep(0.04, 0.25, luma)" in JS
    assert "i === 2 ? CONFIG.saturationCompensation : 1.0" in JS


def test_glass_sdf_refraction_and_snell():
    assert "roundedRectangleDist" in JS
    assert "concaveFactor = 1.0 - sqrt(1.0 - pow(smoothstep(0.0, 1.0, edgeFactor)" in JS
    # Snell's law: IOR = 1 + strength, refract() with 1/ior, dispersion
    assert "float ior = 1.0 + refractionStrength" in JS
    assert "refract(viewRay, glassNormal, 1.0 / ior)" in JS
    assert "refractionStrength: 0.75" in JS
    assert "physicallyBasedRefraction: 1" in JS
    # plain refraction path + RGB fringing kept as upstream
    assert "glassRefraction" in JS and "fringingFactor" in JS
    # fwidth-antialiased rounded mask (onscreen_rounded)
    assert "fwidth(f)" in JS


def test_rim_oklab_and_noise():
    # OKLab conversions (upstream matrices) + backdrop-tinted glow
    assert "0.2104542553" in JS and "4.0767416621" in JS
    assert "glowTintFromBackdrop" in JS and "oklabSaturate" in JS
    # specular corners top-right + bottom-left, rimWidth 2.2px sharp
    assert "rimSpecularTopRight: 1" in JS
    assert "rimSpecularBottomLeft: 1" in JS
    assert "rimSpecularTopLeft: 0" in JS
    assert "rimSpecularBottomRight: 0" in JS
    assert "rimWidth: 2.2" in JS
    # additive noise: 256x256, uniform [0, 2), NEAREST/REPEAT, and
    # SDF-masked so it cannot paint square corners
    assert "noiseStrength: 2" in JS and "noiseSize: 256" in JS
    assert "Math.random() * CONFIG.noiseStrength" in JS
    assert "gl.NEAREST" in JS and "gl.REPEAT" in JS
    noise = JS.split("const NOISE", 1)[1].split("`;", 1)[0]
    assert "roundedRectangleDist" in noise and "mask" in noise


def test_surfaces_and_fallback_contract():
    # top bar buttons, tags/meta panel, tag pills, filmstrip dock
    assert ".gallery-viewer-top-btn" in JS
    assert "galleryViewerMeta" in JS
    assert ".g-tag-pill" in JS
    assert ".viewer-filmstrip" in JS
    # fallback gates: lite effects, reduced transparency, forced
    # colors, privacy-blurred image, opt-out, WebGL2 absence
    assert "dataset.effects !== 'full'" in JS
    assert "prefers-reduced-transparency" in JS
    assert "forced-colors" in JS
    assert "blur-nsfw" in JS
    assert "rems_glass_shader" in JS
    assert "getContext('webgl2'" in JS
    # CSS glass stays the fallback; shader-on drops the second edge
    assert "--glass-dock:blur(15px) saturate(1.3);" in SHELL
    on = SHELL.split('[data-glass-shader="on"]', 1)[1]
    assert "border-color:transparent" in on
    assert "backdrop-filter:none" in on
    assert "feTurbulence" not in SHELL  # no tag-box grain pseudo
    assert ".glass-shader-canvas" in SHELL
    # script wired after viewer.js, before script.js
    assert INDEX.index("js/viewer.js") < INDEX.index("js/glass-shader.js")
    assert INDEX.index("js/glass-shader.js") < INDEX.index("js/script.js")


def test_beauty_tuning_values():
    # Clean liquid glass: base tints roughly halved, dark backdrop
    # drops to 15% of base (near-clear centre), bright keeps base
    # so white text stays readable.
    assert "autoTintAlpha: 1" in JS
    assert "autoTintAlphaRange: [0.15, 1.0]" in JS
    assert "add(el, 0.18, 0, undefined, { edge: false, refraction: 0.25 })" in JS
    assert "metaExpanded ? 0.34 : 0.22" in JS
    assert "add(el, 0.60, 0.40, 1.4, { noise: false })" in JS
    assert "0.24, 0.50" in JS                   # filmstrip dock
    # Refraction/rim/saturation cranked toward the upstream slider
    # showcase end (kcm ranges), body refraction + edge lighting on.
    assert "saturation: 1.15" in JS
    assert "refractionEdgeSize: 34" in JS
    assert "refractionRGBFringing: 0.20" in JS
    assert "refractionBevelIntensity: 1.5" in JS
    assert "bodyRefraction: 1" in JS
    assert "edgeLighting: 1" in JS
    assert "rimSpecularScale: 1.6" in JS
    # Pills only while the panel is expanded and fully inside the
    # scrollable tags box, capped per frame.
    assert "meta.matches(':hover, .menu-pin, .band-pin')" in JS
    assert "pills >= 64" in JS
    # CSS fills over the shader thinned to match; fallback fill is
    # neutral dark (no fixed plum cast — Hanekawa 2026-12-31).
    on = SHELL.split('[data-glass-shader="on"]', 1)[1]
    assert "rgb(15 15 20/.08)" in on
    assert "rgb(8 8 12/.14)" in on
    # sheen gradient over shader meta removed: it requantized the
    # dithered canvas and tag-box banding returned (2026-12-31)
    assert "rgb(10 10 12/.18)" not in SHELL
    assert ".g-tag-pill{border-color:transparent}" in SHELL
    assert "background:var(--glass-fill),rgb(18 18 20/.66);" in SHELL


def test_adaptive_tint_from_backdrop():
    # Tint hue comes from the backdrop pixel (OKLab a/b damped +
    # capped at dark lightness), never a fixed colour: blue image
    # -> dark-blue glass, neutral -> neutral, no default red cast.
    assert "vec3 adaptiveTintColor(vec3 backdrop)" in JS
    assert "lab.gb * 0.55" in JS
    assert "if (c > 0.055) chroma *= 0.055 / c;" in JS
    assert "vec3(0.21, chroma)" in JS
    assert "mix(rgb, adaptiveTintColor(rgb)," in JS
    assert "tintColor" not in JS
    # CSS fallback/sheens carry no plum/pink fill either
    assert "26 13 22" not in SHELL
    assert "255 182 213" not in SHELL


def test_wallpaper_gaussian_blur_not_mip():
    # Wallpaper blur is a real separable Gaussian at the CSS sigma
    # (frost 18 / glass 4), not a mip-LOD sample: a mip box downscale
    # is ~3.5x weaker than the Gaussian, so the wallpaper rendered
    # sharp behind panels, and a window-sized stale canvas left a
    # seam strip (Hanekawa 2026-12-31). Canvas sizes from the layer
    # box, redraws on layer resize, recovers from context loss; the
    # mpv deband + blue-noise dither stay, no grain overlay.
    appearance = (ROOT / "web/js/appearance.js").read_text(encoding="utf-8")
    assert "textureLod" not in appearance
    assert "uLod" not in appearance
    assert "exp(-0.5*pow(float(i)/3.0, 2.0))" in appearance
    assert "layer.getBoundingClientRect()" in appearance
    assert "ResizeObserver" in appearance
    assert "webglcontextlost" in appearance
    assert "webglcontextrestored" in appearance
    assert "_WP_DEBAND = { iterations: 4, threshold: 35, range: 16, grain: 4 }" in appearance
    assert ".deband-noise" not in SHELL


def test_no_button_ring_no_tagbox_grain():
    # Hanekawa 2026-12-31: remove the circle around the buttons and
    # the banding/grain on the tag box entirely. Buttons get no
    # rim glow/specular/edge lighting and weak refraction; the tag
    # box/pills skip the shader noise pass, the CSS noise pseudo is
    # gone. The dashed separator above the tags stays: it separates
    # the top of the tag box from the tags (Hanekawa 2026-12-31).
    style = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
    assert "s.edge ? CONFIG.edgeLighting : 0" in JS
    assert "s.edge ? CONFIG.rimGlow : 0" in JS
    assert "s.edge ? CONFIG.rimSpecular : 0" in JS
    assert "if (!s.noise) continue;" in JS
    assert "feTurbulence" not in SHELL
    assert "border-top: 1px dashed rgba(255,255,255,0.15)" in style
    assert ".gallery-viewer-top-btn { position: absolute; top: 30px; " \
        "background: rgba(15, 15, 20, 0.8); border: none;" in style
    assert ".gallery-viewer-nav { position: absolute; top: 50%; " \
        "transform: translateY(-50%); background: rgba(15, 15, 20, 0.8); " \
        "border: none;" in style
    # keyboard focus stays visible (not a permanent ring)
    assert ".gallery-viewer-top-btn:focus-visible" in style


def test_panel_banding_stack_baked_no_grain():
    # Hanekawa 2026-12-31: banding still visible on panels. The
    # .wp-bg opacity + .glass-panel-content tint composited over
    # the debanded canvas in 8-bit, scaling its blue-noise dither
    # below final quantization. The stack is baked into the
    # deband pass, CSS switches it off while the canvas owns the
    # layer, dither amplified to survive translucent panel tints,
    # and viewer glass gets IGN final dither. x1.6 still banded in
    # the real app (frost tint left ~+/-0.42 LSB, under the +/-0.5
    # threshold), so both shader dithers are x2.4 and a final-stage
    # blue-noise overlay dithers after every tint (below viewer).
    appearance = (ROOT / "web/js/appearance.js").read_text(encoding="utf-8")
    assert "function _wpStack()" in appearance
    assert "uPanelKeep" in appearance and "uOpacity" in appearance
    assert "(bn-0.5)*2.4/255.0" in appearance
    assert 'dataset.wpDeband = "on"' in appearance
    assert ':root[data-wp-deband="on"] .wp-bg{opacity:1!important}' in SHELL
    assert ':root[data-wp-deband="on"] .glass-panel-content' \
        '{background:transparent!important}' in SHELL
    assert "52.9829189" in JS and "(ign - 0.5) * 2.4 / 255.0" in JS
    assert "_installFinalDither" in appearance
    assert ".final-dither{" in SHELL
    assert "mix-blend-mode:plus-lighter" in SHELL


def test_tagbox_banding_separator_restored():
    # Hanekawa 2026-12-31: tag box still banded and the dashed
    # separator above the tags must come back (only grain removed).
    # Causes: CSS sheen gradient over the dithered shader canvas
    # requantized it, +/-0.5 LSB dither did not survive compositing,
    # and frost/CSS-glass had no dither at all. Measured headless:
    # glass plateau run 30px -> 4px, frost 110px -> 2px.
    style = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
    assert "border-top: 1px dashed rgba(255,255,255,0.15)" in style
    assert '[data-theme="light"]:root[data-surface="frost"] .g-meta-tags' in SHELL
    # no sheen gradient over shader meta; flat glass fill fallback
    on = SHELL.split(':root[data-glass-shader="on"] .gallery-viewer-meta,', 1)[1]
    assert "background:transparent" in on.split("}", 1)[0]
    assert "--glass-fill:rgb(255 255 255/.05)" in SHELL
    assert "linear-gradient(160deg,rgb(255 255 255/.10)" not in SHELL
    # frost + CSS-glass fallback: 1px checker ordered dither 1/255
    assert 'repeating-conic-gradient(#fff 0 25%,#000 0 50%) 0 0/2px 2px' in SHELL
    assert "opacity:.0039" in SHELL
    assert "feTurbulence" not in SHELL  # grain does not return


def test_tag_visibility_and_float_blur_levels():
    # Hanekawa 2026-12-31: tags unreadable on white images, banding
    # still visible. Pill chip tint 0.38 -> 0.60, expanded panel
    # tint 0.22 -> 0.34 (collapsed keeps clean glass), dark CSS
    # backing + tight shadow on pills for frost/CSS-glass, and the
    # glass blur levels go RGBA16F float so slow gradients are not
    # posterized in 8-bit before the final dither.
    assert "metaExpanded ? 0.34 : 0.22" in JS
    assert "add(el, 0.60, 0.40, 1.4, { noise: false })" in JS
    assert "EXT_color_buffer_float" in JS
    assert "gl.RGBA16F" in JS and "state.floatOk" in JS
    assert "linear-gradient(rgb(10 12 18/.34),rgb(10 12 18/.34))" in SHELL
    assert "text-shadow:0 1px 2px rgb(0 0 0/.55)" in SHELL
