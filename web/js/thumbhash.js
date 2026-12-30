'use strict';
/* Placeholder hash decode (core/thumbhash.py format): 4x3 average-color
 * grid -> tiny canvas data URL used as card background while the real
 * thumbnail loads. No layout shift: the card box is already sized. */
const _thumbhashCache = new Map();
function thumbhashDataUrl(hash) {
    if (!hash || typeof hash !== 'string') return '';
    const hit = _thumbhashCache.get(hash);
    if (hit) return hit;
    try {
        const bin = atob(hash.replace(/-/g, '+').replace(/_/g, '/'));
        if (bin.length < 18) return '';
        const canvas = document.createElement('canvas');
        canvas.width = 4; canvas.height = 3;
        const ctx = canvas.getContext('2d');
        const img = ctx.createImageData(4, 3);
        let n = 0;
        for (let i = 0; i < 12; i++) {
            for (let c = 0; c < 3; c++) {
                const byte = bin.charCodeAt(n >> 1);
                const nib = (n % 2 === 0) ? byte >> 4 : byte & 15;
                img.data[i * 4 + c] = (nib << 4) | nib;
                n++;
            }
            img.data[i * 4 + 3] = 255;
        }
        ctx.putImageData(img, 0, 0);
        const url = canvas.toDataURL();
        if (_thumbhashCache.size > 512) _thumbhashCache.clear();
        _thumbhashCache.set(hash, url);
        return url;
    } catch (e) { return ''; }
}
