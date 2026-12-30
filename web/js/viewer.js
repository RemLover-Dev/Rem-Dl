/* Viewer raster pipeline: stage images, 1/3+1/6 samples, stepped
 * scaler, CPU Lanczos worker. Extracted from script.js (removable:
 * delete this file + its script tag and paste the block back).
 * Loaded before script.js; all cross-references are call-time
 * globals (paintViewer, viewerResource, scheduleViewerPaint). */
// Image the canvas currently paints: the display copy at stage 1, the
// original at stage 2. Painting goes through the canvas, never the <img>.
let viewerStageImage = null;
// animated rasters (gif/apng) can't go through the canvas painter — it freezes
// them on frame 0 — so they render via the live <img> fallback path instead
let viewerAnimatedRaster = false;

// Animated WebP/APNG/AVIF/JXL often hide behind still-looking names:
// extension alone misses them and the canvas painter freezes frame 0.
// Sniff the header bytes (PNG acTL before IDAT; WebP VP8X animation flag
// / ANIM chunk; AVIF 'avis' ftyp brand; JXL codestream have_animation
// bit) before reveal. Only png/webp/avif/jxl candidates pay the probe;
// gif/apng are animated by extension, everything else is not sniffed.
let viewerDisplayPinned = false; // display copy pinned only until stage 2 lands
const VIEWER_ANIM_SNIFF_CAP = 64 * 1024;
const _viewerAnimatedCache = new Map(); // url -> Promise<boolean>
// JXL codestream header (ISO/IEC 18181-1): SizeHeader, then
// ImageMetadata. Animation is one bit (have_animation) after the
// optional orientation/intrinsic-size/preview fields; everything is
// LSB-first bit-packed, U32 fields use a 2-bit distribution selector.
// Any overrun or inconsistency reads as "not animated" — the still
// path is the safe fallback, a false positive would lose the filter
// pipeline for a still image.
function viewerJxlCodestreamAnimated(b, offset) {
    let pos = offset * 8;
    const total = b.length * 8;
    const bits = n => {
        if (pos + n > total) throw new Error('jxl header truncated');
        let v = 0;
        for (let i = 0; i < n; i++, pos++) v |= ((b[pos >> 3] >> (pos & 7)) & 1) << i;
        return v;
    };
    const u32 = dists => {
        const d = dists[bits(2)];
        return d[0] + (d[1] ? bits(d[1]) : 0);
    };
    const sizeHeader = () => {
        if (bits(1)) { bits(5); bits(3); return; } // small: div8 height + ratio
        u32([[1, 9], [1, 13], [1, 18], [1, 30]]);
        if (bits(3) === 0) u32([[1, 9], [1, 13], [1, 18], [1, 30]]); // ratio 0: explicit width
    };
    try {
        sizeHeader();
        if (bits(1)) return false; // all_default metadata: no animation
        if (!bits(1)) return false; // no extra fields: no animation either
        bits(3); // orientation
        if (bits(1)) sizeHeader(); // intrinsic size
        if (bits(1)) { // preview header
            if (bits(1)) { bits(5); if (bits(3) === 0) bits(5); }
            else {
                u32([[1, 6], [1, 8], [1, 10], [1, 12]]);
                if (bits(3) === 0) u32([[1, 6], [1, 8], [1, 10], [1, 12]]);
            }
        }
        return bits(1) === 1; // have_animation
    } catch (e) { return false; }
}
function viewerBytesAnimated(b) {
    if (!b || b.length < 16) return false;
    const tag = (o) => String.fromCharCode(b[o], b[o + 1], b[o + 2], b[o + 3]);
    if (b[0] === 0x89 && tag(1) === 'PNG\r') { // APNG: acTL chunk before IDAT
        let o = 8;
        while (o + 8 <= b.length) {
            const len = (b[o] << 24 | b[o + 1] << 16 | b[o + 2] << 8 | b[o + 3]) >>> 0;
            const type = tag(o + 4);
            if (type === 'acTL') return true;
            if (type === 'IDAT' || type === 'IEND') return false;
            if (len > b.length) return false; // truncated by the cap: no verdict
            o += 12 + len;
        }
        return false;
    }
    // Animated AVIF: ISOBMFF ftyp major/compatible brand 'avis'. A still
    // AVIF ('avif'/'mif1' without avis) must not take the animated path.
    // JXL container: ftyp brand 'jxl ' — animation lives in the
    // codestream header inside the jxlc/jxlp box, parsed below.
    if (b.length >= 16 && tag(4) === 'ftyp') {
        const boxLen = Math.min(b.length, (b[0] << 24 | b[1] << 16 | b[2] << 8 | b[3]) >>> 0);
        let isJxl = false;
        for (let o = 8; o + 4 <= boxLen; o += 4) {
            if (tag(o) === 'avis') return true;
            if (tag(o) === 'jxl ') isJxl = true;
        }
        if (!isJxl) return false;
        // Walk top-level boxes to the codestream. jxlp payloads carry a
        // 4-byte chunk index before the codestream bytes; the header
        // sits in the first chunk, so one box is enough to decide.
        let o = boxLen;
        while (o + 8 <= b.length) {
            let size = (b[o] << 24 | b[o + 1] << 16 | b[o + 2] << 8 | b[o + 3]) >>> 0;
            const type = tag(o + 4);
            let head = 8;
            if (size === 1) { // 64-bit largesize; header fields we need are small
                if (o + 16 > b.length) return false;
                size = (b[o + 8] << 24 | b[o + 9] << 16 | b[o + 10] << 8 | b[o + 11]) * 4294967296 +
                    ((b[o + 12] << 24 | b[o + 13] << 16 | b[o + 14] << 8 | b[o + 15]) >>> 0);
                head = 16;
            } else if (size === 0) size = b.length - o;
            if (size < head) return false;
            if (type === 'jxlc' || type === 'jxlp') {
                // Container codestreams omit the FF 0A signature (the
                // signature box replaces it); tolerate encoders that
                // include it anyway.
                let start = o + head + (type === 'jxlp' ? 4 : 0);
                if (b[start] === 0xff && b[start + 1] === 0x0a) start += 2;
                return viewerJxlCodestreamAnimated(b, start);
            }
            o += size;
        }
        return false;
    }
    // Naked JXL codestream: FF 0A signature, then the bit-packed header.
    if (b[0] === 0xff && b[1] === 0x0a) return viewerJxlCodestreamAnimated(b, 2);
    if (tag(0) === 'RIFF' && tag(8) === 'WEBP') {
        let o = 12;
        while (o + 8 <= b.length) {
            const type = tag(o);
            const len = (b[o + 4] | b[o + 5] << 8 | b[o + 6] << 16 | b[o + 7] << 24) >>> 0;
            if (type === 'ANIM' || type === 'ANMF') return true;
            if (type === 'VP8X' && o + 8 < b.length && (b[o + 8] & 0x02)) return true;
            if (len > b.length) return false;
            o += 8 + len + (len & 1);
        }
    }
    return false;
}
function viewerAnimatedByExt(url, filename) {
    return /\.(gif|apng)(\?|#|$)/i.test(url || '') || /\.(gif|apng)$/i.test(filename || '');
}
function sniffViewerAnimated(url, filename) {
    if (viewerAnimatedByExt(url, filename)) return Promise.resolve(true);
    // test BOTH names: an extension-less filename used to shadow a
    // .png/.webp URL and skip the sniff that unfreezes animated rasters
    const urlPath = String(url || '').split(/[?#]/)[0].toLowerCase();
    if (!/\.(png|webp|avif|jxl)$/.test(String(filename || '').toLowerCase())
            && !/\.(png|webp|avif|jxl)$/.test(urlPath)) return Promise.resolve(false);
    const hit = _viewerAnimatedCache.get(url);
    if (hit) return hit;
    const probe = (async () => {
        const ctl = typeof AbortController === 'function' ? new AbortController() : null;
        const timer = ctl ? setTimeout(() => ctl.abort(), 8000) : 0;
        try {
            const resp = await fetch(url, {
                headers: { Range: 'bytes=0-' + (VIEWER_ANIM_SNIFF_CAP - 1) },
                signal: ctl ? ctl.signal : undefined,
            });
            if (!resp.ok && resp.status !== 206) return null; // no verdict: do not cache
            let bytes;
            if (resp.body && resp.body.getReader) {
                // stream cap: a server ignoring Range must not ship the file
                const reader = resp.body.getReader();
                const chunks = []; let total = 0;
                while (total < VIEWER_ANIM_SNIFF_CAP) {
                    const { done, value } = await reader.read();
                    if (done) break;
                    chunks.push(value); total += value.length;
                }
                try { await reader.cancel(); } catch (e) {}
                bytes = new Uint8Array(Math.min(total, VIEWER_ANIM_SNIFF_CAP));
                let o = 0;
                for (const c of chunks) { const take = Math.min(c.length, bytes.length - o); bytes.set(c.subarray(0, take), o); o += take; if (o >= bytes.length) break; }
            } else if (resp.headers.get('content-length') !== null && Number(resp.headers.get('content-length')) <= VIEWER_ANIM_SNIFF_CAP) {
                bytes = new Uint8Array(await resp.arrayBuffer());
            } else return null;
            return viewerBytesAnimated(bytes);
        } catch (e) { return null; }
        finally { if (timer) clearTimeout(timer); }
    })().then(v => {
        if (v === null) { // failed probe: fall back to extension, retry next open
            if (_viewerAnimatedCache.get(url) === probe) _viewerAnimatedCache.delete(url);
            return false;
        }
        return v;
    });
    _viewerAnimatedCache.set(url, probe);
    while (_viewerAnimatedCache.size > 128) _viewerAnimatedCache.delete(_viewerAnimatedCache.keys().next().value);
    return probe;
}

// Alpha checkerboard (Gwenview paints one behind transparent images):
// subtle theme-aware grays, drawn only under the image rect so opaque
// images cover it completely and letterbox stays clean. Pattern is
// cached per theme; cell size is in device pixels at the call site.
let _viewerCheckerPattern = null;
let _viewerCheckerKey = '';
function viewerCheckerFill(ctx, x, y, w, h, cell) {
    if (!(w > 0) || !(h > 0)) return;
    const light = typeof document !== 'undefined' &&
        document.documentElement && document.documentElement.dataset.theme === 'light';
    const key = (light ? 'light' : 'dark') + ':' + cell;
    if (!_viewerCheckerPattern || _viewerCheckerKey !== key) {
        const c = document.createElement('canvas');
        c.width = c.height = cell * 2;
        const g = c.getContext('2d');
        if (!g) return;
        g.fillStyle = light ? '#e8e8e8' : '#2b2b2b';
        g.fillRect(0, 0, cell * 2, cell * 2);
        g.fillStyle = light ? '#cfcfcf' : '#1d1d1d';
        g.fillRect(0, 0, cell, cell);
        g.fillRect(cell, cell, cell, cell);
        _viewerCheckerPattern = ctx.createPattern(c, 'repeat');
        _viewerCheckerKey = key;
        c.width = c.height = 1;
    }
    if (!_viewerCheckerPattern) return;
    ctx.save();
    ctx.beginPath();
    ctx.rect(x, y, w, h);
    ctx.clip();
    ctx.fillStyle = _viewerCheckerPattern;
    // Anchor the pattern to the image origin so cells don't swim while
    // panning: translate by the fractional remainder of the origin.
    ctx.translate(x % (cell * 2), y % (cell * 2));
    ctx.fillRect(x - (x % (cell * 2)), y - (y % (cell * 2)), w + cell * 2, h + cell * 2);
    ctx.restore();
}

// Optional post-downscale sharpening (Settings, off by default): mild
// unsharp mask against a 3x3 gaussian blur. Alpha is never touched and
// pixels with any non-opaque neighbour are skipped, so transparent
// edges don't grow colour halos. Mutates and returns the pixel array.
function viewerApplyUnsharp(pixels, w, h) {
    if (!pixels || w < 3 || h < 3) return pixels;
    const src = new Uint8ClampedArray(pixels);
    const amount = 0.4;
    for (let y = 1; y < h - 1; y++) {
        for (let x = 1; x < w - 1; x++) {
            const i = (y * w + x) * 4;
            if (src[i + 3] !== 255) continue;
            let opaque = true;
            for (let dy = -1; dy <= 1 && opaque; dy++)
                for (let dx = -1; dx <= 1; dx++)
                    if (src[i + (dy * w + dx) * 4 + 3] !== 255) { opaque = false; break; }
            if (!opaque) continue;
            for (let c = 0; c < 3; c++) {
                const blur = (src[i - w * 4 - 4 + c] + 2 * src[i - w * 4 + c] + src[i - w * 4 + 4 + c] +
                    2 * src[i - 4 + c] + 4 * src[i + c] + 2 * src[i + 4 + c] +
                    src[i + w * 4 - 4 + c] + 2 * src[i + w * 4 + c] + src[i + w * 4 + 4 + c]) / 16;
                pixels[i + c] = src[i + c] + amount * (src[i + c] - blur);
            }
        }
    }
    return pixels;
}

// Gwenview-style multiresolution raster (lib/documentview/rasterimageitem):
// the original plus 1/3 and 1/6 samples; paint picks the coarsest sample
// still above the zoom threshold so a huge bitmap is never resampled whole.
const VIEWER_SAMPLE_THIRD = 1 / 3;
const VIEWER_SAMPLE_SIXTH = 1 / 6;
const viewerDetailCache = new Map(); // url -> {img, third, sixth}
function viewerDetailFor(url) {
    const hit = viewerDetailCache.get(url);
    if (hit) { viewerDetailCache.delete(url); viewerDetailCache.set(url, hit); }
    return hit;
}
function viewerRasterBytes(image) {
    return image ? (image.naturalWidth || image.width || 0) * (image.naturalHeight || image.height || 0) * 4 : 0;
}
function viewerReusableBytes(pinned) {
    // Budget counts only reusable cache: the pinned current/display image
    // is on screen, so its size must not evict every neighbor.
    const images = new Set();
    for (const [url, record] of _viewerPreloadRecords) {
        if (!record.pending && record.image && record.image !== viewerStageImage && !pinned(url)) images.add(record.image);
    }
    for (const [url, detail] of viewerDetailCache) {
        if (pinned(url) || detail.img === viewerStageImage) continue;
        if (detail.img) images.add(detail.img);
        if (detail.third) images.add(detail.third);
        if (detail.sixth) images.add(detail.sixth);
    }
    let bytes = 0;
    for (const image of images) bytes += viewerRasterBytes(image);
    return bytes;
}
function trimViewerCaches(protectUrl) {
    const lowMemory = typeof navigator !== 'undefined' && navigator.deviceMemory && navigator.deviceMemory <= 4;
    const lite = typeof lightweightUI === 'function' && lightweightUI();
    const budget = (lite ? (lowMemory ? 24 : 32) : (lowMemory ? 48 : 64)) * 1024 * 1024;
    const maxDetails = lite ? 2 : 3;
    const maxPreloads = lite ? 4 : 5; // lite: current display+original + both neighbors
    const pinned = url => !!url && (url === viewerResource.url ||
        (viewerDisplayPinned && url === displayImageUrl(viewerResource.url)));
    // Unified drop: a detail and its preload retain the same bitmap, so
    // dropping only one side frees nothing. Drop both, plus the display
    // copy of the same image.
    const dropUrl = (url) => {
        const detail = viewerDetailCache.get(url);
        if (detail) {
            viewerDetailCache.delete(url);
            for (const sample of [detail.third, detail.sixth]) {
                if (sample && sample.close) { try { sample.close(); } catch (e) {} }
                else if (sample && sample.getContext) sample.width = sample.height = 1;
            }
        }
        const record = _viewerPreloadRecords.get(url);
        _viewerPreloadCache.delete(url);
        _viewerPreloadRecords.delete(url);
        if (record && record.image && record.image !== viewerStageImage) {
            record.image.onload = record.image.onerror = null;
            record.image.src = '';
            if (record.pending && record.cancel) record.cancel();
        }
        return !!(detail || record);
    };
    const dropEntry = (url) => {
        const record = _viewerPreloadRecords.get(url);
        let dropped = dropUrl(url);
        const disp = displayImageUrl(url);
        if (disp && disp !== url && disp !== protectUrl && !pinned(disp)) dropped = dropUrl(disp) || dropped;
        // a preload whose bitmap is a detail under another key retains
        // through that detail too: drop the detail side as well
        if (record && record.image) {
            for (const [key, detail] of [...viewerDetailCache]) {
                if (detail.img === record.image && detail.img !== viewerStageImage && key !== protectUrl && !pinned(key)) {
                    dropped = dropUrl(key) || dropped;
                }
            }
        }
        return dropped;
    };
    const dropDetail = () => {
        for (const [url, detail] of viewerDetailCache) {
            if (detail.img === viewerStageImage || pinned(url) || url === protectUrl) continue;
            return dropEntry(url);
        }
        return false;
    };
    const dropPreload = () => {
        for (const [url] of _viewerPreloadCache) {
            const record = _viewerPreloadRecords.get(url);
            // never evict the entry a caller just inserted and is awaiting
            if (pinned(url) || url === protectUrl || (record && record.image === viewerStageImage)) continue;
            return dropEntry(url);
        }
        return false;
    };
    while (viewerDetailCache.size > maxDetails && dropDetail()) {}
    while (_viewerPreloadCache.size > maxPreloads && dropPreload()) {}
    while (viewerReusableBytes(pinned) > budget) {
        if (!dropDetail() && !dropPreload()) break;
    }
}

function releaseViewerCaches() {
    // also drop the fit raster + stage ref: callers that only release
    // caches (not full close) otherwise kept a full-size canvas alive
    clearViewerFitRaster();
    viewerStageImage = null;
    viewerDisplayPinned = false;
    for (const detail of viewerDetailCache.values()) {
        for (const sample of [detail.third, detail.sixth]) {
            if (sample && sample.close) { try { sample.close(); } catch (e) {} }
            else if (sample && sample.getContext) sample.width = sample.height = 1;
        }
    }
    viewerDetailCache.clear();
    for (const record of _viewerPreloadRecords.values()) {
        if (record && record.image) {
            record.image.onload = record.image.onerror = null;
            record.image.src = '';
            if (record.pending && record.cancel) record.cancel();
        }
    }
    _viewerPreloadRecords.clear();
    _viewerPreloadCache.clear();
}
// Fit uses the software filter; only manual zoom needs reduced samples.
function ensureViewerSample(detail, scale) {
    if (!detail || viewerZoom === 1 || scale > VIEWER_SAMPLE_THIRD) return;
    const name = scale <= VIEWER_SAMPLE_SIXTH ? 'sixth' : 'third';
    if (detail[name] || detail[name + 'Pending'] || detail[name + 'Failed']) return;
    detail[name + 'Pending'] = true;
    const image = detail.img;
    let building;
    try { building = buildViewerSample(image, name === 'sixth' ? VIEWER_SAMPLE_SIXTH : VIEWER_SAMPLE_THIRD); }
    catch (e) { detail[name + 'Pending'] = false; detail[name + 'Failed'] = true; return; }
    building.then(sample => {
        detail[name + 'Pending'] = false;
        if (!sample) { detail[name + 'Failed'] = true; return; }
        if (viewerDetailCache.get(viewerResource.url) === detail && viewerStageImage === image) {
            detail[name] = sample;
            trimViewerCaches();
            paintViewer();
        } else if (sample.close) { try { sample.close(); } catch (e) {} }
        else if (sample.getContext) sample.width = sample.height = 1;
    }).catch(() => { detail[name + 'Pending'] = false; detail[name + 'Failed'] = true; });
}
function buildViewerSample(image, scaleFactor) {
    const w = Math.max(1, Math.round(image.naturalWidth * scaleFactor));
    const h = Math.max(1, Math.round(image.naturalHeight * scaleFactor));
    if (w >= image.naturalWidth || h >= image.naturalHeight) return Promise.resolve(null);
    if (typeof createImageBitmap === 'function') {
        return createImageBitmap(image, { resizeWidth: w, resizeHeight: h, resizeQuality: 'high' })
            .catch(() => viewerSampleFallback(image, w, h));
    }
    return Promise.resolve(viewerSampleFallback(image, w, h));
}
// Stepped downscale for engines whose drawImage has no area prefilter
// (WebKitGTK ignores imageSmoothingQuality): even a 0.75x single bilinear
// draw moirés there, so ANY downscale first halves (repeated 0.5x steps
// approximate area averaging) until at/below destination size, then the
// final draw is a <=2x upscale. Upscales stay a single draw, so
// pixel-peeping is untouched.
function viewerDrawScaled(ctx, img, sx, sy, sw, sh, dx, dy, dw, dh) {
    if (!(sw > dw && sh > dh) || sw <= 2 || sh <= 2) {
        ctx.drawImage(img, sx, sy, sw, sh, dx, dy, dw, dh);
        return;
    }
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    let src = img, ox = sx, oy = sy, cw = sw, ch = sh;
    while (cw > dw && ch > dh && cw > 2 && ch > 2) {
        const w = Math.max(1, Math.ceil(cw / 2)), h = Math.max(1, Math.ceil(ch / 2));
        const t = document.createElement('canvas'); t.width = w; t.height = h;
        const g = t.getContext('2d');
        if (!g) break;
        g.imageSmoothingEnabled = true; g.imageSmoothingQuality = 'high';
        g.drawImage(src, ox, oy, cw, ch, 0, 0, w, h);
        src = t; ox = oy = 0; cw = w; ch = h;
    }
    ctx.drawImage(src, ox, oy, cw, ch, dx, dy, dw, dh);
}
function viewerSampleFallback(image, w, h) {
    const c = document.createElement('canvas');
    c.width = w;
    c.height = h;
    const g = c.getContext('2d');
    if (!g) { c.width = c.height = 1; return null; }
    g.imageSmoothingEnabled = true;
    g.imageSmoothingQuality = 'high';
    viewerDrawScaled(g, image, 0, 0, image.naturalWidth, image.naturalHeight, 0, 0, w, h);
    return c;
}

// Scale-aware Linear-Light Lanczos3 low-pass filter (CPU fallback).
// Converts sRGB -> Linear Light (IEC 61966-2-1), premultiplies alpha, keeps
// negative lobes across passes, safely un-premultiplies, and converts back.
function viewerLanczosResize(pixels, sw, sh, dw, dh) {
    let srgbToLin = viewerLanczosResize._srgbToLin;
    let linToSrgb = viewerLanczosResize._linToSrgb;
    if (!srgbToLin) {
        srgbToLin = new Float32Array(256);
        for (let i = 0; i < 256; i++) {
            const c = i / 255;
            srgbToLin[i] = c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
        }
        linToSrgb = new Uint8ClampedArray(4096);
        for (let i = 0; i < 4096; i++) {
            const c = i / 4095;
            const s = c <= 0.0031308 ? 12.92 * c : 1.055 * Math.pow(c, 1 / 2.4) - 0.055;
            linToSrgb[i] = Math.round(s * 255);
        }
        viewerLanczosResize._srgbToLin = srgbToLin;
        viewerLanczosResize._linToSrgb = linToSrgb;
    }
    // Flat tap tables (firsts/offsets/weights) instead of per-output
    // objects: the inner loops below run tens of millions of iterations
    // and object destructuring per pixel was measurable.
    function taps(sourceSize, targetSize) {
        const ratio = sourceSize / targetSize;
        const scale = Math.max(1, ratio), radius = 3 * scale;
        const firsts = new Int32Array(targetSize);
        const offsets = new Int32Array(targetSize + 1);
        const perTap = Math.floor(2 * radius) + 2;
        const weights = new Float32Array(targetSize * perTap);
        let used = 0;
        for (let x = 0; x < targetSize; x++) {
            const center = (x + 0.5) * ratio - 0.5;
            const first = Math.max(0, Math.ceil(center - radius));
            const last = Math.min(sourceSize - 1, Math.floor(center + radius));
            firsts[x] = first;
            offsets[x] = used;
            let sum = 0;
            for (let i = first; i <= last; i++) {
                const t = Math.abs((i - center) / scale);
                const p = Math.PI * t;
                const weight = t < 1e-8 ? 1 : t < 3 ? Math.sin(p) * Math.sin(p / 3) / (p * p / 3) : 0;
                weights[used++] = weight;
                sum += weight;
            }
            for (let i = offsets[x]; i < used; i++) weights[i] /= sum;
        }
        offsets[targetSize] = used;
        return { firsts, offsets, weights };
    }
    // Opaque sources (the common case) skip every alpha multiply/divide:
    // premultiply is identity and un-premultiply divides by 1.
    let opaque = true;
    for (let i = 3; i < pixels.length; i += 4) {
        if (pixels[i] !== 255) { opaque = false; break; }
    }
    const horizontal = new Map();
    const freeRows = [];
    const xTaps = taps(sw, dw), yTaps = taps(sh, dh);
    function horizontalRow(y) {
        const hit = horizontal.get(y);
        if (hit) return hit;
        const row = freeRows.pop() || new Float32Array(dw * 4);
        const rowBase = y * sw * 4;
        const { firsts, offsets, weights } = xTaps;
        for (let x = 0; x < dw; x++) {
            const start = offsets[x], end = offsets[x + 1];
            let i = rowBase + firsts[x] * 4;
            let r = 0, g = 0, b = 0, alpha = 0;
            if (opaque) {
                for (let j = start; j < end; j++, i += 4) {
                    const weight = weights[j];
                    r += srgbToLin[pixels[i]] * weight;
                    g += srgbToLin[pixels[i + 1]] * weight;
                    b += srgbToLin[pixels[i + 2]] * weight;
                }
            } else {
                for (let j = start; j < end; j++, i += 4) {
                    const weight = weights[j], opacity = pixels[i + 3] / 255;
                    const ow = opacity * weight;
                    r += srgbToLin[pixels[i]] * ow;
                    g += srgbToLin[pixels[i + 1]] * ow;
                    b += srgbToLin[pixels[i + 2]] * ow;
                    alpha += opacity * weight;
                }
            }
            const o = x * 4;
            row[o] = r; row[o + 1] = g;
            row[o + 2] = b; row[o + 3] = alpha;
        }
        horizontal.set(y, row);
        return row;
    }
    const out = new Uint8ClampedArray(dw * dh * 4);
    const acc = new Float32Array(dw * 4);
    for (let y = 0; y < dh; y++) {
        const first = yTaps.firsts[y];
        const start = yTaps.offsets[y], end = yTaps.offsets[y + 1];
        for (const [sourceY, row] of horizontal) {
            if (sourceY < first) { horizontal.delete(sourceY); freeRows.push(row); }
        }
        const outBase = y * dw * 4;
        if (opaque) {
            // Tap-by-tap over the whole row: sequential access, 3 channels.
            // (Measured faster than per-pixel striding for opaque; the
            // alpha path below measured faster per-pixel in registers,
            // so each keeps its winning shape. Summation order per pixel
            // is taps-ascending in both.)
            acc.fill(0);
            for (let j = start; j < end; j++) {
                const weight = yTaps.weights[j];
                const row = horizontalRow(first + j - start);
                for (let i = 0; i < acc.length; i += 4) {
                    acc[i] += row[i] * weight;
                    acc[i + 1] += row[i + 1] * weight;
                    acc[i + 2] += row[i + 2] * weight;
                }
            }
            for (let x = 0; x < dw; x++) {
                const i = x * 4, o = outBase + i;
                let lr = acc[i]; if (lr < 0) lr = 0; else if (lr > 1) lr = 1;
                let lg = acc[i + 1]; if (lg < 0) lg = 0; else if (lg > 1) lg = 1;
                let lb = acc[i + 2]; if (lb < 0) lb = 0; else if (lb > 1) lb = 1;
                out[o] = linToSrgb[Math.round(lr * 4095)];
                out[o + 1] = linToSrgb[Math.round(lg * 4095)];
                out[o + 2] = linToSrgb[Math.round(lb * 4095)];
                out[o + 3] = 255;
            }
        } else {
            const rows = [];
            for (let j = start; j < end; j++) rows.push(horizontalRow(first + j - start));
            for (let x = 0; x < dw; x++) {
                const i = x * 4;
                let r = 0, g = 0, b = 0, alpha = 0;
                for (let j = start; j < end; j++) {
                    const weight = yTaps.weights[j], row = rows[j - start];
                    r += row[i] * weight;
                    g += row[i + 1] * weight;
                    b += row[i + 2] * weight;
                    alpha += row[i + 3] * weight;
                }
                const o = outBase + i;
                const a = alpha < 0 ? 0 : (alpha > 1 ? 1 : alpha);
                if (a > 1e-5) {
                    const inv = 1 / a;
                    let lr = r * inv; if (lr < 0) lr = 0; else if (lr > 1) lr = 1;
                    let lg = g * inv; if (lg < 0) lg = 0; else if (lg > 1) lg = 1;
                    let lb = b * inv; if (lb < 0) lb = 0; else if (lb > 1) lb = 1;
                    out[o] = linToSrgb[Math.round(lr * 4095)];
                    out[o + 1] = linToSrgb[Math.round(lg * 4095)];
                    out[o + 2] = linToSrgb[Math.round(lb * 4095)];
                    out[o + 3] = Math.round(a * 255);
                }
            }
        }
    }
    return out;
}
let viewerFitRaster = null;
// Zoom changes the raster size, so a wheel gesture would start (and cancel)
// a full-image extraction per tick. Start one only after the zoom settles;
// the browser draw covers the gesture itself.
let viewerRasterKey = '';
let viewerRasterSettle = 0;
let _viewerLanczosWorker = null;
let _viewerLanczosWorkerUrl = null;
let _viewerLanczosJobId = 0;
let _viewerLanczosWorkerBlocked = false;
let _viewerLanczosWorkerBusy = 0; // jobId in flight; a queued stale job delays the current image
function terminateViewerLanczosWorker() {
    _viewerLanczosJobId++;
    _viewerLanczosWorkerBusy = 0;
    if (_viewerLanczosWorker) {
        try { _viewerLanczosWorker.terminate(); } catch (e) {}
        _viewerLanczosWorker = null;
    }
    if (_viewerLanczosWorkerUrl) {
        try { URL.revokeObjectURL(_viewerLanczosWorkerUrl); } catch (e) {}
        _viewerLanczosWorkerUrl = null;
    }
}
function ensureViewerLanczosWorker() {
    if (_viewerLanczosWorkerBlocked || typeof Worker !== 'function') return null;
    if (_viewerLanczosWorker) return _viewerLanczosWorker;
    const body = viewerLanczosResize.toString() + '\n' + viewerApplyUnsharp.toString() +
        '\nonmessage = function(e) {' +
        'const d=e.data; let p=viewerLanczosResize(new Uint8ClampedArray(d.pixels),d.sw,d.sh,d.dw,d.dh);' +
        'if (d.sharpen) p=viewerApplyUnsharp(p,d.dw,d.dh);' +
        'postMessage({jobId:d.jobId, pixels:p.buffer},[p.buffer]); };';
    let url;
    try {
        url = URL.createObjectURL(new Blob([body], { type: 'text/javascript' }));
        _viewerLanczosWorker = new Worker(url);
        _viewerLanczosWorkerUrl = url;
        return _viewerLanczosWorker;
    } catch (error) {
        if (url) URL.revokeObjectURL(url);
        _viewerLanczosWorkerBlocked = true;
        return null;
    }
}
function clearViewerFitRaster(keepKey) {
    _viewerLanczosJobId++;
    // a stale key from a previous image skipped the settle debounce on
    // reopen; prepare passes keepKey (it clears mid-paint, key must stay)
    if (!keepKey) { viewerRasterKey = ''; clearTimeout(viewerRasterSettle); viewerRasterSettle = 0; }
    if (viewerFitRaster && viewerFitRaster.canvas) viewerFitRaster.canvas.width = viewerFitRaster.canvas.height = 1;
    viewerFitRaster = null;
    if (window.viewerGpuLanczosTiled) window.viewerGpuLanczosTiled.release();
}
function viewerPrepareFitRaster(image, width, height, sharpen) {
    const generation = viewerResource.generation;
    if (viewerFitRaster && viewerFitRaster.image === image &&
        viewerFitRaster.width === width && viewerFitRaster.height === height &&
        viewerFitRaster.sharpen === !!sharpen &&
        viewerFitRaster.generation === generation) return viewerFitRaster.canvas;
    clearViewerFitRaster(true);
    const jobId = ++_viewerLanczosJobId;
    const job = { image, width, height, sharpen: !!sharpen, generation, jobId, canvas: null, failed: false };
    viewerFitRaster = job;
    const sw = image.naturalWidth, sh = image.naturalHeight;
    // Native extraction allocates a full-size canvas + pixel copy (256 MiB
    // at 64 MP, unbounded before). Past the GPU path's pixel budget, fail
    // the job so paint falls through to the stepped browser draw instead
    // of OOMing the tab; the cached failed job stops repeat attempts.
    if (!(sw > 0) || !(sh > 0) || sw > 32767 || sh > 32767 || sw * sh > 64 * 1024 * 1024 || width * height > 32 * 1024 * 1024) {
        job.failed = true;
        console.warn('Viewer fit raster skipped: native image too large', sw, sh);
        return null;
    }
    const finish = pixels => {
        if (viewerFitRaster !== job || viewerResource.generation !== generation) return;
        const c = document.createElement('canvas');
        c.width = width; c.height = height;
        const g = c.getContext('2d');
        if (!g) { c.width = c.height = 1; throw new Error('Viewer fit canvas unavailable'); }
        const data = g.createImageData(width, height);
        data.data.set(pixels);
        g.putImageData(data, 0, 0);
        job.canvas = c;
        paintViewer();
    };
    const fail = error => {
        if (viewerFitRaster !== job || viewerResource.generation !== generation) return;
        job.failed = true;
        console.warn('Viewer fit raster failed; using regular draw', error);
        scheduleViewerPaint();
    };
    try {
        // Extract native pixels with a 1:1 draw, never a browser resize.
        const input = document.createElement('canvas');
        input.width = sw; input.height = sh;
        const g = input.getContext('2d', { willReadFrequently: true });
        g.drawImage(image, 0, 0);
        const pixels = g.getImageData(0, 0, sw, sh).data;
        input.width = input.height = 1;
        // A worker runs queued messages in order: posting behind a stale
        // job makes the current image wait for a resize nobody will see.
        // Kill and recreate instead so only the newest job ever runs.
        if (_viewerLanczosWorker && _viewerLanczosWorkerBusy) terminateViewerLanczosWorker();
        const worker = ensureViewerLanczosWorker();
        if (worker) {
            _viewerLanczosWorkerBusy = jobId;
            worker.onmessage = e => {
                if (!e.data || e.data.jobId !== jobId) return;
                _viewerLanczosWorkerBusy = 0;
                try { finish(new Uint8ClampedArray(e.data.pixels)); }
                catch (error) { fail(error); }
            };
            worker.onerror = () => {
                // Async worker failure (blocked blob worker, load race): tear down
                // the broken worker and fall back to main-thread linear Lanczos3.
                terminateViewerLanczosWorker();
                _viewerLanczosWorkerBlocked = true;
                if (viewerFitRaster !== job || viewerResource.generation !== generation) return;
                setTimeout(() => {
                    if (viewerFitRaster !== job || viewerResource.generation !== generation) return;
                    try {
                        const c = document.createElement('canvas');
                        c.width = sw; c.height = sh;
                        const g2 = c.getContext('2d', { willReadFrequently: true });
                        g2.drawImage(image, 0, 0);
                        const px = g2.getImageData(0, 0, sw, sh).data;
                        c.width = c.height = 1;
                        finish(sharpen ? viewerApplyUnsharp(viewerLanczosResize(px, sw, sh, width, height), width, height) : viewerLanczosResize(px, sw, sh, width, height));
                    } catch (fallbackError) { fail(fallbackError); }
                }, 0);
            };
            worker.postMessage({ jobId, pixels: pixels.buffer, sw, sh, dw: width, dh: height, sharpen: !!sharpen }, [pixels.buffer]);
        } else {
            // Engines without blob workers still get Linear-Light Lanczos3 outside paint.
            setTimeout(() => {
                if (viewerFitRaster !== job || viewerResource.generation !== generation) return;
                try { const p = viewerLanczosResize(pixels, sw, sh, width, height); finish(sharpen ? viewerApplyUnsharp(p, width, height) : p); }
                catch (error) { fail(error); }
            }, 0);
        }
    } catch (error) { fail(error); }
    return null;
}
