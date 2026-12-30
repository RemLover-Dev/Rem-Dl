/* Tiled WebGL2 Linear-Light Lanczos3 — separate, removable GPU path.
 *
 * Why tiles: some shader translators (WebKitGTK's) compile fragment
 * shaders at mediump (16-bit int, ~11-bit float) regardless of the
 * declared precision. At full-image coordinates that destroys kernel
 * positions; at tile-local coordinates (<=128px) mediump is exact
 * enough. Each tile gets an integer anchor + fractional offset for the
 * first pixel's kernel center, computed here in JS doubles and passed
 * as uniforms; every operand inside the shader stays small.
 *
 * The startup probe first tries large tiles (<=1024px, kernel-center
 * extent <=2048) plus hardware sRGB decode (SRGB8_ALPHA8); stacks
 * whose precision collapses at those extents fail the probe and fall
 * back to small tiles / shader decode, then to the CPU path. Large
 * tiles cut a 4000x3000 -> 1200x900 render from ~2000 draw calls to
 * about 10, and hardware decode removes the per-tap pow().
 *
 * Removal: delete this file, its <script> tag in index.html, its entry
 * in the versioned-assets list in Rems_Dl.py, and the two
 * viewerGpuLanczosTiled hooks in script.js (paintViewer render chain,
 * clearViewerFitRaster release). The CPU worker path is untouched.
 *
 * Exposes window.viewerGpuLanczosTiled =
 * { render(image, dw, dh[, mitchell[, opts]]), release() }
 * opts.crop {x,y,w,h} renders only that source rect (deep zoom past
 * the full-raster cap); opts.sharpen adds a mild unsharp pass
 * (downscale only, off by default in Settings). Sources past the
 * 64 MP texture budget render in horizontal bands with kernel halo
 * overlap instead of falling back to the stepped browser draw.
 *
 * Color/depth: when the viewer pipeline is Display-P3 + float16
 * (viewerColorPipeline in viewer.js, verified not assumed), uploads
 * are RGBA16F from a P3 float16 crop canvas (browser color-manages
 * the source into P3; shader decodes the shared sRGB/P3 transfer
 * curve), the V pass renders to an RGBA16F target, and the result
 * bridges back through readPixels into a float16 P3 canvas — the
 * WebGL drawing buffer itself is 8-bit, so it is never the final
 * surface in float mode. Without float16, the drawing buffer is
 * tagged Display-P3 when supported and the final encode is Bayer
 * dithered so gradients don't band at 8 bits.
 * with the same contract as viewerGpuLanczos in script.js. A startup
 * probe (realistic 1024px case vs the CPU filter) disables it on stacks
 * where even the tiled math mismatches.
 */
