/* Rem-Dl viewer glass — WebGL2 port of kwin-effects-glass.
 *
 * Copyright (C) 2026 Hanekawa and the Rem-Dl contributors.
 * Shader code ported from kwin-effects-glass
 * (https://github.com/4v3ngR/kwin-effects-glass, commit a589608),
 * Copyright (C) the kwin-effects-glass authors.
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, version 3 of the License only
 * (GPL-3.0-only), the same license as the rest of Rem-Dl. See the
 * LICENSE file at the repository root and NOTICE.md for attribution.
 *
 * Ported upstream shaders (src/shaders/ at a589608):
 *   downsample.glsl / upsample.glsl — dual-Kawase 9-tap kernels
 *     (weights 4/2/1, sum/16) and the luma-gated saturation
 *     compensation in upsample.
 *   onscreen_rounded.glsl — final 9-tap upsample (sum/12, no centre
 *     tap) plus the fwidth-antialiased rounded-box SDF mask
 *     (upstream sdf.glsl comes from KWin; the rounded-box SDF here is
 *     glass.glsl's roundedRectangleDist, reused for the mask).
 *   glass.glsl — rounded-rectangle SDF, concave edge factor, plain
 *     refraction with RGB fringing, auto-tint strength.
 *   snells-glass.glsl — physically based refraction: Snell refract()
 *     with IOR = 1 + refractionStrength, dispersion, body refraction.
 *   rim.glsl — edge lighting, OKLab backdrop-tinted rim glow with
 *     point-light falloff, corner speculars (top-right + bottom-left
 *     by default upstream).
 *   oklab.glsl — sRGB<->linear and OKLab conversions, OKLab saturation.
 *   noise.glsl — additive deband noise from a 256x256 grayscale
 *     texture of uniform values in [0, NoiseStrength), NEAREST/REPEAT.
 *
 * Adaptations for the browser (no compositor backdrop available):
 *   - The backdrop is the viewer image itself (canvas/img/video),
 *     uploaded once per change and blurred as a fullscreen dual-Kawase
 *     chain (3 iterations, offset 3.2 — BlurStrength 6/15 upstream —
 *     scaled by the finetune factor 0.5 + 3*0.13 = 0.89), then drawn
 *     only inside the rounded rects of the viewer chrome: the top
 *     buttons/nav, the tags/meta panel, the tag pills inside the
 *     expanded panel, and the filmstrip dock. (Gallery cards and the
 *     app shell stay CSS glass: their backdrop is the wallpaper, not
 *     the viewer image, so they would need a second canvas/texture.)
 *   - One canvas under the chrome; per-surface uniforms carry each
 *     rect, corner radii and tint strength. The SDF mask (with the
 *     noise pass masked the same way) is what keeps corners round:
 *     nothing is painted outside the rounded rect, so no square noise
 *     corners and no second CSS edge arc (shell.css drops the border
 *     and inset edge while the shader is on).
 *   - Values upstream leaves off by default (refraction, rim, body
 *     refraction, edge lighting, auto-tint, OKLab saturation) are
 *     Clean liquid glass (Hanekawa 2026-12-31, kwin reference):
 *     clear centre, refraction concentrated in a strong edge band
 *     bending backdrop lines at the rim, bright specular rim,
 *     minimal tint/frost in the middle. Blur chain is 1 iteration
 *     offset 1.8, base tints roughly halved, body refraction
 *     weakened so the interior stays clean, edge refraction/rim
 *     cranked. Values upstream leaves off are enabled toward the
 *     showcase end of the upstream slider ranges
 *     (kcm/blur_config.ui) in CONFIG below: upstream tint is fully
 *     transparent (#00000000) and its beauty shots are cranked
 *     refraction/rim/saturation over a colourful backdrop, so the
 *     old near-solid dark tint was the main flatness. Tint is now
 *     auto-scaled by backdrop brightness (bright backdrop -> more
 *     dark tint for white text, dark backdrop -> near-clear glass)
 *     and the CSS fills over the shader are thinned to match; the
 *     blur chain itself still follows the upstream defaults.
 *
 * Fallback: if WebGL2 is unavailable, effects are lite, the user
 * prefers reduced transparency / forced colors, the source image is
 * not ready, or anything throws, data-glass-shader stays off and the
 * CSS backdrop-filter glass in shell.css renders exactly as before.
 * Opt out with localStorage rems_glass_shader = "off".
 */
