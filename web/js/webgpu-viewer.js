'use strict';
/* WebGPU HDR present path: rgba16float canvas, Display-P3,
 * toneMapping extended where the browser grants it. Feature-detected;
 * any failure falls back to the WebGL2/float16-2D pipeline untouched.
 * Values >1.0 are preserved through the texture upload (no clamp). */
let _webgpuProbe = null;
async function probeWebGpuHdr() {
    if (_webgpuProbe) return _webgpuProbe;
    _webgpuProbe = (async () => {
        try {
            if (!navigator.gpu) return { available: false, reason: 'no navigator.gpu' };
            const adapter = await navigator.gpu.requestAdapter();
            if (!adapter) return { available: false, reason: 'no adapter' };
            const device = await adapter.requestDevice();
            const canvas = document.createElement('canvas');
            const ctx = canvas.getContext('webgpu');
            if (!ctx) return { available: false, reason: 'no webgpu context' };
            ctx.configure({
                device, format: 'rgba16float',
                colorSpace: 'display-p3',
                toneMapping: { mode: 'extended' },
                alphaMode: 'opaque',
            });
            const granted = !!(ctx.getConfiguration &&
                ctx.getConfiguration().toneMapping &&
                ctx.getConfiguration().toneMapping.mode === 'extended');
            return { available: true, extended: granted, device };
        } catch (e) {
            return { available: false, reason: String(e && e.message || e) };
        }
    })();
    return _webgpuProbe;
}
async function webgpuStatusText() {
    const p = await probeWebGpuHdr();
    if (!p.available) return 'WebGPU HDR: unavailable (' + p.reason + '), using float16 2D/WebGL2.';
    return 'WebGPU HDR: rgba16float Display-P3' +
        (p.extended ? ', extended tone mapping granted.' : ', extended not granted here.');
}
