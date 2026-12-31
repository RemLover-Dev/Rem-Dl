// Appearance: theme mode + surface style (frost/glass/solid).
// Loaded before script.js; uiConfig/currentActiveTheme are globals it
// declares, only touched at call time (after both files have run).

// Wallpaper debanding, mpv-style (Hanekawa 2026-12-31: the per-pixel
// grain overlay from be471e7 was visible grain, remove it; mpv and the
// mpv anime builds deband perfectly, match those).
//
// Algorithm ported from mpv's deband shader (haasn; LGPL-2.1-or-later,
// compatible with this GPL-3.0 tree — see NOTICE.md), parameters from
// the mpv-for-anime preset: iterations=4, threshold=35, range=16,
// grain=4 (mpv defaults are 1/48/16/32; anime configs drop grain to 4
// because grain shows on flat colours). Per iteration the pixel is
// compared against the average of 4 samples at quarter-turn offsets
// at a random distance/direction within i*range; if every channel is
// within threshold/(i*16384) the average replaces the pixel, else the
// pixel is kept (edges/detail survive). Grain is added last at mpv
// amplitude: (grain/8192)*(noise-0.5) = +/-0.062 LSB at grain=4 — the
// removed overlay ran ~2.5 LSB stdev, ~40x that, hence visible grain.
//
// The shader runs on the wallpaper itself (WebGL2, float), replacing
// the CSS background + filter blur for the wallpaper layer: blur is a
// real separable Gaussian (sigma = the CSS blur radius, frost 18px,
// glass 4px brightness(.85)
// saturate(1.15), solid brightness(.55)), cover-crop matches
// background-size:cover. (A mip-LOD sample was tried first: a mip
// level is a box downscale whose std-dev is width/sqrt(12), ~3.5x
// weaker than a Gaussian of the same nominal radius, so the
// wallpaper rendered sharp behind the panels — Hanekawa 2026-12-31.
// The Gaussian runs at reduced resolution with sigma ~3 FBO px,
// float where renderable.) Debanding after the blur, in float, is what
// mpv does to a decoded frame; an overlay on already-quantized pixels
// can only mask bands with grain. Final 8-bit quantization uses a
// 64x64 void-and-cluster blue-noise threshold (libplacebo's default
// dither is blue noise) at +/-0.5 LSB, so the local average is the
// true float value and no contour survives. Static seed: this is a
// still UI, temporal grain would shimmer.
// Fallback: no WebGL2 / reduced-transparency / forced-colors / any
// failure -> plain CSS wallpaper exactly as before, no grain overlay.
const _WP_DEBAND = { iterations: 4, threshold: 35, range: 16, grain: 4 };
// 64x64 void-and-cluster blue-noise ranks (Ulichney), generated
// offline; low-frequency energy 0.07% vs 3.5% for white noise.
const _BLUE_NOISE_B64 = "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";
let _wpGl = null;          // {canvas, gl, prog, uni, bnTex}
let _wpGlFailed = false;
let _wpCurrent = null;     // {layer, url}
const _wpTexCache = new Map(); // url -> {tex, w, h}, LRU cap 4

function _wpDebandAllowed() {
    if (_wpGlFailed) return false;
    try {
        if (window.matchMedia("(prefers-reduced-transparency: reduce)").matches) return false;
        if (window.matchMedia("(forced-colors: active)").matches) return false;
    } catch (e) { /* matchMedia always exists in practice */ }
    return true;
}

