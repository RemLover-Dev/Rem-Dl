"""Optional native engines: pyvips (libvips), imagecodecs, psd-tools
and rawpy (PSD/RAW, core/psd_raw.py).

Both are strictly optional — every entry point returns None/False when
the package or its native library is absent, and callers fall back to
the existing ffmpeg/Pillow paths. Install with
``pip install -r requirements-optional.txt``; pyvips additionally needs
the libvips shared library (Windows: libvips binaries on PATH, see
README). License notes live in NOTICE.md (pyvips MIT, libvips LGPL
dynamic-linked, imagecodecs BSD-3 with bundled codec notices).
"""
import os

_vips = None
_vips_tried = False
_codecs = None
_codecs_tried = False


def vips():
    """The pyvips module, or None when unavailable."""
    global _vips, _vips_tried
    if not _vips_tried:
        _vips_tried = True
        try:
            import pyvips
            # Force the native library load now: importing pyvips can
            # succeed while libvips itself is missing.
            pyvips.version(0)
            _vips = pyvips
        except Exception:
            _vips = None
    return _vips


def codecs():
    """The imagecodecs module, or None when unavailable."""
    global _codecs, _codecs_tried
    if not _codecs_tried:
        _codecs_tried = True
        try:
            import imagecodecs
            _codecs = imagecodecs
        except Exception:
            _codecs = None
    return _codecs


def _module_version(name):
    try:
        mod = __import__(name)
        return getattr(mod, "__version__", "installed")
    except Exception:
        return None


def availability():
    """{engine: version-or-None} for Settings/diagnostics."""
    out = {"pyvips": None, "imagecodecs": None,
           "psd_tools": _module_version("psd_tools"),
           "rawpy": _module_version("rawpy")}
    v = vips()
    if v is not None:
        out["pyvips"] = ".".join(str(v.version(i)) for i in range(3))
    c = codecs()
    if c is not None:
        out["imagecodecs"] = getattr(c, "__version__", "installed")
    return out


def vips_thumbnail(src, out, px):
    """Streaming shrink-on-load thumbnail via libvips.

    Returns (ext, mime) or None. Thumbnails are sRGB 8-bit by design;
    libvips ICC-transforms wide sources instead of clipping channels.
    """
    v = vips()
    if v is None:
        return None
    try:
        img = v.Image.thumbnail(src, px, height=px, size="down")
        if img.hasalpha():
            if img.interpretation != "srgb":
                img = img.icc_transform("srgb")
            img.write_to_file(out, compression=6)
            return ".png", "image/png"
        if img.interpretation != "srgb":
            img = img.icc_transform("srgb")
        if img.bands > 3:
            img = img[:3]
        img.write_to_file(out, Q=82)
        return ".jpg", "image/jpeg"
    except Exception:
        return None


def vips_display_copy(src, out_base, long_edge):
    """Fit-size display copy via libvips, or None.

    Wide/deep sources keep depth: 16-bit PNG with the source profile
    preserved by libvips; plain sRGB takes the JPEG path, matching the
    Pillow worker's contract. Returns (ext, wide, deep).
    """
    v = vips()
    if v is None:
        return None
    try:
        probe = v.Image.new_from_file(src, access="sequential")
        wide = probe.interpretation not in ("srgb", "b-w")
        deep = probe.format not in ("uchar", "char")
        img = v.Image.thumbnail(src, long_edge, height=long_edge,
                                size="down")
        if wide or deep or img.hasalpha():
            img.write_to_file(out_base + ".png", compression=3)
            return ".png", bool(wide), bool(deep)
        img.write_to_file(out_base + ".jpg", Q=93, subsample_mode="off")
        return ".jpg", False, False
    except Exception:
        return None


# Linear BT.709 -> linear Display-P3 (both D65).
_709_TO_P3 = ((0.8224621, 0.1775380, 0.0),
              (0.0331942, 0.9668058, 0.0),
              (0.0170826, 0.0723974, 0.9105200))


def _linear_rgba_to_p3_f16(arr):
    """numpy linear RGBA float array -> (w, h, G,B,R,A float16 bytes).

    Sign-preserving P3-TRC encode: HDR values >1 and out-of-gamut
    negatives survive, matching the ffmpeg/worker pixel buffers.
    """
    import numpy as np
    a = np.asarray(arr, dtype=np.float32)
    if a.ndim != 3 or a.shape[2] < 3:
        return None
    h, w = a.shape[:2]
    rgb = a[:, :, :3]
    m = np.array(_709_TO_P3, dtype=np.float32)
    p3 = rgb @ m.T
    sign = np.sign(p3)
    mag = np.abs(p3)
    enc = sign * np.where(mag <= 0.0031308, mag * 12.92,
                          1.055 * np.power(mag, 1 / 2.4) - 0.055)
    alpha = a[:, :, 3] if a.shape[2] > 3 else np.ones((h, w), np.float32)
    planes = [enc[:, :, 1], enc[:, :, 2], enc[:, :, 0],
              np.clip(alpha, 0, 1)]
    return w, h, b"".join(p.astype("<f2").tobytes() for p in planes)


def codecs_pixel_buffer(src, long_edge=0):
    """Deep/HDR decode via imagecodecs at native depth.

    Covers Ultra HDR gain-map JPEG (libultrahdr bundled in the wheel —
    no separate native dep), EXR, HEIF/HEIC. Returns
    (w, h, format, hdr, payload_bytes) or None.
    """
    c = codecs()
    if c is None:
        return None
    try:
        with open(src, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    ext = os.path.splitext(src)[1].lower()
    arr = None
    hdr = False
    try:
        if ext in (".jpg", ".jpeg") and c.ultrahdr_check(data):
            # float16 linear RGBA, SDR white = 1, highlights above.
            arr = c.ultrahdr_decode(data)
            hdr = True
        elif ext == ".exr":
            arr = c.exr_decode(data)
            hdr = True
        elif ext in (".heic", ".heif"):
            arr = c.heif_decode(data)
        else:
            return None
    except Exception:
        return None
    if arr is None:
        return None
    import numpy as np
    a = np.asarray(arr)
    if a.dtype == np.uint16:
        a = a.astype(np.float32) / 65535.0
    elif a.dtype == np.uint8:
        a = a.astype(np.float32) / 255.0
    elif a.dtype == np.float16:
        a = a.astype(np.float32)
    if a.ndim == 3 and a.shape[2] == 3:
        a = np.dstack([a, np.ones(a.shape[:2], np.float32)])
    if long_edge and max(a.shape[:2]) > long_edge:
        step = int(np.ceil(max(a.shape[:2]) / long_edge))
        a = a[::step, ::step]
    if not hdr:
        hdr = bool(a[:, :, :3].max() > 1.0)
    out = _linear_rgba_to_p3_f16(a)
    if out is None:
        return None
    w, h, payload = out
    return w, h, "p3-f16", hdr, payload
