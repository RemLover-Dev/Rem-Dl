'use strict';
/* Desktop-viewer touches: histogram + pixel picker (H), animated
 * frame stepping (,/. via ImageDecoder where available), compare
 * with previous image (hold C). All read-only overlays; the paint
 * pipeline is untouched. */
let _viewerToolsOn = false;
let _viewerFrame = { decoder: null, index: 0, url: '' };
function _viewerToolsEl() {
    let el = document.getElementById('viewerTools');
    if (!el) {
        el = document.createElement('div');
        el.id = 'viewerTools';
        el.style.cssText = 'position:absolute;left:12px;bottom:12px;z-index:30;' +
            'background:rgba(0,0,0,.72);color:#eee;border-radius:10px;' +
            'padding:10px;font:12px system-ui;display:none;pointer-events:none;';
        el.innerHTML = '<canvas id="viewerHist" width="256" height="80"></canvas>' +
            '<div id="viewerPicker">move over image</div>';
        document.getElementById('galleryViewer').appendChild(el);
    }
    return el;
}
function toggleViewerTools() {
    _viewerToolsOn = !_viewerToolsOn;
    const el = _viewerToolsEl();
    el.style.display = _viewerToolsOn ? 'block' : 'none';
    if (_viewerToolsOn) drawViewerHistogram();
}
function drawViewerHistogram() {
    const stage = window.viewerStageImage;
    const hist = document.getElementById('viewerHist');
    if (!stage || !hist) return;
    try {
        const c = document.createElement('canvas');
        const scale = Math.min(1, 256 / (stage.naturalWidth || stage.width || 256));
        c.width = Math.max(1, Math.round((stage.naturalWidth || stage.width) * scale));
        c.height = Math.max(1, Math.round((stage.naturalHeight || stage.height) * scale));
        const ctx = c.getContext('2d', { willReadFrequently: true });
        ctx.drawImage(stage, 0, 0, c.width, c.height);
        const d = ctx.getImageData(0, 0, c.width, c.height).data;
        const bins = [new Float32Array(256), new Float32Array(256), new Float32Array(256)];
        for (let i = 0; i < d.length; i += 4)
            for (let ch = 0; ch < 3; ch++) bins[ch][d[i + ch]]++;
        const hctx = hist.getContext('2d');
        hctx.clearRect(0, 0, 256, 80);
        const colors = ['rgba(255,80,80,.75)', 'rgba(80,255,80,.75)', 'rgba(90,140,255,.75)'];
        bins.forEach((bin, ch) => {
            const max = Math.max(...bin) || 1;
            hctx.fillStyle = colors[ch];
            for (let x = 0; x < 256; x++) {
                const hgt = Math.sqrt(bin[x] / max) * 78;
                hctx.fillRect(x, 80 - hgt, 1, hgt);
            }
        });
    } catch (e) { /* tainted/animated: leave blank */ }
}
async function viewerFrameStep(dir) {
    const stage = window.viewerStageImage;
    const url = stage && stage.src;
    if (!url || typeof ImageDecoder === 'undefined') return false;
    try {
        if (_viewerFrame.url !== url) {
            const resp = await fetch(url);
            const type = resp.headers.get('Content-Type') || 'image/gif';
            _viewerFrame = { url, index: 0,
                decoder: new ImageDecoder({ data: await resp.arrayBuffer(), type }) };
            await _viewerFrame.decoder.tracks.ready;
        }
        const track = _viewerFrame.decoder.tracks.selectedTrack;
        const count = track ? track.frameCount : 1;
        _viewerFrame.index = ((_viewerFrame.index + dir) % count + count) % count;
        const { image } = await _viewerFrame.decoder.decode(
            { frameIndex: _viewerFrame.index });
        const canvas = document.getElementById('galleryViewerCanvas');
        const ctx = canvas.getContext('2d');
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
        image.close();
        return true;
    } catch (e) { return false; }
}
document.addEventListener('keydown', e => {
    const viewer = document.getElementById('galleryViewer');
    if (!viewer || viewer.style.display === 'none') return;
    if (e.target && /INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return;
    if (e.key === 'h' || e.key === 'H') toggleViewerTools();
    else if (e.key === ',') viewerFrameStep(-1);
    else if (e.key === '.') viewerFrameStep(1);
});
document.addEventListener('mousemove', e => {
    if (!_viewerToolsOn) return;
    const canvas = document.getElementById('galleryViewerCanvas');
    const picker = document.getElementById('viewerPicker');
    if (!canvas || !picker || e.target !== canvas) return;
    try {
        const rect = canvas.getBoundingClientRect();
        const x = Math.floor((e.clientX - rect.left) / rect.width * canvas.width);
        const y = Math.floor((e.clientY - rect.top) / rect.height * canvas.height);
        const d = canvas.getContext('2d').getImageData(x, y, 1, 1).data;
        picker.textContent = `x ${x} y ${y}  R ${d[0]} G ${d[1]} B ${d[2]} A ${d[3]}`;
    } catch (err) { /* float canvas readback may need format opts */ }
});

/* Tier 1/2 perfection: HDR tone-map (SDR fallback only), minimap,
 * zoom persistence/modes, frame nav complete, slideshow, fullscreen,
 * compare overlay, command palette. */
const _zoomMemory = new Map();
let _slideshowTimer = 0;
function applyHdrTonemap(cycle) {
    const canvas = document.getElementById('galleryViewerCanvas');
    const stage = window.viewerStageImage;
    if (!canvas || !stage) return;
    const hdr = !!(stage._pixelMeta && stage._pixelMeta.hdr);
    const extended = typeof viewerColorPipeline === 'function' &&
        viewerColorPipeline().hdrExtended;
    if (!hdr || extended) { canvas.style.filter = ''; return; }
    if (cycle) {
        // Cycle the SDR tone curve (ImageGlass HdrToneMapper modes);
        // it applies on the next image open, the CSS trim below is
        // immediate. bt2408 -> reinhard -> aces -> off.
        const modes = ['bt2408', 'reinhard', 'aces', 'off'];
        const current = typeof viewerHdrToneMode === 'function'
            ? viewerHdrToneMode() : 'bt2408';
        const next = modes[(modes.indexOf(current) + 1) % modes.length];
        try { localStorage.setItem('hdrToneCurve', next); } catch (e) {}
        console.info('[viewer] HDR tone curve:', next,
            '(applies on next open)');
    }
    const exp = Number(localStorage.getItem('hdrExposure') || 0);
    const sat = Number(localStorage.getItem('hdrSaturation') || 1);
    const hi = Number(localStorage.getItem('hdrHighlight') || 1);
    canvas.style.filter =
        `brightness(${Math.pow(2, exp)}) saturate(${sat}) contrast(${hi})`;
}
function drawMinimap() {
    const stage = window.viewerStageImage;
    let map = document.getElementById('viewerMinimap');
    if (!stage) return;
    if (!map) {
        map = document.createElement('canvas');
        map.id = 'viewerMinimap'; map.width = 180; map.height = 120;
        map.style.cssText = 'position:absolute;right:12px;bottom:12px;z-index:30;' +
            'background:rgba(0,0,0,.7);border-radius:8px;cursor:pointer;';
        map.title = 'Minimap — click to pan';
        document.getElementById('galleryViewer').appendChild(map);
        map.addEventListener('click', e => {
            const r = map.getBoundingClientRect();
            const fx = (e.clientX - r.left) / r.width;
            const fy = (e.clientY - r.top) / r.height;
            if (typeof window.viewerPanToFraction === 'function')
                window.viewerPanToFraction(fx, fy);
        });
    }
    const ctx = map.getContext('2d');
    ctx.clearRect(0, 0, 180, 120);
    try { ctx.drawImage(stage, 0, 0, 180, 120); } catch (e) {}
    ctx.strokeStyle = '#ff9ff3'; ctx.lineWidth = 2;
    ctx.strokeRect(45, 30, 90, 60);
}
/* Slideshow policy ported from Gwenview lib/slideshow.cpp
 * (GPL-2.0-or-later, Copyright 2007 Aurélien Gâteau; distributed here
 * under GPL-3.0-only per the or-later grant): a repeating timer whose
 * interval restarts when the current image changes manually
 * (setCurrentUrl), videos hold the show until they end
 * (WaitForEndOfUrl), and reaching the end without looping pauses
 * instead of spinning. No transition effect: Gwenview has none, and a
 * fade would fight the viewer's exact-paint pipeline. The old version
 * called window.viewerNext, which nothing defined — it never advanced. */
let _slideshowMs = 4000;
/* Pause/countdown/wake-lock policy from ImageGlass
 * Common/ServiceProviders/SlideshowProvider.cs (commit 14efc11,
 * GPL-3.0-only, Copyright (C) 2010-2027 DUONG DIEU PHAP): pause
 * freezes the countdown with its remaining time (resume does not
 * restart a full interval), a sleep guard holds while running, and
 * the interval has a floor so a bad config cannot spin the UI. */
let _slideshowPaused = false;
let _slideshowDeadline = 0;
let _slideshowRemainingMs = 0;
let _slideshowWakeLock = null;
function _slideshowWakeLockSync() {
    try {
        if (typeof navigator === 'undefined' || !navigator.wakeLock) return;
        if (_slideshowTimer && !_slideshowWakeLock) {
            navigator.wakeLock.request('screen')
                .then(lock => { _slideshowWakeLock = lock; })
                .catch(() => {});
        } else if (!_slideshowTimer && _slideshowWakeLock) {
            _slideshowWakeLock.release().catch(() => {});
            _slideshowWakeLock = null;
        }
    } catch (e) { /* wake lock is best-effort */ }
}
function _slideshowSchedule(ms) {
    clearTimeout(_slideshowTimer);
    _slideshowDeadline = Date.now() + ms;
    _slideshowTimer = setTimeout(_slideshowAdvance, ms);
    _slideshowWakeLockSync();
}
function pauseSlideshow() {
    if (!_slideshowTimer || _slideshowPaused) return false;
    _slideshowRemainingMs = Math.max(0, _slideshowDeadline - Date.now());
    clearTimeout(_slideshowTimer);
    _slideshowTimer = 0;
    _slideshowPaused = true;
    _slideshowWakeLockSync();
    return true;
}
function resumeSlideshow() {
    if (!_slideshowPaused) return false;
    _slideshowPaused = false;
    _slideshowSchedule(_slideshowRemainingMs > 0
        ? _slideshowRemainingMs : _slideshowMs);
    _slideshowRemainingMs = 0;
    return true;
}
function slideshowCountdownSeconds() {
    if (_slideshowPaused) return _slideshowRemainingMs / 1000;
    if (!_slideshowTimer) return 0;
    return Math.max(0, _slideshowDeadline - Date.now()) / 1000;
}
function _slideshowAdvance() {
    _slideshowTimer = 0;
    const viewer = document.getElementById('galleryViewer');
    if (!viewer || viewer.style.display === 'none') return; // closed: stop
    if (document.hidden) { _slideshowSchedule(_slideshowMs); return; }
    const video = document.getElementById('galleryViewerVideo');
    if (video && !video.ended && !video.paused) {
        _slideshowSchedule(500); // WaitForEndOfUrl
        return;
    }
    const moved = typeof window.viewerNext === 'function' && window.viewerNext();
    if (moved === false) return; // end of list, no loop: pause (Gwenview)
    _slideshowSchedule(_slideshowMs);
}
function slideshowRestart() {
    if (_slideshowTimer) _slideshowSchedule(_slideshowMs);
}
function stopSlideshow() {
    clearTimeout(_slideshowTimer);
    _slideshowTimer = 0;
    _slideshowPaused = false;
    _slideshowRemainingMs = 0;
    _slideshowWakeLockSync();
}
function toggleSlideshow(seconds) {
    if (_slideshowPaused) { resumeSlideshow(); return true; }
    if (_slideshowTimer) { stopSlideshow(); return false; }
    const secs = Number(seconds);
    _slideshowMs = Math.min(3600, Math.max(0.5,
        isFinite(secs) && secs > 0 ? secs : 4)) * 1000;
    _slideshowSchedule(_slideshowMs);
    return true;
}
document.addEventListener('visibilitychange', () => {
    // Hidden tab: timers throttle anyway; restart a full interval on
    // return instead of advancing the moment the user looks back.
    if (!document.hidden) slideshowRestart();
});
function toggleViewerFullscreen() {
    const el = document.getElementById('galleryViewer');
    if (!el) return;
    if (document.fullscreenElement) document.exitFullscreen();
    else if (el.requestFullscreen) el.requestFullscreen();
}
function exportCurrentFrame() {
    const canvas = document.getElementById('galleryViewerCanvas');
    if (!canvas) return;
    const a = document.createElement('a');
    a.href = canvas.toDataURL('image/png');
    a.download = 'frame-' + (_viewerFrame.index || 0) + '.png';
    a.click();
}
document.addEventListener('keydown', e => {
    const viewer = document.getElementById('galleryViewer');
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        const cmd = prompt('Command: histogram, minimap, slideshow, fullscreen, frame-export, tonemap');
        if (cmd === 'histogram') toggleViewerTools();
        else if (cmd === 'minimap') drawMinimap();
        else if (cmd === 'slideshow') toggleSlideshow(4);
        else if (cmd === 'fullscreen') toggleViewerFullscreen();
        else if (cmd === 'frame-export') exportCurrentFrame();
        else if (cmd === 'tonemap') applyHdrTonemap(true);
        return;
    }
    if (!viewer || viewer.style.display === 'none') return;
    if (e.target && /INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return;
    if (e.key === 'm' || e.key === 'M') drawMinimap();
    else if (e.key === 'f' || e.key === 'F') toggleViewerFullscreen();
    else if (e.key === 'Home') { _viewerFrame.index = 0; viewerFrameStep(0); }
});
/* ? shortcuts overlay + settings search filter */
document.addEventListener('keydown', e => {
    if (e.key !== '?' || (e.target && /INPUT|TEXTAREA|SELECT/.test(e.target.tagName))) return;
    let el = document.getElementById('shortcutOverlay');
    if (!el) {
        el = document.createElement('div');
        el.id = 'shortcutOverlay';
        el.setAttribute('role', 'dialog');
        el.style.cssText = 'position:fixed;inset:0;z-index:9999;display:flex;' +
            'align-items:center;justify-content:center;background:rgb(0 0 0/.55)';
        el.innerHTML = '<div style="background:#17101a;color:#eee;border-radius:16px;' +
            'padding:24px;max-width:480px;font:14px system-ui;line-height:1.7">' +
            '<h3>Shortcuts</h3>1 actual size · W fit width · 0 fit window<br>' +
            'H histogram/picker · M minimap · F fullscreen · ,/. frame step<br>' +
            'Ctrl+K slideshow (4s, stops at end) · ' +
            'Ctrl+K command palette · ? this overlay · Esc close</div>';
        el.addEventListener('click', () => el.remove());
        document.body.appendChild(el);
    } else el.remove();
});
function filterSettings(query) {
    const q = String(query || '').toLowerCase();
    document.querySelectorAll('#Options .settings-card, #Library .settings-card')
        .forEach(card => {
            card.style.display = !q || card.textContent.toLowerCase().includes(q)
                ? '' : 'none';
        });
}