function _wpGlInit() {
    if (_wpGl) return _wpGl;
    const canvas = document.createElement("canvas");
    canvas.className = "wp-deband";
    canvas.setAttribute("aria-hidden", "true");
    const gl = canvas.getContext("webgl2", { alpha: false, antialias: false, depth: false, stencil: false });
    if (!gl) { _wpGlFailed = true; return null; }
    const vs = `#version 300 es
        layout(location=0) in vec2 p; out vec2 vUv;
        void main(){ vUv = p*0.5+0.5; gl_Position = vec4(p,0.,1.); }`;
    const fs = `#version 300 es
        precision highp float;
        in vec2 vUv;
        uniform sampler2D uTex; uniform sampler2D uBlue;
        uniform vec2 uRes;        // canvas px
        uniform float uBright; uniform float uSat;
        // Baked compositing stack (Hanekawa 2026-12-31: panel banding):
        // .wp-bg opacity + .glass-panel-content tint used to composite
        // over the debanded canvas in 8-bit, scaling its +/-0.5 LSB
        // blue-noise dither to ~+/-0.2 LSB at the display, so final
        // quantization contours came back on panels. Baking the stack
        // into this pass (CSS opacity/tint switched off while the
        // canvas owns the layer) keeps the dither at final amplitude.
        uniform vec3 uBg; uniform vec3 uPanel;
        uniform float uOpacity;
        uniform vec2 uPanelKeep;  // panel keep at top, bottom
        out vec4 o;
        // haasn's PRNG from mpv's deband shader
        float mod289(float x){ return x - floor(x/289.0)*289.0; }
        float permute(float x){ return mod289((34.0*x+1.0)*x); }
        float rand(float x){ return fract(x*0.024390243); }
        vec3 grade(vec3 c){
            float l = dot(c, vec3(0.2126,0.7152,0.0722));
            return mix(vec3(l), c, uSat) * uBright;
        }
        vec3 sampleWp(vec2 uv){ return grade(texture(uTex, uv).rgb); }
        vec3 average(vec2 uv, float range, inout float h){
            float dist = rand(h)*range; h = permute(h);
            float dir = rand(h)*6.2831853; h = permute(h);
            vec2 off = vec2(cos(dir), sin(dir)) * dist / uRes;
            vec3 ref0 = sampleWp(uv + vec2( off.x,  off.y));
            vec3 ref1 = sampleWp(uv + vec2(-off.y,  off.x));
            vec3 ref2 = sampleWp(uv + vec2(-off.x, -off.y));
            vec3 ref3 = sampleWp(uv + vec2( off.y, -off.x));
            return (ref0+ref1+ref2+ref3)*0.25;
        }
        void main(){
            vec2 uv = vUv; // blur pass already cover-cropped
            vec3 col = sampleWp(uv);
            vec3 m = vec3(gl_FragCoord.xy, 22.759) + 1.0;
            float h = permute(permute(permute(m.x)+m.y)+m.z);
            for (int i=1; i<=${_WP_DEBAND.iterations}; i++){
                vec3 avg = average(uv, float(i)*${_WP_DEBAND.range}.0, h);
                vec3 diff = abs(col-avg);
                float thres = ${_WP_DEBAND.threshold}.0/(float(i)*16384.0);
                col = mix(avg, col, step(thres, diff));
            }
            vec3 noise = vec3(rand(h), rand(permute(h)), rand(permute(permute(h))));
            col += (${_WP_DEBAND.grain}.0/8192.0)*(noise-0.5);
            // panel tint (gradient) + layer opacity, baked (above)
            float keep = mix(uPanelKeep.y, uPanelKeep.x, vUv.y);
            col = mix(uPanel, col, keep);
            col = mix(uBg, col, uOpacity);
            // Blue-noise final dither, amplified x2.4: translucent
            // panel tints (frost .48) still composite over this in
            // 8-bit and scale it by ~0.52. At x1.6 that landed at
            // ~+/-0.42 LSB on panels -- below the +/-0.5 LSB a
            // threshold dither needs to break every plateau, and
            // Hanekawa still saw banding in the real app
            // (2026-12-31, reproduced in-app: sidebar long-plateau
            // fraction 0.219). x2.4 lands ~+/-0.62 LSB on frost
            // panels, +/-1.2 LSB bare (blue noise, high-frequency,
            // no visible grain like the removed overlay), and the
            // .final-dither overlay below adds the last +/-0.5 LSB
            // after every tint.
            float bn = texelFetch(uBlue, ivec2(mod(gl_FragCoord.xy,64.0)), 0).r;
            col += (bn-0.5)*2.4/255.0;
            o = vec4(col, 1.0);
        }`;
    function shader(type, src) {
        const s = gl.createShader(type);
        gl.shaderSource(s, src); gl.compileShader(s);
        if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
        return s;
    }
    try {
        const prog = gl.createProgram();
        gl.attachShader(prog, shader(gl.VERTEX_SHADER, vs));
        gl.attachShader(prog, shader(gl.FRAGMENT_SHADER, fs));
        gl.linkProgram(prog);
        if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
        const buf = gl.createBuffer();
        gl.bindBuffer(gl.ARRAY_BUFFER, buf);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1,-1, 3,-1, -1,3]), gl.STATIC_DRAW);
        gl.enableVertexAttribArray(0);
        gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
        // Separable Gaussian blur pass (sigma in FBO px, 13 taps at
        // sigma/3 spacing, weights renormalized in-shader). First
        // pass also cover-crops via uCover; second pass uCover=1.
        const blurFs = `#version 300 es
        precision highp float;
        in vec2 vUv;
        uniform sampler2D uTex;
        uniform vec2 uDir;   // tap step in uv (sigma/3 along one axis)
        uniform vec2 uCover;
        out vec4 o;
        void main(){
            vec2 base = (vUv-0.5)*uCover + 0.5;
            vec3 sum = vec3(0.0); float wsum = 0.0;
            for (int i=-6; i<=6; i++){
                float w = exp(-0.5*pow(float(i)/3.0, 2.0));
                sum += texture(uTex, base + uDir*float(i)).rgb * w;
                wsum += w;
            }
            o = vec4(sum/wsum, 1.0);
        }`;
        const blurProg = gl.createProgram();
        gl.attachShader(blurProg, shader(gl.VERTEX_SHADER, vs));
        gl.attachShader(blurProg, shader(gl.FRAGMENT_SHADER, blurFs));
        gl.linkProgram(blurProg);
        if (!gl.getProgramParameter(blurProg, gl.LINK_STATUS))
            throw new Error(gl.getProgramInfoLog(blurProg));
        const blurUni = {};
        for (const n of ["uTex","uDir","uCover"])
            blurUni[n] = gl.getUniformLocation(blurProg, n);
        const bnTex = gl.createTexture();
        gl.bindTexture(gl.TEXTURE_2D, bnTex);
        const raw = atob(_BLUE_NOISE_B64);
        const bytes = new Uint8Array(raw.length);
        for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8, 64, 64, 0, gl.RED, gl.UNSIGNED_BYTE, bytes);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
        const uni = {};
        for (const n of ["uTex","uBlue","uRes","uBright","uSat","uBg","uPanel","uOpacity","uPanelKeep"])
            uni[n] = gl.getUniformLocation(prog, n);
        // float FBOs keep the blur/deband chain off 8-bit steps
        const floatOk = !!gl.getExtension("EXT_color_buffer_float")
            || !!gl.getExtension("EXT_color_buffer_half_float");
        _wpGl = { canvas, gl, prog, uni, bnTex, blurProg, blurUni,
                  floatOk, fbos: [null, null] };
        canvas.addEventListener("webglcontextlost", e => {
            e.preventDefault();
            _wpGl = null; _wpTexCache.clear();
            if (_wpCurrent) _wpCurrent.layer.classList.remove("wp-deband-on");
            delete document.documentElement.dataset.wpDeband;
        });
        canvas.addEventListener("webglcontextrestored", () => {
            _wpGlFailed = false; _wpDebandRefresh();
        });
    } catch (e) { _wpGlFailed = true; window._wpGlError = String(e && e.message || e); return null; }
    return _wpGl;
}

