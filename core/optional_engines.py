# Codec registry/decline semantics adapted/ported from ImageGlass
# (commit 14efc11), source/ImageGlass.Lib/Common/Photoing/Codecs/
# Registry/CodecRegistry.cs + CodecDeclinedException.cs +
# CodecEncodePipeline.cs. https://github.com/d2phap/ImageGlass
# Copyright (C) 2010-2027 DUONG DIEU PHAP
# Copyright (C) 2026 Hanekawa and Lord AM (RemLover-Dev) (modifications)
# GPL-3.0-only. SPDX-License-Identifier: GPL-3.0-only
# Modifications: ported from C# to Python, 2026-12-31; registry covers
# the optional-engine decode chain (plugin/native ABI not ported).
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

class CodecDeclined(Exception):
    """A codec refusing a file, so the registry tries the next one;
    never a corrupt file or I/O error (ImageGlass
    CodecDeclinedException). Declining is how "not my format" stays
    distinct from "my format, but broken" — the old chain returned
    None for both, so a corrupt EXR and a plain JPEG looked alike."""


class CodecRegistry:
    """Deterministic codec selection (ImageGlass CodecRegistry):
    descending priority, ties to earlier registration (built-ins
    register first, so a later codec must outrank to override).
    decode() tries each claiming codec in order; CodecDeclined moves
    to the next, a genuine failure propagates, and when every codec
    declines the last decline is re-raised. A fallback codec (the
    content-sniffing last resort) is tried after all claimants."""

    def __init__(self):
        self._codecs = []  # (codec_id, priority, seq, extensions, fn)
        self._seq = 0
        self._fallback = None

    def register(self, codec_id, extensions, fn, priority=0,
                 fallback=False):
        entry = (codec_id, priority, self._seq,
                 tuple(e.lower() for e in extensions), fn)
        self._seq += 1
        if fallback:
            self._fallback = entry
        else:
            self._codecs.append(entry)
        return codec_id

    def unregister(self, codec_id):
        before = len(self._codecs)
        self._codecs = [c for c in self._codecs if c[0] != codec_id]
        if self._fallback and self._fallback[0] == codec_id:
            self._fallback = None
            return True
        return len(self._codecs) != before

    def _ordered(self, ext):
        claiming = [c for c in self._codecs if ext in c[3]]
        claiming.sort(key=lambda c: (-c[1], c[2]))
        if self._fallback is not None:
            claiming.append(self._fallback)
        return claiming

    def select(self, ext):
        """Codec ids that would be tried for `ext`, in order."""
        return [c[0] for c in self._ordered(ext.lower())]

    def info(self):
        """Diagnostics snapshot (ImageGlass CodecInfo)."""
        entries = sorted(self._codecs, key=lambda c: (-c[1], c[2]))
        if self._fallback is not None:
            entries.append(self._fallback)
        return [{"id": c[0], "priority": c[1],
                 "extensions": list(c[3]),
                 "fallback": c is self._fallback} for c in entries]

    def decode(self, ext, *args, **kwargs):
        last_decline = None
        for codec_id, _prio, _seq, _exts, fn in self._ordered(ext.lower()):
            try:
                return fn(*args, **kwargs)
            except CodecDeclined as e:
                last_decline = e
        if last_decline is not None:
            raise last_decline
        raise CodecDeclined(f"no codec claims {ext!r}")


_vips = None
_vips_tried = False
_codecs = None
_codecs_tried = False
last_decode_error = None  # genuine failure vs decline (registry)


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
        if img.interpretation != "srgb":
            img = img.icc_transform("srgb")
        if img.hasalpha():
            payload, ext, mime = (img.write_to_buffer(".png", compression=1),
                                  ".png", "image/png")
        else:
            if img.bands > 3:
                img = img[:3]
            payload, ext, mime = (img.write_to_buffer(".jpg", Q=82),
                                  ".jpg", "image/jpeg")
        with open(out, "wb") as fh:
            fh.write(payload)
        return ext, mime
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
            img.write_to_file(out_base + ".png", compression=1)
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


def _decoded_to_rgba_f32(arr):
    """Decoded array -> float32 RGBA (linear), or None if unsupported.

    2-D/1-channel = gray, 2-channel = gray+alpha, 3 = RGB, 4 = RGBA
    (shape alone cannot distinguish CMYK; current decoders never
    return it). Grayscale EXR/HEIF previously crashed or declined
    (Rem cycle 73r); uint32 was left unscaled, signed/>4-channel
    arrays silently produced garbage — all decline or scale now.
    """
    import numpy as np
    a = np.asarray(arr)
    if a.ndim not in (2, 3) or a.size == 0:
        return None
    if a.ndim == 3 and a.shape[2] not in (1, 2, 3, 4):
        return None
    if a.dtype == bool:
        a = a.astype(np.float32)
    elif a.dtype in (np.uint8, np.uint16, np.uint32):
        a = (a.astype(np.float64) / np.iinfo(a.dtype).max).astype(np.float32)
    elif a.dtype.kind == "f":
        a = a.astype(np.float32)
    else:
        return None
    h, w = a.shape[:2]
    out = np.empty((h, w, 4), np.float32)
    if a.ndim == 2 or a.shape[2] == 1:
        out[:, :, :3] = a.reshape(h, w, 1)
        out[:, :, 3] = 1.0
    elif a.shape[2] == 2:
        out[:, :, :3] = a[:, :, 0:1]
        out[:, :, 3] = a[:, :, 1]
    elif a.shape[2] == 3:
        out[:, :, :3] = a
        out[:, :, 3] = 1.0
    else:
        out[:] = a
    return out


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
        if os.path.getsize(src) > 512 * 1024 * 1024:
            return None
        with open(src, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    ext = os.path.splitext(src)[1].lower()
    # Registry chain (ImageGlass CodecRegistry): each engine declines
    # what is not its format; a genuine decode failure is recorded in
    # last_decode_error instead of looking like a plain decline, then
    # the caller still falls back to ffmpeg/Pillow as before.
    def _ultrahdr(data):
        if not c.ultrahdr_check(data):
            raise CodecDeclined("not an Ultra HDR gain-map JPEG")
        # float16 linear RGBA, SDR white = 1, highlights above.
        return c.ultrahdr_decode(data), True

    def _exr(data):
        return c.exr_decode(data), True

    def _heif(data):
        return c.heif_decode(data), False

    registry = CodecRegistry()
    registry.register("ultrahdr", (".jpg", ".jpeg"), _ultrahdr, priority=10)
    registry.register("exr", (".exr",), _exr, priority=10)
    registry.register("heif", (".heic", ".heif"), _heif, priority=10)
    global last_decode_error
    try:
        arr, hdr = registry.decode(ext, data)
        last_decode_error = None
    except CodecDeclined:
        return None
    except Exception as e:
        last_decode_error = f"{type(e).__name__}: {e}"
        return None
    if arr is None:
        return None
    try:
        if arr.shape[0] * arr.shape[1] > 160_000_000:
            return None  # pixel cap before float32 expansion
    except Exception:
        return None
    a = _decoded_to_rgba_f32(arr)
    if a is None:
        return None
    import numpy as np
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