'use strict';
window.viewerGpuLanczosTiled = (() => {
    const MAX_TAPS = 128;
    const VS_SRC = `#version 300 es
precision highp float;
uniform ivec2 uOrigin;
uniform ivec2 uTileSize;
uniform ivec2 uFrameSize;
uniform float uFlipY;
out vec2 vLocal;
void main() {
    vec2 e = vec2(float(gl_VertexID & 1), float((gl_VertexID >> 1) & 1));
    vec2 ext = vec2(uTileSize) + 2.0;
    vec2 pos = vec2(uOrigin) + e * ext - 1.0;
    vec2 loc = e * ext - 1.0;
    vLocal = vec2(loc.x, mix(loc.y, float(uTileSize.y) - loc.y, uFlipY));
    gl_Position = vec4(pos / vec2(uFrameSize) * 2.0 - 1.0, 0.0, 1.0);
}`;
    const FS_HEAD = `#version 300 es
precision highp float;
uniform sampler2D uTex;
uniform ivec2 uSrcSize;
uniform int uAnchor;
uniform float uFrac;
uniform float uRatio;
uniform int uMitchell;
const float PI = 3.14159265358979323846;
// Downscale: Lanczos3 (sharpest detail retention, controlled ringing).
// Upscale: Mitchell (B=C=1/3) — Lanczos3 overshoots/haloes on upscale,
// Mitchell is the classic reconstruction kernel there (Gwenview's
// SMOOTH_BEST was Mitchell before its sharper bicubic). Nearest takes
// over at >=400% in the caller for pixel peeping.
float kernel(float t) {
    if (uMitchell == 1) {
        if (t >= 2.0) return 0.0;
        float t2 = t * t, t3 = t2 * t;
        return t < 1.0
            ? (7.0 * t3 - 12.0 * t2 + 16.0 / 3.0) / 6.0
            : (-7.0 / 3.0 * t3 + 12.0 * t2 - 20.0 * t + 32.0 / 3.0) / 6.0;
    }
    if (t < 1e-6) return 1.0;
    if (t >= 3.0) return 0.0;
    float p = PI * t;
    float p3 = p / 3.0;
    return (sin(p) / p) * (sin(p3) / p3);
}`;
    const FS_H_SRC = FS_HEAD + `
in vec2 vLocal;
uniform int uOriginY;
uniform int uHwDecode;
out vec4 fragColor;
vec3 srgbToLinear(vec3 c) {
    // sign-preserving: out-of-gamut negatives and HDR >1 pass through
    vec3 a = abs(c);
    vec3 lo = a / 12.92;
    vec3 hi = pow((a + 0.055) / 1.055, vec3(2.4));
    return sign(c) * mix(lo, hi, step(vec3(0.04045), a));
}
void main() {
    int lx = int(vLocal.x);
    int py = uOriginY + int(vLocal.y);
    float scale = max(1.0, uRatio);
    int span = int(ceil(3.0 * scale));
    float centerRel = uFrac + float(lx) * uRatio;
    int mC = int(floor(centerRel));
    vec4 acc = vec4(0.0);
    float wsum = 0.0;
    for (int k = 0; k < 256; k++) {
        int m = mC - span - 1 + k;
        float fm = float(m);
        if (fm > centerRel + float(span)) break;
        int ix = uAnchor + m;
        if (ix < 0) continue;
        if (ix >= uSrcSize.x) break;
        float w = kernel(abs((fm - centerRel) / scale));
        vec4 s = texelFetch(uTex, ivec2(ix, py), 0);
        // SRGB8_ALPHA8 uploads arrive already linear; RGBA8 needs the pow.
        vec3 lin = (uHwDecode == 1 ? s.rgb : srgbToLinear(s.rgb)) * s.a;
        acc += vec4(lin, s.a) * w;
        wsum += w;
    }
    fragColor = wsum > 1e-8 ? acc / wsum : vec4(0.0);
}`;
    const FS_V_SRC = FS_HEAD + `
in vec2 vLocal;
uniform int uOriginX;
uniform int uDither;
out vec4 fragColor;
vec3 linearToSrgb(vec3 c) {
    // no SDR ceiling: HDR highlights >1 and out-of-gamut negatives
    // pass (float target); an 8-bit surface clamps only at present
    vec3 a = abs(c);
    vec3 lo = 12.92 * a;
    vec3 hi = 1.055 * pow(a, vec3(1.0 / 2.4)) - 0.055;
    return sign(c) * mix(lo, hi, step(vec3(0.0031308), a));
}
void main() {
    int ly = int(vLocal.y);
    int px = uOriginX + int(vLocal.x);
    float scale = max(1.0, uRatio);
    int span = int(ceil(3.0 * scale));
    float centerRel = uFrac + float(ly) * uRatio;
    int mC = int(floor(centerRel));
    vec4 acc = vec4(0.0);
    float wsum = 0.0;
    for (int k = 0; k < 256; k++) {
        int m = mC - span - 1 + k;
        float fm = float(m);
        if (fm > centerRel + float(span)) break;
        int iy = uAnchor + m;
        if (iy < 0) continue;
        if (iy >= uSrcSize.y) break;
        float w = kernel(abs((fm - centerRel) / scale));
        acc += texelFetch(uTex, ivec2(px, iy), 0) * w;
        wsum += w;
    }
    vec4 norm = wsum > 1e-8 ? acc / wsum : vec4(0.0);
    float a = clamp(norm.a, 0.0, 1.0);
    vec3 lin = (a > 1e-5) ? norm.rgb / a : vec3(0.0);
    vec3 enc = linearToSrgb(lin);
    if (uDither == 1) {
        // Final quantization to an 8-bit surface: ordered Bayer
        // dither (+-0.5 LSB) instead of banding on smooth gradients.
        ivec2 bp = ivec2(gl_FragCoord.xy) & 3;
        int idx = bp.y * 4 + bp.x;
        float bayer = idx == 0 ? 0.0 : idx == 1 ? 8.0 : idx == 2 ? 2.0 :
            idx == 3 ? 10.0 : idx == 4 ? 12.0 : idx == 5 ? 4.0 :
            idx == 6 ? 14.0 : idx == 7 ? 6.0 : idx == 8 ? 3.0 :
            idx == 9 ? 11.0 : idx == 10 ? 1.0 : idx == 11 ? 9.0 :
            idx == 12 ? 15.0 : idx == 13 ? 7.0 : idx == 14 ? 13.0 : 5.0;
        // pure black stays pure black (OLED): no dither noise at 0
        enc += ((bayer + 0.5) / 16.0 - 0.5) / 255.0 * step(vec3(1e-6), enc);
    }
    fragColor = vec4(enc, a);
}`;
    // Optional post-downscale unsharp (Settings, off by default): mild
    // 0.4 amount against a 3x3 gaussian. Pixels with any non-opaque
    // neighbour pass through untouched so alpha edges don't halo.
    // Samples the V-pass texture in canvas layout (row 0 = bottom),
    // so gl_FragCoord addresses it directly.
    const FS_S_SRC = `#version 300 es
precision highp float;
uniform sampler2D uTex;
uniform ivec2 uSrcSize;
uniform int uDither;
out vec4 fragColor;
vec3 dithered(vec3 c) {
    if (uDither != 1) return c;
    ivec2 bp = ivec2(gl_FragCoord.xy) & 3;
    int idx = bp.y * 4 + bp.x;
    float bayer = idx == 0 ? 0.0 : idx == 1 ? 8.0 : idx == 2 ? 2.0 :
        idx == 3 ? 10.0 : idx == 4 ? 12.0 : idx == 5 ? 4.0 :
        idx == 6 ? 14.0 : idx == 7 ? 6.0 : idx == 8 ? 3.0 :
        idx == 9 ? 11.0 : idx == 10 ? 1.0 : idx == 11 ? 9.0 :
        idx == 12 ? 15.0 : idx == 13 ? 7.0 : idx == 14 ? 13.0 : 5.0;
    return c + ((bayer + 0.5) / 16.0 - 0.5) / 255.0 * step(vec3(1e-6), c);
}
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    vec4 center = texelFetch(uTex, p, 0);
    if (center.a < 0.999 || p.x < 1 || p.y < 1 ||
        p.x >= uSrcSize.x - 1 || p.y >= uSrcSize.y - 1) {
        fragColor = vec4(dithered(center.rgb), center.a);
        return;
    }
    vec3 blur = vec3(0.0);
    float wsum = 0.0;
    for (int dy = -1; dy <= 1; dy++) {
        for (int dx = -1; dx <= 1; dx++) {
            vec4 s = texelFetch(uTex, p + ivec2(dx, dy), 0);
            if (s.a < 0.999) { fragColor = vec4(dithered(center.rgb), center.a); return; }
            float w = (dx == 0 && dy == 0) ? 4.0 : (dx == 0 || dy == 0) ? 2.0 : 1.0;
            blur += s.rgb * w;
            wsum += w;
        }
    }
    blur /= wsum;
    fragColor = vec4(dithered(max(center.rgb + 0.4 * (center.rgb - blur), vec3(0.0))), center.a);
}`;

    let supported = null;
    let canvas = null, gl = null, maxTex = 0;
    let progH = null, progV = null, progS = null, vao = null, fbo = null;
    let uH = null, uV = null, uS = null;
    let srcTex = null, srcImage = null, srcW = 0, srcH = 0;
    let fboTex = null, fboW = 0, fboH = 0;
    let sharpTex = null, sharpW = 0, sharpH = 0;
    let outTex = null, outTexW = 0, outTexH = 0;
    let rasterCanvas = null;
    // floatPipe: RGBA16F upload/target + float16 readback bridge.
    // glP3: drawing buffer tagged Display-P3 (8-bit mode).
    let floatPipe = false, glP3 = false;
    let lastImage = null, lastDw = 0, lastDh = 0, lastKey = '';
    // Probe-validated mode: large tiles + hardware sRGB decode first,
    // small tiles / shader decode as the mediump-safe fallback.
    let tileLarge = true, srgbTex = true;
    const probeExpected = new Map();
    const failedImages = new WeakSet();

    function resetState() {
        progH = progV = progS = vao = fbo = fboTex = srcTex = sharpTex = outTex = uH = uV = uS = null;
        rasterCanvas = null;
        floatPipe = false;
        glP3 = false;
        srcImage = lastImage = null;
        srcW = srcH = fboW = fboH = sharpW = sharpH = lastDw = lastDh = 0;
        lastKey = '';
        tileLarge = true;
        srgbTex = true;
    }
    function compile(ctx, type, src) {
        const s = ctx.createShader(type);
        if (!s) return null;
        ctx.shaderSource(s, src);
        ctx.compileShader(s);
        if (!ctx.getShaderParameter(s, ctx.COMPILE_STATUS)) { ctx.deleteShader(s); return null; }
        return s;
    }
    function link(ctx, fsSrc) {
        const vs = compile(ctx, ctx.VERTEX_SHADER, VS_SRC);
        const fs = compile(ctx, ctx.FRAGMENT_SHADER, fsSrc);
        if (!vs || !fs) {
            if (vs) ctx.deleteShader(vs);
            if (fs) ctx.deleteShader(fs);
            return null;
        }
        const p = ctx.createProgram();
        ctx.attachShader(p, vs);
        ctx.attachShader(p, fs);
        ctx.linkProgram(p);
        ctx.deleteShader(vs);
        ctx.deleteShader(fs);
        if (!ctx.getProgramParameter(p, ctx.LINK_STATUS)) { ctx.deleteProgram(p); return null; }
        return p;
    }
    function uniforms(ctx, p, extra) {
        const u = {
            uTex: ctx.getUniformLocation(p, 'uTex'),
            uSrcSize: ctx.getUniformLocation(p, 'uSrcSize'),
            uAnchor: ctx.getUniformLocation(p, 'uAnchor'),
            uFrac: ctx.getUniformLocation(p, 'uFrac'),
            uRatio: ctx.getUniformLocation(p, 'uRatio'),
            uOrigin: ctx.getUniformLocation(p, 'uOrigin'),
            uTileSize: ctx.getUniformLocation(p, 'uTileSize'),
            uFrameSize: ctx.getUniformLocation(p, 'uFrameSize'),
            uFlipY: ctx.getUniformLocation(p, 'uFlipY'),
            uHwDecode: ctx.getUniformLocation(p, 'uHwDecode'),
            uMitchell: ctx.getUniformLocation(p, 'uMitchell'),
            uDither: ctx.getUniformLocation(p, 'uDither')
        };
        u[extra] = ctx.getUniformLocation(p, extra);
        return u;
    }
    // One filter pass-set over an already-uploaded source texture.
    // Region model: the crop rect (cropX/cropY/cropW/cropH in image
    // coords) maps to dw x dh output; the texture holds image coords
    // starting at (texX, texY) with size texW x texH (full image, or
    // one horizontal band for >64 MP sources). H writes dw x midH
    // intermediate rows starting at image row midY; V writes output
    // rows [outY, outY+outH) of the dw x dh canvas (or the sharpen
    // texture when opts.sharpenTarget). Defaults = whole image.
    function runFilter(sw, sh, dw, dh, mitchell, opts) {
        const o = opts || {};
        const cropX = o.cropX || 0, cropY = o.cropY || 0;
        const cropW = o.cropW || sw, cropH = o.cropH || sh;
        const texX = o.texX || 0, texY = o.texY || 0;
        const texW = o.texW || sw, texH = o.texH || sh;
        const midH = o.midH || cropH;
        const midY = o.midY !== undefined ? o.midY : cropY;
        const outY = o.outY || 0, outH = o.outH || dh;
        const outX = o.outX || 0, outW = o.outW || dw;
        const ratioX = cropW / dw, ratioY = cropH / dh;
        // Small tiles keep centerRel <= ~64: at fp16 spacing there the
        // rounding error stays ~0.03px, well under probe tolerance.
        // Large tiles (probe-validated highp only) cap the kernel-center
        // extent at 2048 and the tile at 1024px, so vLocal and centerRel
        // stay exact in float32 and the probe's extent cases cover them.
        const tileWX = tileLarge
            ? Math.min(1024, Math.max(4, Math.floor(2048 / Math.max(1, ratioX))))
            : Math.min(128, Math.max(4, Math.floor(64 / Math.max(1, ratioX))));
        const tileHY = tileLarge
            ? Math.min(1024, Math.max(4, Math.floor(2048 / Math.max(1, ratioY))))
            : Math.min(128, Math.max(4, Math.floor(64 / Math.max(1, ratioY))));
        const step = tileLarge ? 1024 : 128;
        gl.disable(gl.BLEND);
        // Viewport does not clip in WebGL; without scissor each tile's 1px
        // mediump bleed quad overwrites the previous tile's edge.
        gl.enable(gl.SCISSOR_TEST);
        gl.colorMask(true, true, true, true);
        gl.bindVertexArray(vao);
        gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, fboTex, 0);
        gl.useProgram(progH);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, srcTex);
        gl.uniform1i(uH.uTex, 0);
        gl.uniform2i(uH.uSrcSize, texW, texH);
        gl.uniform1f(uH.uRatio, ratioX);
        gl.uniform2i(uH.uFrameSize, dw, midH);
        gl.uniform1f(uH.uFlipY, 0);
        gl.uniform1i(uH.uHwDecode, (srgbTex && !floatPipe) ? 1 : 0);
        gl.uniform1i(uH.uMitchell, mitchell ? 1 : 0);
        // Viewport must span the whole frame: the vertex shader already
        // emits frame-relative positions, so a per-tile viewport applied
        // the tile transform twice and compressed/shifted every tile
        // after the first (the probe then rejected the GPU path at any
        // multi-tile size). Scissor alone clips each tile.
        gl.viewport(0, 0, dw, midH);
        for (let gy = 0; gy < midH; gy += step) {
            const th = Math.min(step, midH - gy);
            for (let gx = outX; gx < outX + outW; gx += tileWX) {
                const tw = Math.min(tileWX, outX + outW - gx);
                const center0 = cropX - texX + (gx + 0.5) * ratioX - 0.5;
                const anchor = Math.floor(center0);
                gl.scissor(gx, gy, tw, th);
                gl.uniform2i(uH.uOrigin, gx, gy);
                gl.uniform2i(uH.uTileSize, tw, th);
                gl.uniform1i(uH.uAnchor, anchor);
                gl.uniform1f(uH.uFrac, center0 - anchor);
                gl.uniform1i(uH.uOriginY, midY - texY + gy);
                gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
            }
        }
        if (o.targetTex) {
            gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
            gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, o.targetTex, 0);
        } else {
            gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        }
        gl.useProgram(progV);
        gl.bindTexture(gl.TEXTURE_2D, fboTex);
        gl.uniform1i(uV.uTex, 0);
        gl.uniform2i(uV.uSrcSize, dw, midH);
        gl.uniform1f(uV.uRatio, ratioY);
        gl.uniform2i(uV.uFrameSize, dw, dh);
        gl.uniform1f(uV.uFlipY, 1);
        gl.uniform1i(uV.uMitchell, mitchell ? 1 : 0);
        // Dither only when this pass quantizes to the 8-bit buffer.
        if (uV.uDither) gl.uniform1i(uV.uDither, o.targetTex ? 0 : 1);
        gl.viewport(0, 0, dw, dh);
        for (let ry = outY; ry < outY + outH; ry += tileHY) {
            const th = Math.min(tileHY, outY + outH - ry);
            const center0 = cropY - midY + (ry + 0.5) * ratioY - 0.5;
            const anchor = Math.floor(center0);
            for (let gx = outX; gx < outX + outW; gx += step) {
                const tw = Math.min(step, outX + outW - gx);
                gl.scissor(gx, dh - (ry + th), tw, th);
                gl.uniform2i(uV.uOrigin, gx, dh - (ry + th));
                gl.uniform2i(uV.uTileSize, tw, th);
                gl.uniform1i(uV.uAnchor, anchor);
                gl.uniform1f(uV.uFrac, center0 - anchor);
                gl.uniform1i(uV.uOriginX, gx);
                gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
            }
        }
        gl.disable(gl.SCISSOR_TEST);
        gl.bindTexture(gl.TEXTURE_2D, null);
        gl.bindVertexArray(null);
    }
    // Sharpen pass: srcTexIn (V output, canvas layout) -> targetTex
    // (float mode) or the 8-bit canvas (dithered final encode).
    function runSharpen(dw, dh, srcTexIn, targetTex) {
        gl.disable(gl.BLEND);
        gl.colorMask(true, true, true, true);
        gl.bindVertexArray(vao);
        if (targetTex) {
            gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
            gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, targetTex, 0);
        } else {
            gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        }
        gl.useProgram(progS);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, srcTexIn || sharpTex);
        if (uS.uDither) gl.uniform1i(uS.uDither, targetTex ? 0 : 1);
        gl.uniform1i(uS.uTex, 0);
        gl.uniform2i(uS.uSrcSize, dw, dh);
        gl.uniform2i(uS.uOrigin, 0, 0);
        gl.uniform2i(uS.uTileSize, dw, dh);
        gl.uniform2i(uS.uFrameSize, dw, dh);
        gl.uniform1f(uS.uFlipY, 0);
        gl.viewport(0, 0, dw, dh);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
        gl.bindTexture(gl.TEXTURE_2D, null);
        gl.bindVertexArray(null);
    }
    function ensureSharp(dw, dh) {
        if (sharpTex && sharpW >= dw && sharpH >= dh) return true;
        let newW = Math.max(dw, sharpW), newH = Math.max(dh, sharpH);
        if (newW * newH > 2 * dw * dh) { newW = dw; newH = dh; }
        if (!sharpTex) sharpTex = gl.createTexture();
        gl.activeTexture(gl.TEXTURE0);
        bindParams(sharpTex);
        if (floatPipe) gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F, newW, newH, 0, gl.RGBA, gl.HALF_FLOAT, null);
        else gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, newW, newH, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
        gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, sharpTex, 0);
        if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
            sharpW = 0; sharpH = 0;
            return false;
        }
        sharpW = newW; sharpH = newH;
        return true;
    }
    function ensureOut(dw, dh) {
        // Float-mode V-pass target (RGBA16F, grow-only like ensureMid).
        if (outTex && outTexW >= dw && outTexH >= dh) return true;
        let newW = Math.max(dw, outTexW), newH = Math.max(dh, outTexH);
        if (newW * newH > 2 * dw * dh) { newW = dw; newH = dh; }
        if (!outTex) outTex = gl.createTexture();
        gl.activeTexture(gl.TEXTURE0);
        bindParams(outTex);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F, newW, newH, 0, gl.RGBA, gl.HALF_FLOAT, null);
        gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, outTex, 0);
        if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
            outTexW = 0; outTexH = 0;
            return false;
        }
        outTexW = newW; outTexH = newH;
        return true;
    }
    // Float bridge: RGBA16F target -> float16 Display-P3 canvas.
    // readPixels is bottom-up; ImageData is top-down, so flip rows.
    function readbackFloat(tex, dw, dh) {
        gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
        const raw = new Uint16Array(dw * dh * 4);
        gl.readPixels(0, 0, dw, dh, gl.RGBA, gl.HALF_FLOAT, raw);
        if (!rasterCanvas) rasterCanvas = document.createElement('canvas');
        if (rasterCanvas.width !== dw || rasterCanvas.height !== dh) {
            rasterCanvas.width = dw;
            rasterCanvas.height = dh;
        }
        const g = viewerCanvasContext(rasterCanvas);
        if (!g) return null;
        const data = new ImageData(dw, dh,
            { colorSpace: 'display-p3', pixelFormat: 'rgba-float16' });
        const flipped = new Float16Array(raw.buffer);
        const rowFloats = dw * 4;
        for (let y = 0; y < dh; y++) {
            data.data.set(
                flipped.subarray((dh - 1 - y) * rowFloats, (dh - y) * rowFloats),
                y * rowFloats);
        }
        g.putImageData(data, 0, 0);
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        return rasterCanvas;
    }
    function bindParams(tex) {
        gl.bindTexture(gl.TEXTURE_2D, tex);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    }
    function ensureMid(dw, sh) {
        // Grow-only: zoom resizes change dw/dh by a few px per settle, and
        // reallocating the RGBA16F intermediate each time churned GPU
        // memory. The H pass writes only the dw x sh region (scissor) and
        // the V pass fetches only inside it, so a larger allocation is
        // safe. Cap the retained area at 2x the need so a tall-then-wide
        // image pair cannot pin a huge square.
        if (fboTex && fboW >= dw && fboH >= sh) return true;
        let newW = Math.max(dw, fboW), newH = Math.max(sh, fboH);
        if (newW * newH > 2 * dw * sh) { newW = dw; newH = sh; }
        if (!fboTex) fboTex = gl.createTexture();
        gl.activeTexture(gl.TEXTURE0);
        bindParams(fboTex);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F, newW, newH, 0, gl.RGBA, gl.HALF_FLOAT, null);
        gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, fboTex, 0);
        // Only cache the size on success: caching first made a failed
        // (incomplete) FBO look valid on the next same-size render,
        // returning a blank canvas as if the filter had run.
        if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
            fboW = 0; fboH = 0;
            return false;
        }
        fboW = newW; fboH = newH;
        return true;
    }
    // Probe: synthetic pattern through the tiled passes vs CPU Lanczos.
    // The 1024px case is the realistic one — it is what exposes
    // precision-collapsing translators.
    function probeCase(sw, sh, dw, dh, alphaGradient) {
        const src = new Uint8ClampedArray(sw * sh * 4);
        for (let y = 0; y < sh; y++) for (let x = 0; x < sw; x++) {
            const i = (y * sw + x) * 4;
            src[i] = Math.round(x * 255 / (sw - 1));
            src[i + 1] = Math.round(y * 255 / (sh - 1));
            src[i + 2] = ((x + y) % 2) ? 255 : 0;
            // Alpha gradient exercises premultiply/unpremultiply, which the
            // opaque pattern never touched.
            src[i + 3] = alphaGradient ? Math.round(x * 255 / (sw - 1)) : 255;
        }
        const tex = gl.createTexture();
        const saved = { srcTex, srcImage, srcW, srcH, lastImage, lastDw, lastDh, lastKey };
        try {
            gl.activeTexture(gl.TEXTURE0);
            bindParams(tex);
            gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, 0);
            gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, 0);
            const pc = document.createElement('canvas');
            pc.width = sw; pc.height = sh;
            const pg = floatPipe ? viewerCanvasContext(pc)
                : pc.getContext('2d');
            if (!pg) return false;
            if (floatPipe) {
                const fsrc = new Float32Array(src.length);
                for (let i = 0; i < src.length; i++) fsrc[i] = src[i] / 255;
                pg.putImageData(viewerPixelsImageData(fsrc, sw, sh), 0, 0);
            } else {
                const pid = pg.createImageData(sw, sh);
                pid.data.set(src);
                pg.putImageData(pid, 0, 0);
            }
            // Expected from the canvas round-trip (premultiplied storage),
            // like both real paths: comparing against straight-alpha src
            // would fail low-alpha pixels on quantization alone.
            const roundTripped = floatPipe
                ? viewerExtractPixels(pg, sw, sh)
                : pg.getImageData(0, 0, sw, sh).data;
            // Expected is mode-independent; cache it across the mode
            // attempts in init so a failing mode costs only the GPU pass.
            const key = (floatPipe ? 'f' : '') + sw + 'x' + sh + '->' + dw + 'x' + dh + (alphaGradient ? 'a' : '');
            let expected = probeExpected.get(key);
            if (!expected) {
                expected = viewerLanczosResize(roundTripped, sw, sh, dw, dh);
                if (expected) probeExpected.set(key, expected);
            }
            if (!expected || expected.length !== dw * dh * 4) return false;
            if (floatPipe) {
                gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F,
                    sw, sh, 0, gl.RGBA, gl.HALF_FLOAT, pc);
            } else {
                gl.texImage2D(gl.TEXTURE_2D, 0, srgbTex ? gl.SRGB8_ALPHA8 : gl.RGBA8,
                    sw, sh, 0, gl.RGBA, gl.UNSIGNED_BYTE, pc);
            }
            pc.width = pc.height = 1;
            srcTex = tex; srcImage = null; srcW = sw; srcH = sh;
            if (!ensureMid(dw, sh)) return false;
            if (floatPipe) {
                if (!ensureOut(dw, dh)) return false;
                runFilter(sw, sh, dw, dh, false, { targetTex: outTex });
                gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
                gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0,
                    gl.TEXTURE_2D, outTex, 0);
                const raw = new Uint16Array(dw * dh * 4);
                gl.readPixels(0, 0, dw, dh, gl.RGBA, gl.HALF_FLOAT, raw);
                const gotF = new Float16Array(raw.buffer);
                for (let y = 0; y < dh; y++) for (let x = 0; x < dw; x++) {
                    const e = (y * dw + x) * 4, g = ((dh - 1 - y) * dw + x) * 4;
                    for (let c = 0; c < 4; c++) {
                        if (Math.abs(gotF[g + c] - expected[e + c]) > 16 / 255)
                            return false;
                    }
                }
                return true;
            }
            canvas.width = dw; canvas.height = dh;
            runFilter(sw, sh, dw, dh, false);
            const got = new Uint8Array(dw * dh * 4);
            gl.readPixels(0, 0, dw, dh, gl.RGBA, gl.UNSIGNED_BYTE, got);
            for (let y = 0; y < dh; y++) for (let x = 0; x < dw; x++) {
                const e = (y * dw + x) * 4, g = ((dh - 1 - y) * dw + x) * 4;
                for (let c = 0; c < 4; c++) {
                    // 16, not 8: mediump rounding on the checkerboard runs
                    // ~6 LSB in simulation; a broken kernel differs by ≫30.
                    if (Math.abs(got[g + c] - expected[e + c]) > 16) return false;
                }
            }
            return true;
        } finally {
            try { gl.deleteTexture(tex); } catch (e) {}
            srcTex = saved.srcTex; srcImage = saved.srcImage;
            srcW = saved.srcW; srcH = saved.srcH;
            lastImage = saved.lastImage; lastDw = saved.lastDw; lastDh = saved.lastDh;
            lastKey = saved.lastKey;
            if (canvas) canvas.width = canvas.height = 1;
        }
    }
    function probe() {
        // Extreme ratios (16:1 both axes) pin the tile floor: a 16px tile
        // at ratio 16 pushed centerRel to ~240, past mediump exactness.
        // The 2048-extent cases validate large tiles: centerRel reaches
        // ~2048 there, where mediump spacing is whole pixels.
        return probeCase(64, 48, 48, 36) && probeCase(1024, 768, 800, 600) &&
            probeCase(256, 192, 192, 144, true) &&
            probeCase(512, 64, 32, 4) && probeCase(64, 512, 4, 32) &&
            probeCase(2048, 256, 512, 64) && probeCase(256, 2048, 64, 512);
    }
    function init() {
        if (supported === false) return false;
        if (gl && !gl.isContextLost() && progH && progV && vao && fbo) return true;
        try {
            if (!canvas) {
                canvas = document.createElement('canvas');
                canvas.width = canvas.height = 1;
                canvas.addEventListener('webglcontextlost', e => {
                    e.preventDefault();
                    resetState();
                    gl = null;
                    supported = null;
                });
                canvas.addEventListener('webglcontextrestored', () => {
                    resetState();
                    gl = null;
                    supported = null;
                });
            }
            const ctx = canvas.getContext('webgl2', {
                alpha: true, antialias: false, depth: false, stencil: false,
                premultipliedAlpha: false, preserveDrawingBuffer: true
            });
            if (!ctx || ctx.isContextLost()) {
                if (!ctx) supported = false;
                return false;
            }
            if (!ctx.getExtension('EXT_color_buffer_float') && !ctx.getExtension('EXT_color_buffer_half_float')) {
                supported = false;
                return false;
            }
            const pH = link(ctx, FS_H_SRC);
            const pV = link(ctx, FS_V_SRC);
            if (!pH || !pV) {
                if (pH) ctx.deleteProgram(pH);
                if (pV) ctx.deleteProgram(pV);
                supported = false;
                return false;
            }
            const testFbo = ctx.createFramebuffer();
            const testTex = ctx.createTexture();
            ctx.bindTexture(ctx.TEXTURE_2D, testTex);
            ctx.texParameteri(ctx.TEXTURE_2D, ctx.TEXTURE_MIN_FILTER, ctx.NEAREST);
            ctx.texParameteri(ctx.TEXTURE_2D, ctx.TEXTURE_MAG_FILTER, ctx.NEAREST);
            ctx.texParameteri(ctx.TEXTURE_2D, ctx.TEXTURE_WRAP_S, ctx.CLAMP_TO_EDGE);
            ctx.texParameteri(ctx.TEXTURE_2D, ctx.TEXTURE_WRAP_T, ctx.CLAMP_TO_EDGE);
            ctx.texImage2D(ctx.TEXTURE_2D, 0, ctx.RGBA16F, 4, 4, 0, ctx.RGBA, ctx.HALF_FLOAT, null);
            ctx.bindFramebuffer(ctx.FRAMEBUFFER, testFbo);
            ctx.framebufferTexture2D(ctx.FRAMEBUFFER, ctx.COLOR_ATTACHMENT0, ctx.TEXTURE_2D, testTex, 0);
            const status = ctx.checkFramebufferStatus(ctx.FRAMEBUFFER);
            ctx.framebufferTexture2D(ctx.FRAMEBUFFER, ctx.COLOR_ATTACHMENT0, ctx.TEXTURE_2D, null, 0);
            ctx.bindFramebuffer(ctx.FRAMEBUFFER, null);
            ctx.bindTexture(ctx.TEXTURE_2D, null);
            ctx.deleteTexture(testTex);
            if (status !== ctx.FRAMEBUFFER_COMPLETE) {
                ctx.deleteFramebuffer(testFbo);
                ctx.deleteProgram(pH);
                ctx.deleteProgram(pV);
                supported = false;
                return false;
            }
            gl = ctx;
            progH = pH; progV = pV; fbo = testFbo;
            vao = ctx.createVertexArray();
            uH = uniforms(ctx, pH, 'uOriginY');
            uV = uniforms(ctx, pV, 'uOriginX');
            // Sharpen program is optional: a stack that rejects it
            // keeps the filter path, sharpening just stays unavailable.
            progS = link(ctx, FS_S_SRC);
            uS = progS ? uniforms(ctx, progS, 'uOriginX') : null;
            maxTex = ctx.getParameter(ctx.MAX_TEXTURE_SIZE) || 4096;
            // Color pipeline: tag the drawing buffer Display-P3 when
            // the viewer pipeline is P3 (verified by readback), and
            // try the float16 path first when it is genuinely there.
            const pipe = (typeof viewerColorPipeline === 'function')
                ? viewerColorPipeline() : { colorSpace: 'srgb', float16: false };
            if (pipe.colorSpace === 'display-p3') {
                try {
                    ctx.drawingBufferColorSpace = 'display-p3';
                    ctx.unpackColorSpace = 'display-p3';
                    glP3 = ctx.drawingBufferColorSpace === 'display-p3';
                } catch (e) { glP3 = false; }
            }
            // Best mode first; each failing mode falls back one notch
            // (float16 -> hardware decode -> shader pow, large tiles
            // -> small) and only a stack failing all loses the GPU.
            let probeOk = false;
            const attempts = [];
            if (pipe.float16 && glP3) attempts.push([true, false, true]);
            attempts.push([true, true, false], [true, false, false],
                [false, true, false], [false, false, false]);
            for (const [large, srgb, flt] of attempts) {
                tileLarge = large;
                srgbTex = srgb;
                floatPipe = flt;
                if (probe()) { probeOk = true; break; }
            }
            if (!probeOk) floatPipe = false;
            probeExpected.clear();
            if (!probeOk) {
                ctx.deleteProgram(pH);
                ctx.deleteProgram(pV);
                ctx.deleteFramebuffer(testFbo);
                if (vao) ctx.deleteVertexArray(vao);
                if (fboTex) ctx.deleteTexture(fboTex);
                if (progS) ctx.deleteProgram(progS);
                progH = progV = progS = vao = fbo = fboTex = uH = uV = uS = null;
                fboW = fboH = 0;
                gl = null;
                supported = false;
                return false;
            }
            supported = true;
            return true;
        } catch (e) {
            if (gl) {
                try {
                    if (progH) gl.deleteProgram(progH);
                    if (progV) gl.deleteProgram(progV);
                    if (progS) gl.deleteProgram(progS);
                    if (sharpTex) gl.deleteTexture(sharpTex);
                    if (vao) gl.deleteVertexArray(vao);
                    if (fbo) gl.deleteFramebuffer(fbo);
                    if (fboTex) gl.deleteTexture(fboTex);
                    if (srcTex) gl.deleteTexture(srcTex);
                } catch (_) {}
            }
            resetState();
            gl = null;
            supported = false;
            return false;
        }
    }
    function release() {
        lastImage = null;
        lastDw = lastDh = 0;
        lastKey = '';
        srcImage = null;
        srcW = srcH = fboW = fboH = sharpW = sharpH = outTexW = outTexH = 0;
        if (gl && !gl.isContextLost()) {
            try {
                if (fbo) {
                    gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
                    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, null, 0);
                    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
                }
                if (srcTex) gl.deleteTexture(srcTex);
                if (fboTex) gl.deleteTexture(fboTex);
                if (sharpTex) gl.deleteTexture(sharpTex);
                if (outTex) gl.deleteTexture(outTex);
            } catch (e) {}
        }
        srcTex = null;
        fboTex = null;
        sharpTex = null;
        outTex = null;
        if (rasterCanvas) { rasterCanvas.width = rasterCanvas.height = 1; rasterCanvas = null; }
        if (canvas) { canvas.width = canvas.height = 1; }
    }
    function uploadRegion(image, x, y, w, h) {
        // Upload via a 2D canvas crop (no getImageData copy): the
        // earlier aliasing was mediump precision, not upload — and
        // the probe uploads the same way. No gl.getError(): it forces
        // a GPU->CPU sync per upload; tainted uploads throw, sizes
        // are pre-guarded, context loss is checked by the caller.
        if (!srcTex) srcTex = gl.createTexture();
        gl.activeTexture(gl.TEXTURE0);
        bindParams(srcTex);
        gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, 0);
        gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, 0);
        const uc = document.createElement('canvas');
        uc.width = w; uc.height = h;
        // Float mode: crop canvas is Display-P3 float16, so the
        // browser color-manages the source (sRGB or wide ICC) into
        // P3 at full depth before the RGBA16F upload. 8-bit mode
        // keeps the plain canvas + hardware/shader sRGB decode; when
        // the buffer is P3-tagged the upload canvas is P3 too, so
        // values are P3-encoded either way (same transfer curve).
        const ug = (floatPipe || glP3) ? viewerCanvasContext(uc)
            : uc.getContext('2d');
        if (!ug) { uc.width = uc.height = 1; return false; }
        ug.drawImage(image, x, y, w, h, 0, 0, w, h);
        if (uc.width !== w || uc.height !== h) { uc.width = uc.height = 1; return false; }
        if (floatPipe) {
            gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F,
                w, h, 0, gl.RGBA, gl.HALF_FLOAT, uc);
        } else {
            gl.texImage2D(gl.TEXTURE_2D, 0, srgbTex ? gl.SRGB8_ALPHA8 : gl.RGBA8,
                w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, uc);
        }
        uc.width = uc.height = 1;
        return true;
    }
    function render(image, dw, dh, mitchell, opts) {
        if (!image || !Number.isInteger(dw) || !Number.isInteger(dh) || dw < 1 || dh < 1) return null;
        const sw = image.naturalWidth || image.width || 0;
        const sh = image.naturalHeight || image.height || 0;
        if (sw < 1 || sh < 1) return null;
        const o = opts || {};
        const crop = o.crop || null;
        const cropX = crop ? Math.max(0, Math.min(sw - 1, crop.x | 0)) : 0;
        const cropY = crop ? Math.max(0, Math.min(sh - 1, crop.y | 0)) : 0;
        const cropW = crop ? Math.max(1, Math.min(sw - cropX, crop.w | 0)) : sw;
        const cropH = crop ? Math.max(1, Math.min(sh - cropY, crop.h | 0)) : sh;
        // Sharpening is downscale-only: at upscale/1:1 it would halo
        // and distort pixels instead of restoring downscale detail.
        const sharpen = !!o.sharpen && !mitchell;
        if (!init()) return null;
        const texCap = Math.min(maxTex, 32767); // mediump int overflow past 32767
        if (dw > texCap || dh > texCap) return null;
        if (Math.ceil(6 * Math.max(1, cropW / dw)) + 2 > MAX_TAPS ||
            Math.ceil(6 * Math.max(1, cropH / dh)) + 2 > MAX_TAPS) return null;
        if (failedImages.has(image)) return null;
        const key = [mitchell ? 'm' : 'l', sharpen ? 's' : '-', floatPipe ? 'f' : '-',
            cropX, cropY, cropW, cropH].join(':');
        if (lastImage === image && lastDw === dw && lastDh === dh && lastKey === key &&
            gl && !gl.isContextLost()) {
            if (floatPipe && rasterCanvas &&
                rasterCanvas.width === dw && rasterCanvas.height === dh)
                return rasterCanvas;
            if (!floatPipe && canvas &&
                canvas.width === dw && canvas.height === dh)
                return canvas;
        }
        try {
            if (sharpen && (!progS || !ensureSharp(dw, dh))) return null;
            if (floatPipe && !ensureOut(dw, dh)) return null;
            // V-pass destination: float target (readback bridge),
            // sharpen texture (8-bit sharpen), or the canvas itself.
            const vTarget = floatPipe ? outTex : (sharpen ? sharpTex : null);
            if (canvas.width !== dw || canvas.height !== dh) {
                canvas.width = dw;
                canvas.height = dh;
            }
            if (canvas.width !== dw || canvas.height !== dh) { release(); return null; }
            const banded = sw * sh > 64 * 1024 * 1024 || cropW > texCap || cropH > texCap;
            if (!banded) {
                if (sh > texCap) return null;
                if (srcImage !== image || !srcTex || srcW !== sw || srcH !== sh) {
                    if (!uploadRegion(image, 0, 0, sw, sh)) return null;
                    if (gl.isContextLost()) { failedImages.add(image); release(); return null; }
                    srcImage = image;
                    srcW = sw;
                    srcH = sh;
                }
                if (!ensureMid(dw, cropH)) return null;
                runFilter(sw, sh, dw, dh, !!mitchell, {
                    cropX, cropY, cropW, cropH, targetTex: vTarget
                });
            } else {
                // >64 MP (or wider/taller than one texture): never
                // upload the whole source. Render output tiles, each
                // from a source tile with kernel halo overlap, so
                // texture/canvas memory stays bounded by the tile
                // cap instead of the image size.
                const ratioX = cropW / dw, ratioY = cropH / dh;
                const haloX = Math.ceil((mitchell ? 2 : 3) * Math.max(1, ratioX)) + 2;
                const haloY = Math.ceil((mitchell ? 2 : 3) * Math.max(1, ratioY)) + 2;
                let stripH = Math.min(dh, 512);
                while (stripH > 1 && stripH * ratioY + 2 * haloY > texCap)
                    stripH = Math.floor(stripH / 2);
                const bandHmax = Math.min(cropH, Math.ceil(stripH * ratioY) + 2 * haloY);
                const srcTileWcap = Math.min(texCap,
                    Math.floor(32 * 1024 * 1024 / Math.max(1, bandHmax)));
                if (srcTileWcap < 2 * haloX + Math.ceil(ratioX)) return null;
                const tileW = Math.max(1, Math.min(dw,
                    Math.floor((srcTileWcap - 2 * haloX) / Math.max(1, ratioX))));
                srcImage = null; // tile uploads overwrite the cached texture
                for (let outY = 0; outY < dh; outY += stripH) {
                    const outH = Math.min(stripH, dh - outY);
                    const bandY0 = Math.max(cropY, Math.floor(cropY + outY * ratioY) - haloY);
                    const bandY1 = Math.min(cropY + cropH,
                        Math.ceil(cropY + (outY + outH) * ratioY) + haloY);
                    const bandH = bandY1 - bandY0;
                    for (let outX = 0; outX < dw; outX += tileW) {
                        const outW = Math.min(tileW, dw - outX);
                        const srcX0 = Math.max(cropX, Math.floor(cropX + outX * ratioX) - haloX);
                        const srcX1 = Math.min(cropX + cropW,
                            Math.ceil(cropX + (outX + outW) * ratioX) + haloX);
                        if (!uploadRegion(image, srcX0, bandY0, srcX1 - srcX0, bandH)) return null;
                        if (gl.isContextLost()) { failedImages.add(image); release(); return null; }
                        if (!ensureMid(dw, bandH)) return null;
                        runFilter(sw, sh, dw, dh, !!mitchell, {
                            cropX, cropY, cropW, cropH,
                            texX: srcX0, texY: bandY0, texW: srcX1 - srcX0, texH: bandH,
                            midH: bandH, midY: bandY0, outX, outW, outY, outH,
                            targetTex: vTarget
                        });
                    }
                }
            }
            if (floatPipe) {
                let readTex = outTex;
                if (sharpen) {
                    runSharpen(dw, dh, outTex, sharpTex);
                    readTex = sharpTex;
                }
                if (gl.isContextLost()) { failedImages.add(image); release(); return null; }
                const raster = readbackFloat(readTex, dw, dh);
                if (!raster) return null;
                lastImage = image;
                lastDw = dw;
                lastDh = dh;
                lastKey = key;
                return raster;
            }
            if (sharpen) runSharpen(dw, dh, sharpTex, null);
            if (gl.isContextLost()) { failedImages.add(image); release(); return null; }
            lastImage = image;
            lastDw = dw;
            lastDh = dh;
            lastKey = key;
            return canvas;
        } catch (e) {
            // Tainted/failed uploads must not retry at full size every paint.
            failedImages.add(image);
            release();
            return null;
        }
    }
    return { render, release,
        pipeline: () => ({ float16: floatPipe, p3: glP3 }) };
})();