function _wpTexture(url) {
    const hit = _wpTexCache.get(url);
    if (hit) { _wpTexCache.delete(url); _wpTexCache.set(url, hit); return Promise.resolve(hit); }
    return new Promise(resolve => {
        const img = new Image();
        img.onload = () => {
            const g = _wpGlInit();
            if (!g) return resolve(null);
            const gl = g.gl;
            const tex = gl.createTexture();
            gl.bindTexture(gl.TEXTURE_2D, tex);
            gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
            gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE, img);
            gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
            gl.generateMipmap(gl.TEXTURE_2D);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
            const entry = { tex, w: img.naturalWidth, h: img.naturalHeight };
            _wpTexCache.set(url, entry);
            while (_wpTexCache.size > 4) {
                const oldest = _wpTexCache.keys().next().value;
                gl.deleteTexture(_wpTexCache.get(oldest).tex);
                _wpTexCache.delete(oldest);
            }
            resolve(entry);
        };
        img.onerror = () => resolve(null);
        img.src = url;
    });
}

// Surface recipes mirror shell.css .wp-bg rules (blur/brightness/
// saturate); opacity stays CSS on the layer so theme/effects opacity
// rules keep working untouched.
function _wpRecipe() {
    const surface = document.documentElement.dataset.surface || "frost";
    if (surface === "glass") return { blur: 4, bright: 0.85, sat: 1.15 };
    if (surface === "solid") return { blur: 0, bright: 0.55, sat: 1 };
    return { blur: 18, bright: 1, sat: 1 }; // frost
}

// Compositing stack mirrored from shell.css (.wp-bg opacity +
// .glass-panel-content tint/gradient), baked into the deband pass
// so panel banding cannot re-quantize over it. While the canvas
// owns the layer, CSS switches both off (data-wp-deband="on").
function _wpCssColor(name, fallback) {
    try {
        const v = getComputedStyle(document.documentElement)
            .getPropertyValue(name).trim();
        const m = /^#([0-9a-f]{6})$/i.exec(v);
        if (m) return [0, 2, 4].map(i => parseInt(m[1].substr(i, 2), 16) / 255);
        const r = /^rgba?\((\d+)[, ]+(\d+)[, ]+(\d+)/.exec(v);
        if (r) return [r[1] / 255, r[2] / 255, r[3] / 255];
    } catch (e) { /* fallback below */ }
    return fallback;
}
function _wpStack() {
    const root = document.documentElement;
    const surface = root.dataset.surface || "frost";
    const light = root.dataset.theme === "light";
    const lite = root.dataset.effects && root.dataset.effects !== "full";
    const bg = _wpCssColor("--bg", light ? [0.933, 0.941, 0.957] : [0.043, 0.055, 0.078]);
    if (surface === "solid")
        return { bg, panel: bg, opacity: 0.3, keep: [1, 1] };
    if (surface === "glass") {
        if (lite) return { bg, panel: bg, opacity: 0.78, keep: [0.28, 0.16] };
        return { bg, panel: bg, opacity: 0.92, keep: [0.78, 0.62] };
    }
    // frost (default): flat panel tint, no gradient; the cycle40
    // tranche pins .wp-bg opacity to 1 !important for frost
    if (light) return { bg, panel: bg, opacity: 1, keep: [0.78, 0.78] };
    return { bg, panel: [5 / 255, 8 / 255, 14 / 255], opacity: 1, keep: [0.86, 0.86] };
}

function _wpFbo(g, idx, w, h) {
    const gl = g.gl;
    let f = g.fbos[idx];
    if (f && f.w === w && f.h === h) return f;
    if (f) { gl.deleteTexture(f.tex); gl.deleteFramebuffer(f.fbo); }
    const tex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    if (g.floatOk)
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F, w, h, 0, gl.RGBA, gl.HALF_FLOAT, null);
    else
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    const fbo = gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    f = { tex, fbo, w, h };
    g.fbos[idx] = f;
    return f;
}

