"""WebGL2 glass shader port of kwin-effects-glass (Hanekawa 2026-12-31).

Pins the ported shader pieces and values, the GPL attribution, and
the fallback contract: data-glass-shader is only set after a
successful render, and while it is on the CSS border/inset edge and
meta noise pseudo are dropped so the shader rim is the single edge
(no double arc, no square noise corners — the noise pass is masked
by the same rounded-rect SDF as the glass).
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
    # BlurStrength 6/15 -> 3 iterations offset 3.2, finetune 3 -> 0.89
    assert "iterations: 3" in JS
    assert "blurOffset: 3.2" in JS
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
    assert "refractionStrength: 0.35" in JS
    assert "physicallyBasedRefraction: 1" in JS
    # plain refraction path + RGB fringing kept as upstream
    assert "glassRefraction" in JS and "fringingFactor" in JS
    # fwidth-antialiased rounded mask (onscreen_rounded)
    assert "fwidth(f)" in JS


def test_rim_oklab_and_noise():
    # OKLab conversions (upstream matrices) + backdrop-tinted glow
    assert "0.2104542553" in JS and "4.0767416621" in JS
    assert "glowTintFromBackdrop" in JS and "oklabSaturate" in JS
    # specular corners top-right + bottom-left, RimWidth 19 -> 1.9px
    assert "rimSpecularTopRight: 1" in JS
    assert "rimSpecularBottomLeft: 1" in JS
    assert "rimSpecularTopLeft: 0" in JS
    assert "rimSpecularBottomRight: 0" in JS
    assert "rimWidth: 1.9" in JS
    # additive noise: 256x256, uniform [0, 5), NEAREST/REPEAT, and
    # SDF-masked so it cannot paint square corners
    assert "noiseStrength: 5" in JS and "noiseSize: 256" in JS
    assert "Math.random() * CONFIG.noiseStrength" in JS
    assert "gl.NEAREST" in JS and "gl.REPEAT" in JS
    noise = JS.split("const NOISE", 1)[1].split("`;", 1)[0]
    assert "roundedRectangleDist" in noise and "mask" in noise


def test_surfaces_and_fallback_contract():
    # top bar buttons, tags/meta panel, filmstrip dock
    assert ".gallery-viewer-top-btn" in JS
    assert "galleryViewerMeta" in JS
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
    assert ".gallery-viewer-meta::before{display:none}" in SHELL
    assert ".glass-shader-canvas" in SHELL
    # script wired after viewer.js, before script.js
    assert INDEX.index("js/viewer.js") < INDEX.index("js/glass-shader.js")
    assert INDEX.index("js/glass-shader.js") < INDEX.index("js/script.js")
