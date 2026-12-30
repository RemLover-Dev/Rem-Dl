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
 * { render(image, dw, dh[, mitchell]), release() }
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
    vec3 lo = c / 12.92;
    vec3 hi = pow(max((c + 0.055) / 1.055, vec3(1e-7)), vec3(2.4));
    return mix(lo, hi, step(vec3(0.04045), c));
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
out vec4 fragColor;
vec3 linearToSrgb(vec3 c) {
    c = clamp(c, 0.0, 1.0);
    vec3 lo = 12.92 * c;
    vec3 hi = 1.055 * pow(max(c, vec3(1e-7)), vec3(1.0 / 2.4)) - 0.055;
    return mix(lo, hi, step(vec3(0.0031308), c));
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
    vec3 lin = (a > 1e-5) ? clamp(norm.rgb / a, 0.0, 1.0) : vec3(0.0);
    fragColor = vec4(linearToSrgb(lin), a);
}`;

    let supported = null;
    let canvas = null, gl = null, maxTex = 0;
    let progH = null, progV = null, vao = null, fbo = null;
    let uH = null, uV = null;
    let srcTex = null, srcImage = null, srcW = 0, srcH = 0;
    let fboTex = null, fboW = 0, fboH = 0;
    let lastImage = null, lastDw = 0, lastDh = 0, lastMitchell = false;
    // Probe-validated mode: large tiles + hardware sRGB decode first,
    // small tiles / shader decode as the mediump-safe fallback.
    let tileLarge = true, srgbTex = true;
    const probeExpected = new Map();
    const failedImages = new WeakSet();

    function resetState() {
        progH = progV = vao = fbo = fboTex = srcTex = uH = uV = null;
        srcImage = lastImage = null;
        srcW = srcH = fboW = fboH = lastDw = lastDh = 0;
        lastMitchell = false;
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
            uMitchell: ctx.getUniformLocation(p, 'uMitchell')
        };
        u[extra] = ctx.getUniformLocation(p, extra);
        return u;
    }
    // One filter pass-set over an already-uploaded source texture.
    // H: srcTex (sw x sh) -> fboTex (dw x sh). V: fboTex -> canvas (dw x dh).
    function runFilter(sw, sh, dw, dh, mitchell) {
        const ratioX = sw / dw, ratioY = sh / dh;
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
        gl.useProgram(progH);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, srcTex);
        gl.uniform1i(uH.uTex, 0);
        gl.uniform2i(uH.uSrcSize, sw, sh);
        gl.uniform1f(uH.uRatio, ratioX);
        gl.uniform2i(uH.uFrameSize, dw, sh);
        gl.uniform1f(uH.uFlipY, 0);
        gl.uniform1i(uH.uHwDecode, srgbTex ? 1 : 0);
        gl.uniform1i(uH.uMitchell, mitchell ? 1 : 0);
        // Viewport must span the whole frame: the vertex shader already
        // emits frame-relative positions, so a per-tile viewport applied
        // the tile transform twice and compressed/shifted every tile
        // after the first (the probe then rejected the GPU path at any
        // multi-tile size). Scissor alone clips each tile.
        gl.viewport(0, 0, dw, sh);
        for (let gy = 0; gy < sh; gy += step) {
            const th = Math.min(step, sh - gy);
            for (let gx = 0; gx < dw; gx += tileWX) {
                const tw = Math.min(tileWX, dw - gx);
                const center0 = (gx + 0.5) * ratioX - 0.5;
                const anchor = Math.floor(center0);
                gl.scissor(gx, gy, tw, th);
                gl.uniform2i(uH.uOrigin, gx, gy);
                gl.uniform2i(uH.uTileSize, tw, th);
                gl.uniform1i(uH.uAnchor, anchor);
                gl.uniform1f(uH.uFrac, center0 - anchor);
                gl.uniform1i(uH.uOriginY, gy);
                gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
            }
        }
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        gl.useProgram(progV);
        gl.bindTexture(gl.TEXTURE_2D, fboTex);
        gl.uniform1i(uV.uTex, 0);
        gl.uniform2i(uV.uSrcSize, dw, sh);
        gl.uniform1f(uV.uRatio, ratioY);
        gl.uniform2i(uV.uFrameSize, dw, dh);
        gl.uniform1f(uV.uFlipY, 1);
        gl.uniform1i(uV.uMitchell, mitchell ? 1 : 0);
        gl.viewport(0, 0, dw, dh);
        for (let ry = 0; ry < dh; ry += tileHY) {
            const th = Math.min(tileHY, dh - ry);
            const center0 = (ry + 0.5) * ratioY - 0.5;
            const anchor = Math.floor(center0);
            for (let gx = 0; gx < dw; gx += step) {
                const tw = Math.min(step, dw - gx);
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
        const saved = { srcTex, srcImage, srcW, srcH, lastImage, lastDw, lastDh, lastMitchell };
        try {
            gl.activeTexture(gl.TEXTURE0);
            bindParams(tex);
            gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, 0);
            gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, 0);
            const pc = document.createElement('canvas');
            pc.width = sw; pc.height = sh;
            const pg = pc.getContext('2d');
            if (!pg) return false;
            const pid = pg.createImageData(sw, sh);
            pid.data.set(src);
            pg.putImageData(pid, 0, 0);
            // Expected from the canvas round-trip (premultiplied storage),
            // like both real paths: comparing against straight-alpha src
            // would fail low-alpha pixels on quantization alone.
            const roundTripped = pg.getImageData(0, 0, sw, sh).data;
            // Expected is mode-independent; cache it across the mode
            // attempts in init so a failing mode costs only the GPU pass.
            const key = sw + 'x' + sh + '->' + dw + 'x' + dh + (alphaGradient ? 'a' : '');
            let expected = probeExpected.get(key);
            if (!expected) {
                expected = viewerLanczosResize(roundTripped, sw, sh, dw, dh);
                if (expected) probeExpected.set(key, expected);
            }
            if (!expected || expected.length !== dw * dh * 4) return false;
            gl.texImage2D(gl.TEXTURE_2D, 0, srgbTex ? gl.SRGB8_ALPHA8 : gl.RGBA8,
                sw, sh, 0, gl.RGBA, gl.UNSIGNED_BYTE, pc);
            pc.width = pc.height = 1;
            srcTex = tex; srcImage = null; srcW = sw; srcH = sh;
            if (!ensureMid(dw, sh)) return false;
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
            lastMitchell = saved.lastMitchell;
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
            maxTex = ctx.getParameter(ctx.MAX_TEXTURE_SIZE) || 4096;
            // Fastest mode first; each failing mode falls back one notch
            // (large tiles -> small, hardware decode -> shader pow) and
            // only a stack failing all four loses the GPU path.
            let probeOk = false;
            for (const [large, srgb] of [[true, true], [true, false], [false, true], [false, false]]) {
                tileLarge = large;
                srgbTex = srgb;
                if (probe()) { probeOk = true; break; }
            }
            probeExpected.clear();
            if (!probeOk) {
                ctx.deleteProgram(pH);
                ctx.deleteProgram(pV);
                ctx.deleteFramebuffer(testFbo);
                if (vao) ctx.deleteVertexArray(vao);
                if (fboTex) ctx.deleteTexture(fboTex);
                progH = progV = vao = fbo = fboTex = uH = uV = null;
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
        lastMitchell = false;
        srcImage = null;
        srcW = srcH = fboW = fboH = 0;
        if (gl && !gl.isContextLost()) {
            try {
                if (fbo) {
                    gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
                    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, null, 0);
                    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
                }
                if (srcTex) gl.deleteTexture(srcTex);
                if (fboTex) gl.deleteTexture(fboTex);
            } catch (e) {}
        }
        srcTex = null;
        fboTex = null;
        if (canvas) { canvas.width = canvas.height = 1; }
    }
    function render(image, dw, dh, mitchell) {
        if (!image || !Number.isInteger(dw) || !Number.isInteger(dh) || dw < 1 || dh < 1) return null;
        const sw = image.naturalWidth || image.width || 0;
        const sh = image.naturalHeight || image.height || 0;
        if (sw < 1 || sh < 1) return null;
        if (!init()) return null;
        if (sw > Math.min(maxTex, 32767) || sh > Math.min(maxTex, 32767) || dw > Math.min(maxTex, 32767) || dh > Math.min(maxTex, 32767)) return null; // mediump int overflow past 32767
        if (sw * sh > 64 * 1024 * 1024) return null; // pixel budget: CPU fallback beats tab OOM
        if (Math.ceil(6 * Math.max(1, sw / dw)) + 2 > MAX_TAPS ||
            Math.ceil(6 * Math.max(1, sh / dh)) + 2 > MAX_TAPS) return null;
        if (failedImages.has(image)) return null;
        if (lastImage === image && lastDw === dw && lastDh === dh &&
            lastMitchell === !!mitchell &&
            gl && !gl.isContextLost() &&
            srcTex && canvas && canvas.width === dw && canvas.height === dh) {
            return canvas;
        }
        try {
            if (srcImage !== image || !srcTex || srcW !== sw || srcH !== sh) {
                if (!srcTex) srcTex = gl.createTexture();
                gl.activeTexture(gl.TEXTURE0);
                bindParams(srcTex);
                gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, 0);
                gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, 0);
                // Upload the 2D canvas element directly (no getImageData
                // copy): the earlier aliasing was mediump precision, not
                // upload — and the probe below uploads the same way.
                const uc = document.createElement('canvas');
                uc.width = sw; uc.height = sh;
                const ug = uc.getContext('2d');
                if (!ug) { uc.width = uc.height = 1; return null; }
                ug.drawImage(image, 0, 0);
                if (uc.width !== sw || uc.height !== sh) { uc.width = uc.height = 1; return null; }
                gl.texImage2D(gl.TEXTURE_2D, 0, srgbTex ? gl.SRGB8_ALPHA8 : gl.RGBA8,
                    sw, sh, 0, gl.RGBA, gl.UNSIGNED_BYTE, uc);
                uc.width = uc.height = 1;
                // No gl.getError() here: it forces a GPU->CPU sync per new
                // image. Tainted uploads throw synchronously (caught
                // below), sizes are pre-guarded, and context loss is the
                // remaining failure mode worth checking.
                if (gl.isContextLost()) { failedImages.add(image); release(); return null; }
                srcImage = image;
                srcW = sw;
                srcH = sh;
            }
            if (!ensureMid(dw, sh)) return null;
            if (canvas.width !== dw || canvas.height !== dh) {
                canvas.width = dw;
                canvas.height = dh;
            }
            if (canvas.width !== dw || canvas.height !== dh) { release(); return null; }
            runFilter(sw, sh, dw, dh, !!mitchell);
            if (gl.isContextLost()) { failedImages.add(image); release(); return null; }
            lastImage = image;
            lastDw = dw;
            lastDh = dh;
            lastMitchell = !!mitchell;
            return canvas;
        } catch (e) {
            // Tainted/failed uploads must not retry at full size every paint.
            failedImages.add(image);
            release();
            return null;
        }
    }
    return { render, release };
})();