function _wpDraw() {
    if (!_wpCurrent || !_wpDebandAllowed()) return false;
    const g = _wpGlInit();
    if (!g) return false;
    const { layer, url } = _wpCurrent;
    const entry = _wpTexCache.get(url);
    if (!entry) return false;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    // Size from the layer box, not the window: innerWidth/Height can
    // disagree with the fixed layer (scrollbars, webview chrome,
    // maximize races) and a stale/stretched canvas left a sharp
    // seam strip (Hanekawa 2026-12-31).
    const rect = layer.getBoundingClientRect();
    const cssW = rect.width > 0 ? rect.width : window.innerWidth;
    const cssH = rect.height > 0 ? rect.height : window.innerHeight;
    const w = Math.max(1, Math.round(cssW * dpr));
    const h = Math.max(1, Math.round(cssH * dpr));
    if (g.canvas.width !== w || g.canvas.height !== h) {
        g.canvas.width = w; g.canvas.height = h;
    }
    if (g.canvas.parentElement !== layer) layer.appendChild(g.canvas);
    const gl = g.gl;
    const recipe = _wpRecipe();
    // cover: scale uv so the image fills, cropping the long axis
    const imgAspect = entry.w / entry.h, viewAspect = w / h;
    const cover = imgAspect > viewAspect
        ? [viewAspect / imgAspect, 1] : [1, imgAspect / viewAspect];
    // Gaussian blur at reduced resolution: sigma ~3 FBO px whatever
    // the surface radius (frost 18 / glass 4 CSS px). Solid: sigma 0,
    // still cover-cropped through the same pass.
    const sigmaPx = recipe.blur * dpr;
    const scale = sigmaPx > 0 ? Math.min(1, 3 / sigmaPx) : 1;
    const bw = Math.max(2, Math.round(w * scale));
    const bh = Math.max(2, Math.round(h * scale));
    const sigmaFbo = sigmaPx * scale;
    const tmp = _wpFbo(g, 0, bw, bh);
    const blurred = _wpFbo(g, 1, bw, bh);
    gl.useProgram(g.blurProg);
    gl.activeTexture(gl.TEXTURE0);
    gl.uniform1i(g.blurUni.uTex, 0);
    // horizontal: source -> tmp (cover-crop here)
    gl.bindFramebuffer(gl.FRAMEBUFFER, tmp.fbo);
    gl.viewport(0, 0, bw, bh);
    gl.bindTexture(gl.TEXTURE_2D, entry.tex);
    gl.uniform2f(g.blurUni.uCover, cover[0], cover[1]);
    gl.uniform2f(g.blurUni.uDir, sigmaFbo / 3 / bw, 0);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    // vertical: tmp -> blurred
    gl.bindFramebuffer(gl.FRAMEBUFFER, blurred.fbo);
    gl.bindTexture(gl.TEXTURE_2D, tmp.tex);
    gl.uniform2f(g.blurUni.uCover, 1, 1);
    gl.uniform2f(g.blurUni.uDir, 0, sigmaFbo / 3 / bh);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    // deband pass to screen, sampling the blurred wallpaper
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.viewport(0, 0, w, h);
    gl.useProgram(g.prog);
    gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, blurred.tex);
    gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, g.bnTex);
    gl.uniform1i(g.uni.uTex, 0); gl.uniform1i(g.uni.uBlue, 1);
    gl.uniform2f(g.uni.uRes, w, h);
    gl.uniform1f(g.uni.uBright, recipe.bright);
    gl.uniform1f(g.uni.uSat, recipe.sat);
    const stack = _wpStack();
    gl.uniform3fv(g.uni.uBg, stack.bg);
    gl.uniform3fv(g.uni.uPanel, stack.panel);
    gl.uniform1f(g.uni.uOpacity, stack.opacity);
    gl.uniform2fv(g.uni.uPanelKeep, stack.keep);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    layer.classList.add("wp-deband-on");
    document.documentElement.dataset.wpDeband = "on";
    layer.style.backgroundImage = "";
    return true;
}

// Called by updateBackground (script.js) instead of setting the CSS
// background. Returns true when the deband canvas owns the layer
// (drawn now, or CSS bg kept underneath until the texture lands);
// false -> caller sets the CSS background as before.
function renderWallpaperDeband(layer, url) {
    if (!_wpDebandAllowed() || !_wpGlInit()) return false;
    _wpCurrent = { layer, url };
    if (_wpRo) _wpRo.observe(layer);
    if (_wpTexCache.has(url)) return _wpDraw();
    _wpTexture(url).then(entry => {
        if (!entry || !_wpCurrent || _wpCurrent.url !== url) return;
        if (!_wpDraw()) layer.style.backgroundImage = `url('${url}')`;
    });
    return true; // previous wallpaper/CSS bg stays until first draw
}

