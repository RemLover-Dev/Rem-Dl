'use strict';
/* jSquash WASM decoders, lazy-loaded per format ONLY as a support
 * fallback when the browser cannot decode JXL/AVIF natively. Never
 * replaces the server full-depth float path. Modules load from the
 * app's own vendor dir when present; absence is a clean no-op.
 * CSP: worker-src/script-src 'self' + wasm-unsafe-eval required for
 * WASM instantiation — see README; without it this stays disabled. */
const _jsquashLoaded = {};
async function jsquashDecode(format, arrayBuffer) {
    if (!['jxl', 'avif'].includes(format)) return null;
    try {
        if (!_jsquashLoaded[format]) {
            _jsquashLoaded[format] = import(
                '/vendor/jsquash/' + format + '/decode.js');
        }
        const mod = await _jsquashLoaded[format];
        const imageData = await mod.default(arrayBuffer);
        const canvas = document.createElement('canvas');
        canvas.width = imageData.width;
        canvas.height = imageData.height;
        canvas.getContext('2d').putImageData(imageData, 0, 0);
        return canvas;
    } catch (e) {
        return null;
    }
}