(function () {
    'use strict';

    const CONFIG = Object.freeze({
        // dual-Kawase chain, clean-glass tuning: 1 iteration, offset
        // 1.8 (upstream BlurStrength 6/15 was 3 / 3.2 — that frosted
        // the centre; the kwin reference centre is clear).
        iterations: 1,
        blurOffset: 1.8,
        finetune: 0.89,
        // 1.18 + 0.13 * 0.89 (blur.cpp); with 1 iteration there is
        // no upsample step, kept for chain-length changes.
        saturationCompensation: 1.18 + 0.13 * 0.89,
        // OKLab saturation (upstream default off / 1.0): cranked to
        // 1.30 on top of the luma-gated compensation above, so colour
        // survives the tint instead of going muddy.
        useOklabSaturation: 1,
        saturation: 1.15,
        // Tint colour adapts to the backdrop per pixel
        // (adaptiveTintColor in the shader): the backdrop's own hue
        // at a fixed dark OKLab lightness, chroma damped and capped,
        // so a blue image gives dark-blue glass, green gives
        // dark-green, and a neutral image gives neutral dark glass
        // with no colour cast. (The old fixed rgb(26 13 22) plum
        // tinted every surface reddish regardless of the image —
        // Hanekawa 2026-12-31.) tintGray is the neutral tint's
        // luma, used for the strength scaling below.
        // Upstream tint defaults to fully transparent; the per-surface
        // strengths in surfaces() are base values that auto-tint
        // scales by |backdropGray - tintGray| mapped through
        // [0.35, 1.0] (glass.glsl adjustedTintStrength): a bright
        // backdrop keeps most of the dark tint (white text stays
        // readable), a dark one drops to ~35% of it (near-clear).
        tintGray: 18 / 255,
        autoTintAlpha: 1,
        autoTintAlphaRange: [0.15, 1.0],
        // Refraction (upstream defaults off; enabled here, scaled the
        // way settings.cpp scales the config sliders: strength/20,
        // normalPow/2, fringing/20, offsetStrength/2, bevel/10).
        physicallyBasedRefraction: 1,
        refractionStrength: 0.75,       // config 15/20, IOR 1.75
        refractionEdgeSize: 34,         // CSS px band, clamped in shader
        refractionNormalPow: 2.2,       // config 3/2: crisper bevel
        refractionRGBFringing: 0.20,    // config 6/20
        refractionOffsetStrength: 5.0,  // config 10/2
        refractionBevelIntensity: 1.5,  // config 15/10 (range .5-1.5)
        bodyRefraction: 1,              // upstream default off; lens
                                        // pull continues past the band
        bodyRefractionReach: 24,        // upstream default
        bodyRefractionStrength: 0.15,   // config 35/100
        // Rim (upstream defaults off): edge lighting on, glow and
        // width cranked toward the wide end of the upstream ranges
        // (RimWidth slider 10-40 -> 1.0-4.0px, specular scale 0-20
        // -> 0-2.0), specular corners top-right + bottom-left, white,
        // glow tinted from the backdrop in OKLab (rimGlowColorMix).
        // Per-surface glow strengths live in surfaces(); tag pills
        // get a narrower rim there so 21px chips are not all edge.
        edgeLighting: 1,
        rimGlow: 1,
        glowColor: [1, 1, 1],
        glowStrength: 0.65,
        glowOffset: 0,
        rimGlowColorMix: 1,
        rimSpecular: 1,
        rimSpecularScale: 1.6,  // upstream default 10/10
        rimWidth: 2.2,         // RimWidth 32/10
        rimSpecularTopLeft: 0,
        rimSpecularTopRight: 1,
        rimSpecularBottomLeft: 1,
        rimSpecularBottomRight: 0,
        rimAdaptToRefraction: 0,
        rimAdaptMultiplier: 0.2,        // config 2/10 (upstream default)
        // Additive deband noise, uniform [0, 5) / 255 (mean +0.8%).
        noiseStrength: 2,
        noiseSize: 256,
        maxDpr: 1.5,
    });

    const VERT = `#version 300 es
layout(location = 0) in vec2 position;
out vec2 uv;
void main(void) {
    gl_Position = vec4(position, 0.0, 1.0);
    uv = position * 0.5 + 0.5;
}`;

    // downsample.glsl, plus a source-rect transform on the first pass
    // (viewport uv -> displayed-image uv; black outside = letterbox).
    const DOWN = `#version 300 es
precision highp float;
uniform sampler2D texUnit;
uniform float offset;
uniform vec2 halfpixel;
uniform vec4 srcRect; // xy: uv offset, zw: uv scale
in vec2 uv;
out vec4 fragColor;
vec4 sampleSrc(vec2 p) {
    vec2 s = srcRect.xy + p * srcRect.zw;
    if (s.x < 0.0 || s.x > 1.0 || s.y < 0.0 || s.y > 1.0) return vec4(0.0, 0.0, 0.0, 1.0);
    return texture(texUnit, s);
}
void main(void) {
    vec4 sum = sampleSrc(uv) * 4.0;
    sum += sampleSrc(uv + vec2(-halfpixel.x * 2.0, 0.0) * offset);
    sum += sampleSrc(uv + vec2(-halfpixel.x, halfpixel.y) * offset) * 2.0;
    sum += sampleSrc(uv + vec2(0.0, halfpixel.y * 2.0) * offset);
    sum += sampleSrc(uv + vec2(halfpixel.x, halfpixel.y) * offset) * 2.0;
    sum += sampleSrc(uv + vec2(halfpixel.x * 2.0, 0.0) * offset);
    sum += sampleSrc(uv + vec2(halfpixel.x, -halfpixel.y) * offset) * 2.0;
    sum += sampleSrc(uv + vec2(0.0, -halfpixel.y * 2.0) * offset);
    sum += sampleSrc(uv + vec2(-halfpixel.x, -halfpixel.y) * offset) * 2.0;
    fragColor = sum / 16.0;
}`;

    // upsample.glsl verbatim apart from the GLSL ES 3.00 header.
    const UP = `#version 300 es
precision highp float;
uniform sampler2D texUnit;
uniform float offset;
uniform vec2 halfpixel;
uniform float saturationCompensation;
in vec2 uv;
out vec4 fragColor;
void main(void) {
    vec4 sum = texture(texUnit, uv) * 4.0;
    sum += texture(texUnit, uv + vec2(-halfpixel.x * 2.0, 0.0) * offset);
    sum += texture(texUnit, uv + vec2(-halfpixel.x, halfpixel.y) * offset) * 2.0;
    sum += texture(texUnit, uv + vec2(0.0, halfpixel.y * 2.0) * offset);
    sum += texture(texUnit, uv + vec2(halfpixel.x, halfpixel.y) * offset) * 2.0;
    sum += texture(texUnit, uv + vec2(halfpixel.x * 2.0, 0.0) * offset);
    sum += texture(texUnit, uv + vec2(halfpixel.x, -halfpixel.y) * offset) * 2.0;
    sum += texture(texUnit, uv + vec2(0.0, -halfpixel.y * 2.0) * offset);
    sum += texture(texUnit, uv + vec2(-halfpixel.x, -halfpixel.y) * offset) * 2.0;
    sum /= 16.0;
    if (saturationCompensation > 1.001) {
        float luma = dot(sum.rgb, vec3(0.2126, 0.7152, 0.0722));
        float lumaWeight = smoothstep(0.04, 0.25, luma);
        float effectiveBoost = mix(1.0, saturationCompensation, lumaWeight);
        sum.rgb = mix(vec3(luma), sum.rgb, effectiveBoost);
    }
    fragColor = sum;
}`;

    // oklab.glsl + glass.glsl (incl. snells-glass.glsl, rim.glsl) +
    // onscreen_rounded.glsl, inlined in upstream include order.
    // Adaptations: blurSize is the surface size in device px, uv is
    // the viewport uv of the backdrop texture, localUv the position
    // inside the surface; y is up (GL), so cornerRadius order is
    // (bottom-left, top-right, bottom-right, top-left) exactly as
    // glass.glsl's quadrant pick expects for p.y > 0 == top.
    const ONSCREEN = `#version 300 es
precision highp float;
uniform sampler2D texUnit;
uniform float offset;
uniform vec2 halfpixel;
uniform vec4 cornerRadius;
uniform float opacity;
uniform vec2 blurSize;
uniform vec2 rectOrigin; // surface origin in viewport uv (bottom-left)
uniform vec2 rectSizeUv; // surface size in viewport uv
in vec2 uv;
out vec4 fragColor;

// ---- oklab.glsl ----
uniform int useOklabSaturation;
uniform float saturation;
vec3 srgbToLinear(vec3 c) {
    return mix(c / 12.92, pow((c + 0.055) / 1.055, vec3(2.4)), step(0.04045, c));
}
vec3 linearToSrgb(vec3 c) {
    return mix(c * 12.92, 1.055 * pow(c, vec3(1.0 / 2.4)) - 0.055, step(0.0031308, c));
}
vec3 linearToOklab(vec3 c) {
    float l = 0.4122214708 * c.r + 0.5363325363 * c.g + 0.0514459929 * c.b;
    float m = 0.2119034982 * c.r + 0.6806995451 * c.g + 0.1073969566 * c.b;
    float s = 0.0883024619 * c.r + 0.2817188376 * c.g + 0.6299787005 * c.b;
    float l_ = pow(max(l, 0.0), 1.0 / 3.0);
    float m_ = pow(max(m, 0.0), 1.0 / 3.0);
    float s_ = pow(max(s, 0.0), 1.0 / 3.0);
    return vec3(
        0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
        1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
        0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_);
}
vec3 oklabToLinear(vec3 c) {
    float l_ = c.r + 0.3963377774 * c.g + 0.2158037573 * c.b;
    float m_ = c.r - 0.1055613458 * c.g - 0.0638541728 * c.b;
    float s_ = c.r - 0.0894841775 * c.g - 1.2914855480 * c.b;
    float l = l_ * l_ * l_;
    float m = m_ * m_ * m_;
    float s = s_ * s_ * s_;
    return vec3(
         4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
        -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
        -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s);
}
vec3 oklabSaturate(vec3 srgb, float saturation) {
    if (abs(saturation - 1.0) < 0.001) return srgb;
    vec3 lab = linearToOklab(srgbToLinear(clamp(srgb, 0.0, 1.0)));
    lab.gb *= saturation;
    return linearToSrgb(clamp(oklabToLinear(lab), 0.0, 1.0));
}

// ---- glass.glsl uniforms + SDF ----
uniform float tintGray;
uniform float tintStrength;
uniform vec2 autoTintAlphaRange;
uniform int autoTintAlpha;
uniform float edgeSizePixels;
uniform float refractionStrength;
uniform float refractionNormalPow;
uniform float refractionRGBFringing;
uniform int physicallyBasedRefraction;

float roundedRectangleDist(vec2 p, vec2 b, vec4 cornerRadius) {
    float r = p.x > 0.0
        ? (p.y > 0.0 ? cornerRadius.y : cornerRadius.w)
        : (p.y > 0.0 ? cornerRadius.x : cornerRadius.z);
    vec2 q = abs(p) - b + r;
    return min(max(q.x, q.y), 0.0) + length(max(q, 0.0)) - r;
}
struct GlassFragment { vec4 color; float dist; float concaveFactor; };

// ---- snells-glass.glsl ----
uniform float refractionOffsetStrength;
uniform float refractionBevelIntensity;
uniform int bodyRefraction;
uniform float bodyRefractionReach;
uniform float bodyRefractionStrength;

vec4 processSample(sampler2D tex, vec2 baseUv, vec3 glassNormal, float ior,
                   float dispersion, float magnitude, vec2 uvScale, vec2 lensShift) {
    vec3 viewRay = vec3(0.0, 0.0, -1.0);
    vec3 refractG = refract(viewRay, glassNormal, 1.0 / ior);
    vec2 dir = length(refractG.xy) > 0.001 ? normalize(refractG.xy) : vec2(0.0);
    vec2 shiftG = dir * magnitude * uvScale + lensShift;
    vec4 sampleG = texture(tex, clamp(baseUv + shiftG, 0.0, 1.0));
    if (dispersion > 0.001) {
        float fringe = clamp(dispersion, 0.0, 1.0) * 0.3;
        vec2 shiftR = dir * (magnitude * (1.0 + fringe)) * uvScale + lensShift;
        vec2 shiftB = dir * (magnitude * (1.0 - fringe)) * uvScale + lensShift;
        float r = texture(tex, clamp(baseUv + shiftR, 0.0, 1.0)).r;
        float b = texture(tex, clamp(baseUv + shiftB, 0.0, 1.0)).b;
        return vec4(r, sampleG.g, b, sampleG.a);
    }
    return sampleG;
}

GlassFragment snellsRefraction(vec2 position, vec2 halfBlurSize, vec4 cornerRadius,
                               float minHalfSize, float dist, float concaveFactor) {
    float bandWidth = clamp(edgeSizePixels, 0.1, minHalfSize * 0.9);
    float ior = 1.0 + refractionStrength;
    float minR = min(min(cornerRadius.x, cornerRadius.y), min(cornerRadius.z, cornerRadius.w));
    float eps = min(bandWidth * 0.75, minR * 0.6);
    float dxp = roundedRectangleDist(position + vec2(eps, 0.0), halfBlurSize, cornerRadius);
    float dxn = roundedRectangleDist(position - vec2(eps, 0.0), halfBlurSize, cornerRadius);
    float dyp = roundedRectangleDist(position + vec2(0.0, eps), halfBlurSize, cornerRadius);
    float dyn = roundedRectangleDist(position - vec2(0.0, eps), halfBlurSize, cornerRadius);
    vec2 smoothGrad = vec2(dxp - dxn, dyp - dyn);
    float gradLen = length(smoothGrad);
    float normalHeight = concaveFactor * refractionBevelIntensity;
    vec2 normalXY = gradLen > 0.001 ? (smoothGrad / gradLen) * normalHeight : vec2(0.0);
    vec3 glassNormal = normalize(vec3(normalXY, 1.0));
    float lensMagnitude = concaveFactor * bandWidth * refractionBevelIntensity;
    vec2 surfaceNormal = gradLen > 0.001 ? smoothGrad / gradLen : vec2(1.0, 0.0);
    vec2 outwardDir = length(surfaceNormal) > 0.001 ? normalize(surfaceNormal) : vec2(0.0);
    vec2 normalizedPos = position / blurSize;
    float cornerWeight = dot(normalizedPos, normalizedPos) * refractionOffsetStrength;
    surfaceNormal += normalizedPos * concaveFactor * cornerWeight;
    // uvScale: upstream 1/blurSize maps surface px to the region uv;
    // here the backdrop texture is the viewport, so surface px map
    // through rectSizeUv / blurSize instead.
    vec2 uvScale = rectSizeUv / blurSize;
    vec2 lensShift = -surfaceNormal * lensMagnitude * uvScale;
    float effectiveBodyReach = min(bodyRefractionReach, minHalfSize);
    if (bodyRefraction == 1 && bodyRefractionStrength > 0.0 && effectiveBodyReach > 0.0
            && length(outwardDir) > 0.001) {
        float interiorDist = max(-dist, 0.0);
        float bodyT = 1.0 - clamp(interiorDist / effectiveBodyReach, 0.0, 1.0);
        float bodyProfile = 1.0 - sqrt(max(1.0 - bodyT * bodyT, 0.0));
        vec2 sampleDir = -outwardDir;
        vec2 dirAbs = max(abs(sampleDir), vec2(1e-3));
        vec2 roomToEdge = (halfBlurSize - sign(sampleDir) * position) / dirAbs;
        float available = max(min(roomToEdge.x, roomToEdge.y), 0.0);
        float bodyMagnitude = min(bodyRefractionStrength * refractionStrength * 40.0, available * 0.85);
        lensShift -= outwardDir * bodyMagnitude * bodyProfile * uvScale;
    }
    float refractionMagnitude = lensMagnitude * refractionStrength;
    vec4 color = processSample(texUnit, uv, glassNormal, ior,
                               refractionRGBFringing, refractionMagnitude, uvScale, lensShift);
    return GlassFragment(color, dist, concaveFactor);
}

// ---- rim.glsl ----
uniform vec3 glowColor;
uniform float glowStrength;
uniform int edgeLighting;
uniform int rimGlow;
uniform float glowOffset;
uniform int rimGlowColorMix;
uniform int rimSpecular;
uniform float rimSpecularScale;
uniform float rimWidth;
uniform int rimSpecularTopLeft;
uniform int rimSpecularTopRight;
uniform int rimSpecularBottomLeft;
uniform int rimSpecularBottomRight;
uniform vec3 rimSpecularTopLeftColor;
uniform vec3 rimSpecularTopRightColor;
uniform vec3 rimSpecularBottomLeftColor;
uniform vec3 rimSpecularBottomRightColor;
uniform int rimAdaptToRefraction;
uniform float rimAdaptMultiplier;

vec3 glassGlow(vec2 position, GlassFragment s) {
    vec3 outline = s.color.rgb;
    if (edgeLighting == 1) outline += (s.color.rgb * s.concaveFactor);
    return outline;
}
vec3 glowTintFromBackdrop(vec3 glow, vec3 backdrop) {
    vec3 glowLab = linearToOklab(srgbToLinear(clamp(glow, 0.0, 1.0)));
    vec3 backLab = linearToOklab(srgbToLinear(clamp(backdrop, 0.0, 1.0)));
    float glowChroma = length(glowLab.gb);
    float cap = max(0.30, glowChroma);
    vec2 chroma = glowLab.gb + backLab.gb * 2.0;
    float c = length(chroma);
    if (c > cap) { chroma *= cap / c; c = cap; }
    float added = max(c - glowChroma, 0.0);
    float lum = clamp(glowLab.x + added * (backLab.x - glowLab.x - 0.85), 0.0, 1.0);
    return linearToSrgb(clamp(oklabToLinear(vec3(lum, chroma)), 0.0, 1.0));
}
vec3 glassOutline(vec2 position, GlassFragment s, vec3 untinted) {
    vec3 outline = s.color.rgb;
    vec2 halfSize = blurSize * 0.5;
    float bevelScale = physicallyBasedRefraction == 1 ? refractionBevelIntensity : 1.0;
    float edgeBand = max(clamp(edgeSizePixels, 0.1, min(halfSize.x, halfSize.y) * 0.9)
                         * bevelScale * rimAdaptMultiplier, 0.1);
    float width = rimAdaptToRefraction == 1 ? edgeBand / 3.5 : rimWidth;
    if (rimGlow == 1 && glowStrength > 0.0) {
        vec2 edgeDist = halfSize - abs(position);
        vec2 n = position / halfSize;
        float cornerBlend = min(blurSize.x, blurSize.y) * 0.25;
        float horizontalEdge = smoothstep(-cornerBlend, cornerBlend, edgeDist.x - edgeDist.y);
        vec2 lightPos = vec2(glowOffset, 1.0);
        float pointLight = max(1.0 - smoothstep(0.0, 1.0, distance(n, lightPos)),
                               1.0 - smoothstep(0.0, 1.0, distance(n, -lightPos)));
        float lightWeight = mix(horizontalEdge, pointLight, abs(glowOffset));
        float falloff = exp(s.dist / (2.0 * width));
        if (rimAdaptToRefraction == 1) {
            float edge = 1.0 - clamp(-s.dist / edgeBand, 0.0, 1.0);
            falloff = 1.0 - sqrt(1.0 - pow(smoothstep(0.0, 1.0, edge), refractionNormalPow));
        }
        float glowMask = glowStrength * lightWeight * falloff;
        vec3 tint = rimGlowColorMix == 1 ? glowTintFromBackdrop(glowColor, untinted) : glowColor;
        outline = mix(outline, tint, glowMask);
    }
    if (rimSpecular == 1 && rimSpecularScale > 0.0) {
        float specWidth = width * rimSpecularScale;
        float edgeMask = smoothstep(0.0, -2.0 * specWidth, s.dist);
        float borderInner = smoothstep(-1.0 * specWidth, -3.0 * specWidth, s.dist);
        float edgeProfile = edgeMask - borderInner;
        float thicknessShadow = pow(edgeProfile, 0.9);
        float leftMask = 1.0 - smoothstep(-blurSize.x * 0.7, blurSize.x * 0.7, position.x);
        float rightMask = smoothstep(-blurSize.x * 0.7, blurSize.x * 0.7, position.x);
        float bottomMask = 1.0 - smoothstep(-blurSize.y * 0.7, blurSize.y * 0.7, position.y);
        float topMask = smoothstep(-blurSize.y * 0.7, blurSize.y * 0.7, position.y);
        float tlMask = topMask * leftMask * float(rimSpecularTopLeft);
        float trMask = topMask * rightMask * float(rimSpecularTopRight);
        float blMask = bottomMask * leftMask * float(rimSpecularBottomLeft);
        float brMask = bottomMask * rightMask * float(rimSpecularBottomRight);
        outline = mix(outline, rimSpecularTopLeftColor, clamp(thicknessShadow * tlMask, 0.0, 1.0));
        outline = mix(outline, rimSpecularTopRightColor, clamp(thicknessShadow * trMask, 0.0, 1.0));
        outline = mix(outline, rimSpecularBottomLeftColor, clamp(thicknessShadow * blMask, 0.0, 1.0));
        outline = mix(outline, rimSpecularBottomRightColor, clamp(thicknessShadow * brMask, 0.0, 1.0));
    }
    return outline;
}

// ---- glass.glsl (plain refraction + glass()) ----
vec4 roundedRectangle(vec2 fragCoord, vec3 color, vec4 cornerRadius) {
    vec2 halfblurSize = blurSize * 0.5;
    vec2 p = fragCoord - halfblurSize;
    float dist = roundedRectangleDist(p, halfblurSize, cornerRadius);
    if (dist <= 0.0) return vec4(color, 1.0);
    float s = smoothstep(0.0, 1.0, dist);
    return vec4(color, mix(1.0, 0.0, s));
}
GlassFragment glassRefraction(vec2 position, vec2 halfBlurSize, vec4 cornerRadius,
                              float dist, float concaveFactor) {
    const float h = 1.0;
    vec2 gradient = vec2(
        roundedRectangleDist(position + vec2(h, 0), halfBlurSize, cornerRadius)
            - roundedRectangleDist(position - vec2(h, 0), halfBlurSize, cornerRadius),
        roundedRectangleDist(position + vec2(0, h), halfBlurSize, cornerRadius)
            - roundedRectangleDist(position - vec2(0, h), halfBlurSize, cornerRadius));
    vec2 normal = length(gradient) > 0.0 ? -normalize(gradient) : vec2(0.0, 1.0);
    float finalStrength = min(0.4 * concaveFactor * refractionStrength, 1.0);
    vec2 refractOffsetG = -normal.xy * finalStrength;
    vec2 refractOffsetR = -normal.xy * finalStrength;
    vec2 refractOffsetB = -normal.xy * finalStrength;
    float fringingFactor = refractionRGBFringing * 0.3;
    if (fringingFactor > 0.0) {
        refractOffsetR = -normal.xy * (finalStrength * (1.0 + fringingFactor));
        refractOffsetB = -normal.xy * (finalStrength * (1.0 - fringingFactor));
    }
    // upstream offsets are in region-uv units; scale to viewport uv
    vec2 coordR = clamp(uv - refractOffsetR * rectSizeUv, 0.0, 1.0);
    vec2 coordG = clamp(uv - refractOffsetG * rectSizeUv, 0.0, 1.0);
    vec2 coordB = clamp(uv - refractOffsetB * rectSizeUv, 0.0, 1.0);
    vec4 color = vec4(texture(texUnit, coordR).r, texture(texUnit, coordG).g,
                      texture(texUnit, coordB).b, texture(texUnit, coordG).a);
    return GlassFragment(color, dist, concaveFactor);
}
// Backdrop-adaptive tint: keep the image's hue, drop it to a dark
// glass lightness. OKLab a/b from the (blurred, refracted) backdrop
// pixel, damped to 55% and capped at 0.055 chroma so saturated
// images tint the glass their colour without going neon, and a
// neutral backdrop (a/b ~ 0) yields neutral dark glass — no fixed
// red/plum cast. L 0.21 matches the old tint's darkness so white
// text contrast is unchanged.
vec3 adaptiveTintColor(vec3 backdrop) {
    vec3 lab = linearToOklab(srgbToLinear(clamp(backdrop, 0.0, 1.0)));
    vec2 chroma = lab.gb * 0.55;
    float c = length(chroma);
    if (c > 0.055) chroma *= 0.055 / c;
    return linearToSrgb(clamp(oklabToLinear(vec3(0.21, chroma)), 0.0, 1.0));
}
float adjustedTintStrength(float baseTintStrength, vec3 backgroundColor) {
    float strength = clamp(baseTintStrength, 0.0, 1.0);
    const vec3 grayscaleWeights = vec3(0.299, 0.587, 0.114);
    float backgroundGray = dot(backgroundColor, grayscaleWeights);
    float finalScale = clamp(abs(backgroundGray - tintGray), 0.0, 1.0);
    float rangedScale = mix(autoTintAlphaRange.x, autoTintAlphaRange.y, finalScale);
    float localStrength = strength * rangedScale;
    float useLocal = step(0.5, float(autoTintAlpha)) * step(0.001, strength);
    return mix(strength, localStrength, useLocal);
}
vec4 glass(vec4 sum, vec4 cornerRadius, vec2 localPx) {
    vec2 halfBlurSize = blurSize * 0.5;
    float minHalfSize = min(halfBlurSize.x, halfBlurSize.y);
    vec2 position = localPx - halfBlurSize.xy;
    float dist = roundedRectangleDist(position, halfBlurSize, cornerRadius);
    if (dist >= 0.0) return sum;
    float minEsp = clamp(edgeSizePixels, 0.1, minHalfSize * 0.9);
    float edgeFactor = 1.0 - clamp(abs(dist) / minEsp, 0.0, 1.0);
    float concaveFactor = 1.0 - sqrt(1.0 - pow(smoothstep(0.0, 1.0, edgeFactor), refractionNormalPow));
    GlassFragment s;
    if (refractionStrength > 0.0) {
        vec4 r = clamp(cornerRadius * 2.0, min(64.0, minHalfSize), min(128.0, minHalfSize));
        // (upstream uses a ternary; GLSL ES forbids it for structs)
        if (physicallyBasedRefraction == 0) {
            s = glassRefraction(position, halfBlurSize, r, dist, concaveFactor);
        } else {
            s = snellsRefraction(position, halfBlurSize, r, minHalfSize, dist, concaveFactor);
        }
    } else {
        s = GlassFragment(sum, dist, concaveFactor);
    }
    vec3 rgb = s.concaveFactor < 1.0 ? glassGlow(position, s) : s.color.rgb;
    vec3 untinted = rgb;
    s.color.rgb = mix(rgb, adaptiveTintColor(rgb),
                      adjustedTintStrength(tintStrength, rgb));
    vec3 final = glassOutline(position, s, untinted);
    return roundedRectangle(localPx, final, cornerRadius);
}

// ---- onscreen_rounded.glsl ----
void main(void) {
    vec2 localUv = (uv - rectOrigin) / rectSizeUv;
    vec2 localPx = localUv * blurSize;
    vec2 halfBlurSize = blurSize * 0.5;
    vec2 position = localPx - halfBlurSize.xy;
    float dist = roundedRectangleDist(position, halfBlurSize, cornerRadius);
    vec4 sum = vec4(0);
    if (dist <= 0.0) {
        sum = texture(texUnit, uv + vec2(-halfpixel.x * 2.0, 0.0) * offset);
        sum += texture(texUnit, uv + vec2(-halfpixel.x, halfpixel.y) * offset) * 2.0;
        sum += texture(texUnit, uv + vec2(0.0, halfpixel.y * 2.0) * offset);
        sum += texture(texUnit, uv + vec2(halfpixel.x, halfpixel.y) * offset) * 2.0;
        sum += texture(texUnit, uv + vec2(halfpixel.x * 2.0, 0.0) * offset);
        sum += texture(texUnit, uv + vec2(halfpixel.x, -halfpixel.y) * offset) * 2.0;
        sum += texture(texUnit, uv + vec2(0.0, -halfpixel.y * 2.0) * offset);
        sum += texture(texUnit, uv + vec2(-halfpixel.x, -halfpixel.y) * offset) * 2.0;
        sum /= 12.0;
    }
    sum = glass(sum, cornerRadius, localPx);
    // rounded-box SDF mask, fwidth-antialiased (onscreen_rounded)
    float f = dist;
    float df = fwidth(f);
    float mask = 1.0 - clamp(0.5 + f / max(df, 1e-5), 0.0, 1.0);
    sum *= mask;
    if (useOklabSaturation == 1) sum.rgb = oklabSaturate(sum.rgb, saturation);
    // Final-quantization dither, interleaved gradient noise
    // (Jimenez) amplified x2.4 to +/-1.2 LSB (same factor as the
    // wallpaper deband): pill backing gradient and panel tints
    // composite over this canvas in 8-bit and scale the dither
    // down; at x1.6 (+/-0.8) Hanekawa still saw tag-box banding
    // in the real app (2026-12-31). x2.4 keeps >= +/-0.5 LSB
    // after those tints. This is not the removed grain/noise
    // pass -- high-frequency blue/IGN pattern, invisible as grain.
    float ign = fract(52.9829189 * fract(dot(gl_FragCoord.xy,
        vec2(0.06711056, 0.00583715))));
    sum.rgb += (ign - 0.5) * 2.4 / 255.0 * mask;
    fragColor = sum * opacity;
}`;

    // noise.glsl, masked by the same rounded-rect SDF so the additive
    // dither can never paint square corners outside the glass.
    const NOISE = `#version 300 es
precision highp float;
uniform sampler2D texUnit;
uniform vec2 noiseTextureSize;
uniform vec2 blurSize;
uniform vec4 cornerRadius;
uniform vec2 rectOrigin;
uniform vec2 rectSizeUv;
in vec2 uv;
out vec4 fragColor;
float roundedRectangleDist(vec2 p, vec2 b, vec4 cornerRadius) {
    float r = p.x > 0.0
        ? (p.y > 0.0 ? cornerRadius.y : cornerRadius.w)
        : (p.y > 0.0 ? cornerRadius.x : cornerRadius.z);
    vec2 q = abs(p) - b + r;
    return min(max(q.x, q.y), 0.0) + length(max(q, 0.0)) - r;
}
void main(void) {
    vec2 localPx = (uv - rectOrigin) / rectSizeUv * blurSize;
    float dist = roundedRectangleDist(localPx - blurSize * 0.5, blurSize * 0.5, cornerRadius);
    float mask = 1.0 - clamp(0.5 + dist / max(fwidth(dist), 1e-5), 0.0, 1.0);
    vec2 uvNoise = vec2(gl_FragCoord.xy / noiseTextureSize);
    fragColor = vec4(texture(texUnit, uvNoise).rrr, 0) * mask;
}`;

    const state = {
        canvas: null, gl: null, programs: null, vao: null,
        levels: [], srcTex: null, noiseTex: null,
        width: 0, height: 0, raf: 0, signature: '', sourceKey: '',
        failed: false, active: false, renders: 0, surfaces: 0, lastError: '',
    };

    function compile(gl, type, src) {
        const sh = gl.createShader(type);
        gl.shaderSource(sh, src);
        gl.compileShader(sh);
        if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
            const log = gl.getShaderInfoLog(sh);
            gl.deleteShader(sh);
            throw new Error('glass shader compile: ' + log);
        }
        return sh;
    }

    function program(gl, fragSrc) {
        const p = gl.createProgram();
        gl.attachShader(p, compile(gl, gl.VERTEX_SHADER, VERT));
        gl.attachShader(p, compile(gl, gl.FRAGMENT_SHADER, fragSrc));
        gl.linkProgram(p);
        if (!gl.getProgramParameter(p, gl.LINK_STATUS)) {
            throw new Error('glass shader link: ' + gl.getProgramInfoLog(p));
        }
        const uniforms = {};
        const n = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS);
        for (let i = 0; i < n; i++) {
            const info = gl.getActiveUniform(p, i);
            uniforms[info.name] = gl.getUniformLocation(p, info.name);
        }
        return { p, u: uniforms };
    }

    function makeTexture(gl, w, h, filter, float) {
        const tex = gl.createTexture();
        gl.bindTexture(gl.TEXTURE_2D, tex);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filter);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, filter);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
        if (w && float) {
            gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F, w, h, 0,
                gl.RGBA, gl.HALF_FLOAT, null);
        } else if (w) {
            gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, w, h, 0,
                gl.RGBA, gl.UNSIGNED_BYTE, null);
        }
        return tex;
    }

    function init() {
        if (state.gl || state.failed) return !state.failed;
        const viewer = document.getElementById('galleryViewer');
        if (!viewer) return false;
        const canvas = document.createElement('canvas');
        canvas.className = 'glass-shader-canvas';
        canvas.setAttribute('aria-hidden', 'true');
        const gl = canvas.getContext('webgl2', {
            alpha: true, premultipliedAlpha: true, antialias: false,
            depth: false, stencil: false, preserveDrawingBuffer: false,
        });
        if (!gl) { state.failed = true; return false; }
        // Float blur levels: RGBA8 half-res levels posterized slow
        // gradients before the final dither ever saw them — the
        // tag-box banding that survived x1.6 dither (Hanekawa
        // 2026-12-31). Same float-FBO approach as the wallpaper
        // deband in appearance.js; RGBA8 fallback where no float
        // render targets exist.
        state.floatOk = !!(gl.getExtension('EXT_color_buffer_float')
            || gl.getExtension('EXT_color_buffer_half_float'));
        if (state.floatOk) gl.getExtension('OES_texture_half_float_linear');
        try {
            state.programs = {
                down: program(gl, DOWN), up: program(gl, UP),
                onscreen: program(gl, ONSCREEN), noise: program(gl, NOISE),
            };
            const vao = gl.createVertexArray();
            gl.bindVertexArray(vao);
            const buf = gl.createBuffer();
            gl.bindBuffer(gl.ARRAY_BUFFER, buf);
            gl.bufferData(gl.ARRAY_BUFFER,
                new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
            gl.enableVertexAttribArray(0);
            gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
            state.vao = vao;
            state.srcTex = makeTexture(gl, 0, 0, gl.LINEAR);
            // noise.glsl texture: 256x256 grayscale, uniform [0, strength),
            // NEAREST + REPEAT (blur.cpp ensureNoiseTexture).
            const size = CONFIG.noiseSize;
            const data = new Uint8Array(size * size * 4);
            for (let i = 0; i < size * size; i++) {
                const v = Math.floor(Math.random() * CONFIG.noiseStrength);
                data[i * 4] = data[i * 4 + 1] = data[i * 4 + 2] = v;
                data[i * 4 + 3] = 255;
            }
            state.noiseTex = gl.createTexture();
            gl.bindTexture(gl.TEXTURE_2D, state.noiseTex);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.REPEAT);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.REPEAT);
            gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, size, size, 0,
                gl.RGBA, gl.UNSIGNED_BYTE, data);
        } catch (e) {
            state.failed = true;
            state.lastError = String(e && e.message || e);
            return false;
        }
        canvas.addEventListener('webglcontextlost', (e) => {
            e.preventDefault();
            setActive(false);
            state.signature = '';
        });
        canvas.addEventListener('webglcontextrestored', () => {
            state.failed = false;
            state.gl = null;
            state.canvas.remove();
            state.canvas = null;
            state.signature = '';
        });
        viewer.appendChild(canvas);
        state.canvas = canvas;
        state.gl = gl;
        return true;
    }

    function setActive(on) {
        state.active = on;
        if (on) document.documentElement.dataset.glassShader = 'on';
        else delete document.documentElement.dataset.glassShader;
    }

    function eligible() {
        if (state.failed) return false;
        try {
            if (localStorage.getItem('rems_glass_shader') === 'off') return false;
        } catch (e) { /* ignore */ }
        if (document.documentElement.dataset.effects !== 'full') return false;
        if (window.matchMedia('(prefers-reduced-transparency: reduce)').matches) return false;
        if (window.matchMedia('(forced-colors: active)').matches) return false;
        const viewer = document.getElementById('galleryViewer');
        if (!viewer || viewer.classList.contains('u-hidden')) return false;
        if (getComputedStyle(viewer).display === 'none') return false;
        // Never refract a privacy-blurred image into the chrome; the
        // CSS backdrop over the blurred <img> stays in charge there.
        if (document.body.classList.contains('blur-nsfw')
            && viewer.classList.contains('is-nsfw')
            && !viewer.classList.contains('viewer-unblurred')) return false;
        return true;
    }

    // The displayed backdrop source: painter canvas first (it is the
    // exact pixels on screen), then the <img>, then video.
    function sourceElement() {
        const cv = document.getElementById('galleryViewerCanvas');
        if (cv && cv.width > 1 && getComputedStyle(cv).display !== 'none'
            && cv.getBoundingClientRect().width > 0) return cv;
        const img = document.getElementById('galleryViewerImg');
        if (img && img.complete && img.naturalWidth > 0
            && getComputedStyle(img).display !== 'none'
            && img.getBoundingClientRect().width > 0) return img;
        const video = document.querySelector('.gallery-video-wrap video');
        if (video && video.readyState >= 2 && video.videoWidth > 0) return video;
        return null;
    }

    function radiusOf(el, rect) {
        const cs = getComputedStyle(el);
        const parse = (v) => {
            const n = parseFloat(v) || 0;
            return v.includes('%') ? n / 100 * Math.min(rect.width, rect.height) : n;
        };
        // CSS order TL TR BR BL -> shader order BL TR BR TL (y-up).
        return [
            parse(cs.borderBottomLeftRadius), parse(cs.borderTopRightRadius),
            parse(cs.borderBottomRightRadius), parse(cs.borderTopLeftRadius),
        ];
    }

    function surfaces() {
        const out = [];
        const add = (el, tint, glow, rim, opts) => {
            if (!el) return;
            const rect = el.getBoundingClientRect();
            if (rect.width < 4 || rect.height < 4) return;
            const cs = getComputedStyle(el);
            if (cs.display === 'none' || cs.visibility === 'hidden') return;
            if (parseFloat(cs.opacity) < 0.05) return;
            out.push({ rect, radii: radiusOf(el, rect), tint, glow,
                       rim: rim || CONFIG.rimWidth,
                       // Hanekawa 2026-12-31: no ring around the round
                       // buttons (edge:false) and no grain on the tag
                       // box/pills (noise:false).
                       edge: !opts || opts.edge !== false,
                       noise: !opts || opts.noise !== false,
                       refraction: opts && opts.refraction !== undefined
                           ? opts.refraction : 1 });
        };
        // Top bar: the round chrome buttons (+ zoom label) and nav.
        // Base tints are auto-scaled per pixel (see CONFIG): these
        // are the bright-backdrop values, dark backdrops go clearer.
        document.querySelectorAll(
            '.gallery-viewer-top-btn, .gallery-viewer-nav')
            .forEach((el) => add(el, 0.18, 0, undefined, { edge: false, refraction: 0.25 }));
        // Tags/meta panel (collapsed bar and expanded panel alike)
        // only under the Customize "glass" material: frost/solid
        // tag boxes are pure CSS recipes in shell.css and must not
        // get the shader lens painted under them.
        const meta = document.documentElement.dataset.surface === 'glass'
            ? document.getElementById('galleryViewerMeta') : null;
        // Expanded panel is a reading surface: stronger tint than
        // the collapsed bar so tag text survives white images
        // (Hanekawa 2026-12-31); collapsed keeps the clean glass.
        const metaExpanded = meta
            && meta.matches(':hover, .menu-pin, .band-pin, :focus-within');
        add(meta, metaExpanded ? 0.34 : 0.22, 0.65, undefined,
            { noise: false });
        // Tag pills: chip glass inside the expanded panel, drawn
        // after the panel so each chip replaces the panel glass with
        // its own rimmed lens (darker base tint than the panel, so
        // pastel category text stays readable on bright backdrops).
        // Only while expanded, only
        // pills fully inside the (scrollable) tags box — a pill
        // clipped by the box must not paint its full rect — capped
        // so a huge tag list cannot flood the frame.
        if (meta && meta.matches(':hover, .menu-pin, .band-pin')) {
            const box = meta.querySelector('.g-meta-tags');
            if (box) {
                const br = box.getBoundingClientRect();
                let pills = 0;
                for (const el of box.querySelectorAll('.g-tag-pill')) {
                    if (pills >= 64) break;
                    const r = el.getBoundingClientRect();
                    if (r.left < br.left - 1 || r.right > br.right + 1
                        || r.top < br.top - 1 || r.bottom > br.bottom + 1) continue;
                    // 0.60: pastel category text on a white image
                    // needs the chip itself dark (0.38 left it ~1.6:1)
                    add(el, 0.60, 0.40, 1.4, { noise: false });
                    pills++;
                }
            }
        }
        // Filmstrip dock.
        add(document.querySelector('.viewer-filmstrip'), 0.24, 0.50);
        return out;
    }

    function ensureLevels(gl, w, h) {
        if (state.width === w && state.height === h && state.levels.length) return;
        state.width = w; state.height = h;
        state.canvas.width = w; state.canvas.height = h;
        for (const lvl of state.levels) {
            gl.deleteTexture(lvl.tex); gl.deleteFramebuffer(lvl.fbo);
        }
        state.levels = [];
        for (let i = 1; i <= CONFIG.iterations; i++) {
            const lw = Math.max(1, Math.round(w / (2 ** i)));
            const lh = Math.max(1, Math.round(h / (2 ** i)));
            const tex = makeTexture(gl, lw, lh, gl.LINEAR, state.floatOk);
            const fbo = gl.createFramebuffer();
            gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
            gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0,
                gl.TEXTURE_2D, tex, 0);
            state.levels.push({ tex, fbo, w: lw, h: lh });
        }
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        state.sourceKey = '';
    }

    function drawQuad(gl, prog, target) {
        gl.useProgram(prog.p);
        gl.bindVertexArray(state.vao);
        gl.bindFramebuffer(gl.FRAMEBUFFER, target ? target.fbo : null);
        gl.viewport(0, 0, target ? target.w : state.width,
            target ? target.h : state.height);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    }

    function render() {
        const viewer = document.getElementById('galleryViewer');
        const src = sourceElement();
        if (!src) { setActive(false); return false; }
        const dpr = Math.min(window.devicePixelRatio || 1, CONFIG.maxDpr);
        const vw = window.innerWidth, vh = window.innerHeight;
        const w = Math.max(2, Math.round(vw * dpr));
        const h = Math.max(2, Math.round(vh * dpr));
        const gl = state.gl;
        ensureLevels(gl, w, h);

        const srcRect = src.getBoundingClientRect();
        const animated = src.tagName === 'VIDEO'
            || (typeof viewerAnimatedRaster !== 'undefined' && viewerAnimatedRaster);
        const key = [src.tagName, src.currentSrc || src.src || '',
            srcRect.left, srcRect.top, srcRect.width, srcRect.height,
            src.width || src.naturalWidth || src.videoWidth,
            src.height || src.naturalHeight || src.videoHeight].join('|');
        const surf = surfaces();
        const sig = key + '#' + surf.map((s) => [
            s.rect.left, s.rect.top, s.rect.width, s.rect.height,
            s.radii.join(','), s.tint, s.glow, s.rim].join(':')).join(';')
            + '#' + viewer.className
            + '#' + document.documentElement.dataset.surface
            + '#' + document.documentElement.dataset.theme
            + '#' + document.documentElement.dataset.effects;
        if (!animated && sig === state.signature && state.active) return true;
        state.signature = sig;
        state.surfaces = surf.length;
        if (!surf.length) { setActive(false); return false; }

        // Upload the backdrop (downscaled by the GPU sampler; the
        // source rect transform maps viewport uv onto the image).
        gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
        gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, state.srcTex);
        try {
            gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, gl.RGBA,
                gl.UNSIGNED_BYTE, src);
        } catch (e) {
            setActive(false);
            return false;
        }
        state.sourceKey = key;

        const offset = CONFIG.blurOffset * CONFIG.finetune;
        gl.disable(gl.BLEND);
        // Downsample: source -> level1 -> level2 -> level3.
        let readTex = state.srcTex, readW = w, readH = h;
        for (let i = 0; i < CONFIG.iterations; i++) {
            const lvl = state.levels[i];
            const prog = state.programs.down;
            gl.useProgram(prog.p);
            gl.bindTexture(gl.TEXTURE_2D, readTex);
            gl.uniform1i(prog.u.texUnit, 0);
            gl.uniform1f(prog.u.offset, offset);
            gl.uniform2f(prog.u.halfpixel, 0.5 / readW, 0.5 / readH);
            if (i === 0) {
                // viewport uv (y-up) -> image uv (y-up after flip)
                gl.uniform4f(prog.u.srcRect,
                    -srcRect.left / srcRect.width,
                    -(vh - srcRect.bottom) / srcRect.height,
                    vw / srcRect.width, vh / srcRect.height);
            } else {
                gl.uniform4f(prog.u.srcRect, 0, 0, 1, 1);
            }
            drawQuad(gl, prog, lvl);
            readTex = lvl.tex; readW = lvl.w; readH = lvl.h;
        }
        // Upsample: level3 -> level2 -> level1, saturation compensation
        // on the i==2 step exactly as blur.cpp does.
        for (let i = CONFIG.iterations; i > 1; i--) {
            const read = state.levels[i - 1];
            const draw = state.levels[i - 2];
            const prog = state.programs.up;
            gl.useProgram(prog.p);
            gl.bindTexture(gl.TEXTURE_2D, read.tex);
            gl.uniform1i(prog.u.texUnit, 0);
            gl.uniform1f(prog.u.offset, offset);
            gl.uniform2f(prog.u.halfpixel, 0.5 / read.w, 0.5 / read.h);
            gl.uniform1f(prog.u.saturationCompensation,
                i === 2 ? CONFIG.saturationCompensation : 1.0);
            drawQuad(gl, prog, draw);
        }

        // Onscreen: one quad per surface, scissored to its rect, the
        // SDF mask doing the rounded corners. Premultiplied output.
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        gl.viewport(0, 0, w, h);
        gl.clearColor(0, 0, 0, 0);
        gl.clear(gl.COLOR_BUFFER_BIT);
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
        gl.enable(gl.SCISSOR_TEST);
        const level1 = state.levels[0];
        const prog = state.programs.onscreen;
        gl.useProgram(prog.p);
        gl.bindTexture(gl.TEXTURE_2D, level1.tex);
        const u = prog.u;
        gl.uniform1i(u.texUnit, 0);
        gl.uniform1f(u.offset, offset);
        gl.uniform2f(u.halfpixel, 0.5 / level1.w, 0.5 / level1.h);
        gl.uniform1f(u.opacity, 1.0);
        gl.uniform1i(u.useOklabSaturation, CONFIG.useOklabSaturation);
        gl.uniform1f(u.saturation, CONFIG.saturation);
        gl.uniform1f(u.tintGray, CONFIG.tintGray);
        gl.uniform2fv(u.autoTintAlphaRange, CONFIG.autoTintAlphaRange);
        gl.uniform1i(u.autoTintAlpha, CONFIG.autoTintAlpha);
        gl.uniform1f(u.edgeSizePixels, CONFIG.refractionEdgeSize * dpr);
        gl.uniform1f(u.refractionStrength, CONFIG.refractionStrength);
        gl.uniform1f(u.refractionNormalPow, CONFIG.refractionNormalPow);
        gl.uniform1f(u.refractionRGBFringing, CONFIG.refractionRGBFringing);
        gl.uniform1i(u.physicallyBasedRefraction, CONFIG.physicallyBasedRefraction);
        gl.uniform1f(u.refractionOffsetStrength, CONFIG.refractionOffsetStrength);
        gl.uniform1f(u.refractionBevelIntensity, CONFIG.refractionBevelIntensity);
        gl.uniform1i(u.bodyRefraction, CONFIG.bodyRefraction);
        gl.uniform1f(u.bodyRefractionReach, CONFIG.bodyRefractionReach * dpr);
        gl.uniform1f(u.bodyRefractionStrength, CONFIG.bodyRefractionStrength);
        gl.uniform3fv(u.glowColor, CONFIG.glowColor);
        gl.uniform1i(u.edgeLighting, CONFIG.edgeLighting);
        gl.uniform1i(u.rimGlow, CONFIG.rimGlow);
        gl.uniform1f(u.glowOffset, CONFIG.glowOffset);
        gl.uniform1i(u.rimGlowColorMix, CONFIG.rimGlowColorMix);
        gl.uniform1i(u.rimSpecular, CONFIG.rimSpecular);
        gl.uniform1f(u.rimSpecularScale, CONFIG.rimSpecularScale);
        gl.uniform1f(u.rimWidth, CONFIG.rimWidth * dpr);
        gl.uniform1i(u.rimSpecularTopLeft, CONFIG.rimSpecularTopLeft);
        gl.uniform1i(u.rimSpecularTopRight, CONFIG.rimSpecularTopRight);
        gl.uniform1i(u.rimSpecularBottomLeft, CONFIG.rimSpecularBottomLeft);
        gl.uniform1i(u.rimSpecularBottomRight, CONFIG.rimSpecularBottomRight);
        gl.uniform3f(u.rimSpecularTopLeftColor, 1, 1, 1);
        gl.uniform3f(u.rimSpecularTopRightColor, 1, 1, 1);
        gl.uniform3f(u.rimSpecularBottomLeftColor, 1, 1, 1);
        gl.uniform3f(u.rimSpecularBottomRightColor, 1, 1, 1);
        gl.uniform1i(u.rimAdaptToRefraction, CONFIG.rimAdaptToRefraction);
        gl.uniform1f(u.rimAdaptMultiplier, CONFIG.rimAdaptMultiplier);

        const noiseProg = state.programs.noise;
        for (const s of surf) {
            const x = Math.floor(s.rect.left * dpr);
            const yTop = Math.floor(s.rect.top * dpr);
            const sw = Math.ceil(s.rect.width * dpr);
            const sh = Math.ceil(s.rect.height * dpr);
            const y = h - yTop - sh;
            gl.scissor(x, y, sw, sh);
            gl.useProgram(prog.p);
            gl.bindTexture(gl.TEXTURE_2D, level1.tex);
            gl.uniform2f(u.blurSize, s.rect.width * dpr, s.rect.height * dpr);
            gl.uniform4f(u.cornerRadius,
                s.radii[0] * dpr, s.radii[1] * dpr,
                s.radii[2] * dpr, s.radii[3] * dpr);
            gl.uniform2f(u.rectOrigin, s.rect.left / vw, 1 - s.rect.bottom / vh);
            gl.uniform2f(u.rectSizeUv, s.rect.width / vw, s.rect.height / vh);
            gl.uniform1f(u.tintStrength, s.tint);
            gl.uniform1f(u.glowStrength, s.glow);
            gl.uniform1i(u.edgeLighting, s.edge ? CONFIG.edgeLighting : 0);
            gl.uniform1i(u.rimGlow, s.edge ? CONFIG.rimGlow : 0);
            gl.uniform1i(u.rimSpecular, s.edge ? CONFIG.rimSpecular : 0);
            gl.uniform1f(u.refractionStrength,
                CONFIG.refractionStrength * s.refraction);
            gl.uniform1f(u.rimWidth, s.rim * dpr);
            gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
            gl.bindVertexArray(state.vao);
            gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
            // Additive deband noise, SDF-masked (noise.glsl).
            // Skipped on the tag box/pills: no grain there at all.
            if (!s.noise) continue;
            gl.useProgram(noiseProg.p);
            gl.bindTexture(gl.TEXTURE_2D, state.noiseTex);
            gl.uniform1i(noiseProg.u.texUnit, 0);
            gl.uniform2f(noiseProg.u.noiseTextureSize,
                CONFIG.noiseSize, CONFIG.noiseSize);
            gl.uniform2f(noiseProg.u.blurSize,
                s.rect.width * dpr, s.rect.height * dpr);
            gl.uniform4f(noiseProg.u.cornerRadius,
                s.radii[0] * dpr, s.radii[1] * dpr,
                s.radii[2] * dpr, s.radii[3] * dpr);
            gl.uniform2f(noiseProg.u.rectOrigin,
                s.rect.left / vw, 1 - s.rect.bottom / vh);
            gl.uniform2f(noiseProg.u.rectSizeUv,
                s.rect.width / vw, s.rect.height / vh);
            gl.blendFunc(gl.ONE, gl.ONE);
            gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
        }
        gl.disable(gl.SCISSOR_TEST);
        gl.disable(gl.BLEND);
        state.renders++;
        setActive(true);
        return true;
    }

    function frame() {
        state.raf = requestAnimationFrame(frame);
        if (document.hidden) return;
        if (!eligible()) {
            if (state.active) setActive(false);
            state.signature = '';
            return;
        }
        if (!init()) return;
        try {
            render();
        } catch (e) {
            state.failed = true;
            state.lastError = String(e && e.message || e);
            setActive(false);
        }
    }

    // Debug/verification handle (read-only state + config).
    window.__glassShader = {
        config: CONFIG,
        get active() { return state.active; },
        get failed() { return state.failed; },
        get renders() { return state.renders; },
        get surfaces() { return state.surfaces; },
        get lastError() { return state.lastError; },
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', () => frame());
    } else {
        frame();
    }
})();