function _wpDebandRefresh() {
    if (!_wpCurrent) return;
    if (!_wpDebandAllowed()) {
        const { layer, url } = _wpCurrent;
        layer.classList.remove("wp-deband-on");
        delete document.documentElement.dataset.wpDeband;
        layer.style.backgroundImage = `url('${url}')`;
        return;
    }
    if (_wpTexCache.has(_wpCurrent.url)) _wpDraw();
    else renderWallpaperDeband(_wpCurrent.layer, _wpCurrent.url);
}
let _wpResizeRaf = 0;
function _wpScheduleRefresh() {
    if (_wpResizeRaf) return;
    _wpResizeRaf = requestAnimationFrame(() => {
        _wpResizeRaf = 0;
        _wpDebandRefresh();
    });
}
window.addEventListener("resize", _wpScheduleRefresh);
// layer box can change without a window resize (webview chrome,
// maximize); observe it directly so no stale canvas stretches
const _wpRo = window.ResizeObserver ? new ResizeObserver(_wpScheduleRefresh) : null;
try {
    window.matchMedia("(prefers-reduced-transparency: reduce)")
        .addEventListener("change", _wpDebandRefresh);
    window.matchMedia("(forced-colors: active)")
        .addEventListener("change", _wpDebandRefresh);
} catch (e) { /* older WebKit: no change events, initial check stands */ }

// Final-stage dither overlay (Hanekawa 2026-12-31: banding still
// visible in the real app after the shader dithers). Research rule:
// dither must be LAST, immediately before the 8-bit write -- every
// translucent tint, backdrop blur and compositor pass after a
// shader dither requantizes in 8-bit and scales the dither below
// the +/-0.5 LSB needed to break plateaus. The one place still
// after all of that is a compositor overlay: a 64x64 blue-noise
// threshold tile (white where the void-and-cluster rank is in the
// lower half) at opacity 1/255 with mix-blend-mode:plus-lighter
// adds exactly +1 LSB to half the pixels and 0 to the rest --
// ordered threshold dither at final quantization, mean +0.5 LSB,
// no visible grain (measured in-app: sidebar pixels in plateau
// runs >=8px fell 0.219 -> 0.005, crop at 2x shows no grain).
// z-index 999 sits above the shell/panels/sidebar/cards and below
// the viewer (z-index 1000), so the viewed image keeps exact
// pixels; viewer chrome is covered by the glass shader dither.
// Skipped under reduced-transparency / forced-colors, same as the
// wallpaper deband.
function _installFinalDither() {
    if (document.querySelector(".final-dither")) return;
    try {
        if (window.matchMedia("(prefers-reduced-transparency: reduce)").matches) return;
        if (window.matchMedia("(forced-colors: active)").matches) return;
    } catch (e) { /* matchMedia always exists in practice */ }
    const raw = atob(_BLUE_NOISE_B64);
    const c = document.createElement("canvas");
    c.width = c.height = 64;
    const ctx = c.getContext("2d");
    if (!ctx) return;
    const img = ctx.createImageData(64, 64);
    for (let i = 0; i < 64 * 64; i++) {
        const v = raw.charCodeAt(i) < 128 ? 255 : 0;
        img.data[i * 4] = img.data[i * 4 + 1] = img.data[i * 4 + 2] = v;
        img.data[i * 4 + 3] = 255;
    }
    ctx.putImageData(img, 0, 0);
    const d = document.createElement("div");
    d.className = "final-dither";
    d.setAttribute("aria-hidden", "true");
    d.style.backgroundImage = `url(${c.toDataURL()})`;
    document.body.appendChild(d);
    // Scale-aware tile (Hanekawa 2026-12-31: frost fine fullscreen,
    // banded windowed; worker-logs glass panel banded): at a
    // fractional devicePixelRatio (KDE 1.25/1.5 windowed) a 64 CSS px
    // tile is resampled by the compositor -- tile pixels land on
    // fractional device pixels, some rows get the +1 LSB twice and
    // some never, and the dither itself prints as horizontal band
    // strips. Size the tile 64/dpr CSS px so one tile pixel is
    // exactly one device pixel at any scale, and re-size when the
    // scale changes (windowed <-> fullscreen, monitor move).
    const sizeTile = () => {
        const dpr = window.devicePixelRatio || 1;
        const px = `${64 / dpr}px`;
        d.style.backgroundSize = `${px} ${px}`;
    };
    sizeTile();
    window.addEventListener("resize", sizeTile);
    try {
        const watchScale = () => {
            const mq = window.matchMedia(
                `(resolution: ${window.devicePixelRatio || 1}dppx)`);
            mq.addEventListener("change", () => { sizeTile(); watchScale(); },
                { once: true });
        };
        watchScale();
    } catch (e) { /* resize listener still covers scale changes */ }
}
if (document.readyState === "loading")
    document.addEventListener("DOMContentLoaded", _installFinalDither);
else _installFinalDither();

function applySurfaceStyle(style) {
    const value = ["frost", "glass", "solid"].includes(style) ? style : "frost";
    document.documentElement.dataset.surface = value;
    _wpDebandRefresh();
    const radio = document.querySelector(`input[name="surfaceStyle"][value="${value}"]`);
    if (radio) radio.checked = true;
    return value;
}

// POSTs are chained so rapid flips reach the server in click order (an
// unsequenced pair could land reversed and persist the older choice);
// only the latest flip may roll the UI back, to the last saved value
let _appearanceChain = Promise.resolve();
const _appearanceSeq = { theme_mode: 0, surface_style: 0 };
const _appearanceRevision = { theme_mode: 0, surface_style: 0 };
const _appearanceSaved = {};
function _normalizeAppearance(key, value) {
    if (key === "theme_mode") return ["dark", "light", "system"].includes(value) ? value : "dark";
    return ["frost", "glass", "solid"].includes(value) ? value : "frost";
}
function _saveAppearance(key, value, prev, revert, label) {
    if (!(key in _appearanceSaved)) _appearanceSaved[key] = _normalizeAppearance(key, prev);
    const seq = ++_appearanceSeq[key];
    const op = () =>
        fetch("/api/ui_config", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({[key]: value}) })
            .then(r => { if (!r.ok) throw new Error(r.status); _appearanceSaved[key] = value; })
            .catch(() => {
                if (seq !== _appearanceSeq[key]) return; // a newer flip owns the UI
                const saved = _normalizeAppearance(key, _appearanceSaved[key]);
                uiConfig[key] = revert(saved) || saved;
                if (typeof showToast === "function") showToast("Could not save " + label);
            });
    // rejection-proof: a throwing rollback must not poison later saves
    _appearanceChain = _appearanceChain.then(op, op);
}

function changeSurfaceStyle(style) {
    _appearanceRevision.surface_style++;
    const prev = uiConfig.surface_style;
    uiConfig.surface_style = applySurfaceStyle(style);
    _saveAppearance("surface_style", uiConfig.surface_style, prev,
        v => applySurfaceStyle(v), "surface style");
}

// Worker panel opacity (Hanekawa 2026-12-31): user-set, live on
// slider input (not after saving settings), persisted debounced.
function applyConsoleOpacity(value) {
    const pct = Math.min(100, Math.max(10,
        Math.round(Number(value)) || 62));
    document.documentElement.style.setProperty(
        "--console-opacity", pct + "%");
    const slider = document.getElementById("consoleOpacity");
    if (slider && Number(slider.value) !== pct) slider.value = pct;
    const label = document.getElementById("consoleOpacityValue");
    if (label) label.textContent = pct + "%";
    return pct;
}
let _consoleOpacityTimer = null;
function changeConsoleOpacity(value) {
    uiConfig.console_opacity = applyConsoleOpacity(value);
    clearTimeout(_consoleOpacityTimer);
    _consoleOpacityTimer = setTimeout(() => {
        fetch("/api/ui_config", { method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(
                {console_opacity: uiConfig.console_opacity}) })
            .catch(() => { if (typeof showToast === "function")
                showToast("Could not save panel opacity"); });
    }, 300);
}

// Worker panel blur intensity (Hanekawa 2026-12-31): same deal as
// opacity — user-set, live on slider input, persisted debounced.
// 0px is the shipped flat look (no second backdrop blur, so no
// banding); raising it is the user's choice.
function applyConsoleBlur(value) {
    const px = Math.min(30, Math.max(0,
        Math.round(Number(value)) || 0));
    document.documentElement.style.setProperty(
        "--console-blur", px + "px");
    const slider = document.getElementById("consoleBlur");
    if (slider && Number(slider.value) !== px) slider.value = px;
    const label = document.getElementById("consoleBlurValue");
    if (label) label.textContent = px + "px";
    return px;
}
let _consoleBlurTimer = null;
function changeConsoleBlur(value) {
    uiConfig.console_blur = applyConsoleBlur(value);
    clearTimeout(_consoleBlurTimer);
    _consoleBlurTimer = setTimeout(() => {
        fetch("/api/ui_config", { method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(
                {console_blur: uiConfig.console_blur}) })
            .catch(() => { if (typeof showToast === "function")
                showToast("Could not save panel blur"); });
    }, 300);
}

function _applyThemeMode(mode) {
    mode = _normalizeAppearance("theme_mode", mode);
    let resolvedTheme = mode === 'system' ? ((window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light') : mode;
    applyRenderTheme(resolvedTheme);
    const radio = document.querySelector(`input[name="themeMode"][value="${CSS.escape(mode)}"]`);
    if (radio) radio.checked = true;
    return mode;
}

function changeThemeMode(mode) {
    _appearanceRevision.theme_mode++;
    if (!["dark", "light", "system"].includes(mode)) mode = "dark";
    const prev = uiConfig.theme_mode;
    uiConfig.theme_mode = mode;
    _applyThemeMode(mode);
    _saveAppearance("theme_mode", mode, prev, _applyThemeMode, "theme");
}

function applyRenderTheme(themeStr) {
    themeStr = themeStr === 'light' ? 'light' : 'dark';
    currentActiveTheme = themeStr;
    document.documentElement.setAttribute('data-theme', themeStr);
    const themeMeta = document.querySelector('meta[name="theme-color"]');
    if (themeMeta) themeMeta.content = themeStr === 'light' ? '#eef1f6' : '#0b0e14';

    // wallpaper first: a colors-less config (pre-load flip) used to return
    // before this and keep the old theme's wallpaper until a tab switch
    let activeTabBtn = document.querySelector(".tab-btn.active");
    if (activeTabBtn && activeTabBtn.dataset.arg) updateBackground(activeTabBtn.dataset.arg);
    if (window.requestIdleCallback) requestIdleCallback(preloadWallpapers, {timeout:5000});
    else setTimeout(preloadWallpapers, 3000);
    let colors = uiConfig.colors && uiConfig.colors[themeStr];
    if (window.applyThemePack && !colors) window.applyThemePack(themeStr);
    if (!colors) return;
    for (const key of ['title','text','accent','tab_text','tab_hover_bg','tab_active_bg','btn_start_bg','btn_start_text','btn_stop_bg','btn_stop_text'])
        updateLiveColor(key, colors[key], false);
    // Theme pack layers over the legacy palette (Default pack clears
    // its overrides, preserving the palette exactly). System mode
    // reaches here with the resolved variant, so packs follow the OS.
    if (window.applyThemePack) window.applyThemePack(themeStr);
}

// Themed RGB wheel picker replacing native (always-white) color dialog:
// hue/saturation disc + lightness slider + hex code input.
function _hslToHex(h,s,l){s/=100;l/=100;const k=n=>(n+h/30)%12,a=s*Math.min(l,1-l),f=n=>l-a*Math.max(-1,Math.min(k(n)-3,Math.min(9-k(n),1)));return '#'+[f(0),f(8),f(4)].map(v=>Math.round(v*255).toString(16).padStart(2,'0')).join('');}
function _hexToHsl(hex){let alpha=1;const rm=/^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([\d.]+)\s*)?\)$/i.exec(hex||'');let rgb=null;if(rm){rgb=[+rm[1],+rm[2],+rm[3]];if(rm[4]!==undefined)alpha=Math.min(1,Math.max(0,parseFloat(rm[4])));}const m=rgb?null:/^#?([0-9a-f]{6})$/i.exec(hex||'');if(!rgb&&!m)return[0,100,50,1];let[r,g,b]=rgb?rgb.map(v=>v/255):[0,2,4].map(i=>parseInt(m[1].substr(i,2),16)/255);const mx=Math.max(r,g,b),mn=Math.min(r,g,b);let h=0;const d=mx-mn;if(d){if(mx===r)h=((g-b)/d)%6;else if(mx===g)h=(b-r)/d+2;else h=(r-g)/d+4;h*=60;if(h<0)h+=360;}const l=(mx+mn)/2,s=d?d/(1-Math.abs(2*l-1)):0;return[h,s*100,l*100,alpha];}
document.addEventListener('DOMContentLoaded',()=>{
 document.querySelectorAll('input[type="color"].color-circle').forEach(inp=>{
  const btn=document.createElement('button');btn.type='button';btn.className='color-wheel-btn';btn.id=inp.id;btn.dataset.arg=inp.dataset.arg;btn.value=inp.value;btn.style.background=inp.value||'#888';btn.setAttribute('aria-label','Pick color: '+(inp.dataset.arg||'').replace(/_/g,' '));btn.setAttribute('aria-haspopup','dialog');btn.setAttribute('aria-expanded','false');
  inp.replaceWith(btn);
  btn.addEventListener('click',()=>{
   // remove the old popover AND its document close listener (re-clicking
   // the same button used to stack one listener per reopen)
   const oldPop=document.querySelector('.color-pop');
   if(oldPop){const sameBtn=oldPop._btn===btn;if(oldPop._closePop)oldPop._closePop(false);else oldPop.remove();if(sameBtn)return;}
   let[h,s,l,alpha]=_hexToHsl(btn.value||'#00d2d3');
   const pop=document.createElement('div');pop.className='color-pop';pop._btn=btn;pop.setAttribute('role','dialog');pop.setAttribute('aria-label','Color picker: '+(btn.dataset.arg||'').replace(/_/g,' '));btn.setAttribute('aria-expanded','true');
   pop.innerHTML='<canvas width="180" height="180"></canvas><input type="range" min="0" max="100" aria-label="Lightness"><div class="hexrow"><span class="swatch"></span><input aria-label="Hex color code" spellcheck="false"></div>';
   document.body.appendChild(pop);
   const r=btn.getBoundingClientRect();pop.style.left=Math.max(8,Math.min(r.left,innerWidth-248))+'px';pop.style.top=Math.max(8,Math.min(r.bottom+8,innerHeight-300))+'px';
   const cv=pop.querySelector('canvas'),ctx=cv.getContext('2d'),range=pop.querySelector('input[type=range]'),hex=pop.querySelector('.hexrow input'),sw=pop.querySelector('.swatch');
   range.value=l;
   // disc pixels depend only on lightness: cache per quantized l so a
   // pointermove drag redraws the marker, not 32,400 pixels
   let _discCache=null,_discL=null;
   const draw=()=>{const ql=Math.round(l);if(!_discCache||_discL!==ql){_discL=ql;_discCache=document.createElement('canvas');_discCache.width=_discCache.height=180;const dctx=_discCache.getContext('2d'),img=dctx.createImageData(180,180);for(let y=0;y<180;y++)for(let x=0;x<180;x++){const dx=x-90,dy=y-90,d=Math.hypot(dx,dy),i=(y*180+x)*4;if(d>90){img.data[i+3]=0;continue;}const hue=(Math.atan2(dy,dx)*180/Math.PI+360)%360,c=_hslToHex(hue,d/90*100,ql);img.data[i]=parseInt(c.substr(1,2),16);img.data[i+1]=parseInt(c.substr(3,2),16);img.data[i+2]=parseInt(c.substr(5,2),16);img.data[i+3]=255;}dctx.putImageData(img,0,0);}ctx.clearRect(0,0,180,180);ctx.drawImage(_discCache,0,0);ctx.beginPath();ctx.arc(90+Math.cos(h*Math.PI/180)*s/100*90,90+Math.sin(h*Math.PI/180)*s/100*90,6,0,7);ctx.strokeStyle='#fff';ctx.lineWidth=2;ctx.stroke();};
   const apply=()=>{const hexC=_hslToHex(h,s,l);const c=alpha<1?`rgba(${parseInt(hexC.substr(1,2),16)}, ${parseInt(hexC.substr(3,2),16)}, ${parseInt(hexC.substr(5,2),16)}, ${alpha})`:hexC;btn.value=c;btn.style.background=c;hex.value=hexC.toUpperCase();sw.style.background=c;draw();updateLiveColor(btn.dataset.arg,c);};
   cv.addEventListener('pointerdown',e=>{const pid=e.pointerId;const pick=ev=>{if(ev.pointerId!==pid||!pop.isConnected)return;const b=cv.getBoundingClientRect(),dx=ev.clientX-b.left-90,dy=ev.clientY-b.top-90,d=Math.min(90,Math.hypot(dx,dy));h=(Math.atan2(dy,dx)*180/Math.PI+360)%360;s=d/90*100;apply();};pick(e);const mv=ev=>pick(ev);addEventListener('pointermove',mv);const up=ev=>{if(ev.pointerId!==pid)return;removeEventListener('pointermove',mv);removeEventListener('pointerup',up);removeEventListener('pointercancel',up);};addEventListener('pointerup',up);addEventListener('pointercancel',up);});
   range.addEventListener('input',()=>{l=+range.value;apply();});
   hex.addEventListener('change',()=>{let v=hex.value.trim();if(!v.startsWith('#'))v='#'+v;if(/^#[0-9a-f]{6}$/i.test(v)){[h,s,l]=_hexToHsl(v);alpha=1;range.value=l;apply();}else hex.value=_hslToHex(h,s,l).toUpperCase();});
   draw();hex.value=_hslToHex(h,s,l).toUpperCase();sw.style.background=btn.value;
   pop._closePop=restore=>{const hadFocus=pop.contains(document.activeElement);pop.remove();document.removeEventListener('pointerdown',pop._close);document.removeEventListener('keydown',pop._esc,true);btn.setAttribute('aria-expanded','false');if(restore&&hadFocus)btn.focus();};
   pop._close=e=>{if(!pop.contains(e.target)&&e.target!==btn)pop._closePop(false);};
   // Tab/focus leaving the pop closes it — otherwise it floats over other
   // layers (viewer) where the viewer key guard makes it un-Escapeable
   pop.addEventListener('focusout',e=>{if(e.relatedTarget&&!pop.contains(e.relatedTarget)&&e.relatedTarget!==btn)pop._closePop(false);});
   pop._esc=e=>{if(e.key==='Escape'){if(typeof _escBail==='function'&&_escBail(e))return;if(typeof _escAnyOpen==='function'&&_escAnyOpen('confirm','customSelect','datePicker','galleryDropdown','ctx','jxlModal','queueList','autosuggest'))return;e.preventDefault();e.stopImmediatePropagation();pop._closePop(true);if(!pop.isConnected&&document.activeElement===document.body)btn.focus();}};
   document.addEventListener('keydown',pop._esc,true);
   setTimeout(()=>{if(pop.isConnected)document.addEventListener('pointerdown',pop._close);},0);
   hex.focus({preventScroll:true});
  });
 });
});
