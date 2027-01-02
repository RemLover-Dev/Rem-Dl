"""Display color pipeline: wide-gamut (Display-P3) + deep-bit-depth copies.

The viewer canvas runs in Display-P3/float16 where the browser supports
it, so display copies must not be flattened to sRGB/8-bit upstream:
wide-gamut sources are converted to Display-P3 with the profile
embedded, sRGB sources stay sRGB, and >8-bit sources keep their depth
where the container supports it (16-bit PNG). Thumbnails stay sRGB
8-bit on purpose — gallery tiles are small and numerous.

No third-party profile files: the Display-P3 ICC profile is built
deterministically here (matrix + sRGB transfer curve, D50 PCS) and
validated by tests against known sRGB<->P3 conversions.
"""
import io
import struct

# Display-P3 primaries / D65 white (CIE xy).
_P3_PRIMARIES = ((0.680, 0.320), (0.265, 0.690), (0.150, 0.060))
_D65 = (0.3127, 0.3290)
# sRGB primaries, for gamut-area comparison.
_SRGB_PRIMARIES = ((0.640, 0.330), (0.300, 0.600), (0.150, 0.060))

_p3_icc_cache = None


def _s15f16(value):
    return struct.pack(">i", round(value * 65536))


def _xyz_tag(xyz):
    return b"XYZ " + b"\0" * 4 + b"".join(_s15f16(v) for v in xyz)


def _srgb_trc_tag():
    # Parametric curve type 3 (the sRGB piecewise TRC; Display-P3 uses
    # the same transfer curve, only the primaries differ).
    return (b"para" + b"\0" * 4 + struct.pack(">H", 3) + b"\0" * 2
            + _s15f16(2.4) + _s15f16(1 / 1.055) + _s15f16(0.055 / 1.055)
            + _s15f16(1 / 12.92) + _s15f16(0.04045))


def _primaries_xyz(primaries, white):
    """Column XYZ (Y=1 scaled) for RGB primaries at the given white."""
    def vec(p):
        return (p[0] / p[1], 1.0, (1 - p[0] - p[1]) / p[1])

    cols = [vec(p) for p in primaries]
    target = vec(white)
    # Solve [R G B] s = white (3x3 Gauss-Jordan).
    rows = [[cols[0][i], cols[1][i], cols[2][i], target[i]] for i in range(3)]
    for i in range(3):
        pivot = max(range(i, 3), key=lambda k: abs(rows[k][i]))
        rows[i], rows[pivot] = rows[pivot], rows[i]
        div = rows[i][i]
        rows[i] = [v / div for v in rows[i]]
        for k in range(3):
            if k != i:
                factor = rows[k][i]
                rows[k] = [a - factor * b for a, b in zip(rows[k], rows[i])]
    scales = [rows[i][3] for i in range(3)]
    return tuple(tuple(c * scales[i] for c in col)
                 for i, col in enumerate(cols))


# Bradford chromatic adaptation D65 -> D50 (ICC PCS illuminant).
_BRADFORD_D65_D50 = (
    (1.0478112, 0.0228866, -0.0501270),
    (0.0295424, 0.9904844, -0.0170491),
    (-0.0092345, 0.0150436, 0.7521316),
)


def _adapt_d50(xyz):
    return tuple(sum(_BRADFORD_D65_D50[i][j] * xyz[j] for j in range(3))
                 for i in range(3))


def display_p3_icc():
    """Bytes of a Display-P3 ICC v2 matrix profile (cached)."""
    global _p3_icc_cache
    if _p3_icc_cache is not None:
        return _p3_icc_cache
    red, green, blue = (_adapt_d50(c)
                        for c in _primaries_xyz(_P3_PRIMARIES, _D65))
    white_xyz = (_D65[0] / _D65[1], 1.0,
                 (1 - _D65[0] - _D65[1]) / _D65[1])
    desc = b"Display P3\0"
    tags = [
        (b"desc", b"desc" + b"\0" * 4 + struct.pack(">I", len(desc)) + desc),
        (b"cprt", b"text" + b"\0" * 4 + b"Rem-Dl\0"),
        (b"wtpt", _xyz_tag(_adapt_d50(white_xyz))),
        (b"rXYZ", _xyz_tag(red)),
        (b"gXYZ", _xyz_tag(green)),
        (b"bXYZ", _xyz_tag(blue)),
        (b"rTRC", _srgb_trc_tag()),
        (b"gTRC", _srgb_trc_tag()),
        (b"bTRC", _srgb_trc_tag()),
    ]
    offset = 128 + 4 + len(tags) * 12
    table = b""
    data = b""
    for sig, blob in tags:
        pad = (4 - len(blob) % 4) % 4
        table += sig + struct.pack(">II", offset, len(blob))
        data += blob + b"\0" * pad
        offset += len(blob) + pad
    header = bytearray(128)
    struct.pack_into(">I", header, 0, offset)
    header[4:8] = b"RemD"
    struct.pack_into(">I", header, 8, 0x02100000)  # ICC v2.1
    header[12:16] = b"mntr"
    header[16:20] = b"RGB "
    header[20:24] = b"XYZ "
    struct.pack_into(">HHHHHH", header, 24, 2026, 12, 31, 0, 0, 0)
    header[36:40] = b"acsp"
    header[68:80] = _s15f16(0.9642) + _s15f16(1.0) + _s15f16(0.8249)
    _p3_icc_cache = bytes(header) + struct.pack(">I", len(tags)) + table + data
    return _p3_icc_cache


def icc_primaries(profile):
    """((rx,ry),(gx,gy),(bx,by)) chromaticities from an ICC profile's
    rXYZ/gXYZ/bXYZ tags, or None when unparseable. Values are PCS
    (D50) chromaticities — close enough for gamut classification."""
    try:
        if not profile or len(profile) < 132:
            return None
        count = struct.unpack_from(">I", profile, 128)[0]
        if count > 256:
            return None
        found = {}
        for i in range(count):
            entry = 132 + i * 12
            sig = profile[entry:entry + 4]
            if sig not in (b"rXYZ", b"gXYZ", b"bXYZ"):
                continue
            off, size = struct.unpack_from(">II", profile, entry + 4)
            if size < 20 or off + 20 > len(profile):
                return None
            x, y, z = (struct.unpack_from(">i", profile, off + 8 + 4 * j)[0]
                       / 65536 for j in range(3))
            total = x + y + z
            if total <= 0:
                return None
            found[sig] = (x / total, y / total)
        if len(found) != 3:
            return None
        return found[b"rXYZ"], found[b"gXYZ"], found[b"bXYZ"]
    except Exception:
        return None


def _gamut_area(primaries):
    (rx, ry), (gx, gy), (bx, by) = primaries
    return abs(rx * (gy - by) + gx * (by - ry) + bx * (ry - gy)) / 2


def is_wide_gamut(profile):
    """True when the ICC gamut is meaningfully wider than sRGB
    (Display-P3, AdobeRGB, ProPhoto...). Unparseable -> False, so the
    caller keeps the safe sRGB conversion."""
    primaries = icc_primaries(profile)
    if primaries is None:
        return False
    return _gamut_area(primaries) > _gamut_area(_SRGB_PRIMARIES) * 1.05


def is_p3_like(profile):
    """True when primaries sit close to Display-P3 (ffmpeg can then
    carry the copy at full depth with primaries tagging; other wide
    profiles go through LCMS conversion instead)."""
    primaries = icc_primaries(profile)
    if primaries is None:
        return False
    # PCS chromaticities are D50-adapted, so compare loosely.
    return all(abs(px - qx) < 0.03 and abs(py - qy) < 0.03
               for (px, py), (qx, qy) in zip(primaries, _P3_PRIMARIES))


def is_deep_mode(mode):
    """PIL modes carrying >8 bits per channel."""
    return mode in ("I;16", "I;16B", "I;16L", "I", "F")


def convert_for_display(im, intent="relative"):
    """(image, wide, deep) prepared for a viewer display copy.

    Wide-gamut ICC sources convert to Display-P3 with the profile
    embedded in info (caller saves PNG with it); other ICC sources
    convert to sRGB as before; profile-less pixels pass through.
    Deep grayscale (I;16/F) keeps its depth — no 8-bit truncation.
    Alpha is preserved. Any failure keeps the original pixels.
    """
    deep = is_deep_mode(im.mode)
    profile = im.info.get("icc_profile")
    if deep:
        if im.mode == "F":
            # Float samples (JXL): clamp to 16-bit integer range.
            im = im.point(lambda v: max(0, min(65535, v))).convert("I;16")
        elif im.mode == "I":
            im = im.point(lambda v: max(0, min(65535, v))).convert("I;16")
        return im, is_wide_gamut(profile), True
    if not profile:
        return im, False, False
    wide = is_wide_gamut(profile)
    try:
        from PIL import ImageCms
        alpha = im.getchannel("A") if im.mode in ("RGBA", "LA") else None
        inp = im if im.mode in ("RGB", "L", "CMYK") else im.convert("RGB")
        target = (ImageCms.ImageCmsProfile(io.BytesIO(display_p3_icc()))
                  if wide else ImageCms.createProfile("sRGB"))
        converted = ImageCms.profileToProfile(
            inp, ImageCms.ImageCmsProfile(io.BytesIO(profile)),
            target, outputMode="RGB",
            renderingIntent=(ImageCms.Intent.PERCEPTUAL
                             if intent == "perceptual"
                             else ImageCms.Intent.RELATIVE_COLORIMETRIC))
        if converted is None:
            return im, False, False
        if alpha is not None:
            converted.putalpha(alpha)
        if wide:
            converted.info["icc_profile"] = display_p3_icc()
        return converted, wide, False
    except Exception:
        return im, False, False


# --- Float pixel pipeline (no 8-bit truncation anywhere) -------------
# The viewer no longer lets the browser decode deep/wide/HDR stills:
# the server decodes and converts at float precision and ships a
# float16 planar buffer (see core/display_thumb.make_pixel_buffer).
# These helpers do the color math Pillow/LCMS cannot: LCMS through
# Pillow is 8-bit in/out for RGB, which truncated 16-bit sources.
# Channel math runs through PIL ImageMath (C loops over 'F' planes),
# so a full frame converts without numpy and without a Python loop.

import math as _math
import re as _re

# Known RGB spaces: primaries (xy), white (xy), default TRC name.
KNOWN_SPACES = {
    "srgb": (_SRGB_PRIMARIES, _D65, "srgb"),
    "display-p3": (_P3_PRIMARIES, _D65, "srgb"),
    "bt2020": (((0.708, 0.292), (0.170, 0.797), (0.131, 0.046)),
               _D65, "bt2020"),
    "adobergb": (((0.640, 0.330), (0.210, 0.710), (0.150, 0.060)),
                 _D65, "gamma2.2"),
    "prophoto": (((0.7347, 0.2653), (0.1596, 0.8404), (0.0366, 0.0001)),
                 (0.3457, 0.3585), "gamma1.8"),
}


def _mat_mul(a, b):
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(3))
                       for j in range(3)) for i in range(3))


def _mat_inv(m):
    (a, b, c), (d, e, f), (g, h, i) = m
    det = a * (e * i - f * h) - b * (d * i - g * f) + c * (d * h - e * g)
    if abs(det) < 1e-12:
        return None
    return (
        ((e * i - f * h) / det, (c * h - b * i) / det, (b * f - c * e) / det),
        ((f * g - d * i) / det, (a * i - c * g) / det, (c * d - a * f) / det),
        ((d * h - e * g) / det, (b * g - a * h) / det, (a * e - b * d) / det),
    )


def _columns_matrix(cols):
    return tuple(tuple(cols[j][i] for j in range(3)) for i in range(3))


_BRADFORD_D50_D65 = _mat_inv(_BRADFORD_D65_D50)


def srgb_decode(c):
    """Encoded (sRGB/P3 TRC) -> linear, sign-preserving past 0/1."""
    if c < 0:
        return -srgb_decode(-c)
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def srgb_encode(c):
    """Linear -> encoded (sRGB/P3 TRC), sign-preserving, HDR >1 kept."""
    if c < 0:
        return -srgb_encode(-c)
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def pq_decode(c):
    """PQ signal 0..1 -> linear, 1.0 = 10000 nits."""
    c = min(max(c, 0.0), 1.0)
    m1, m2 = 2610 / 16384, 2523 / 4096 * 128
    c1, c2, c3 = 3424 / 4096, 2413 / 4096 * 32, 2392 / 4096 * 32
    cp = c ** (1 / m2)
    return (max(cp - c1, 0.0) / (c2 - c3 * cp)) ** (1 / m1)


def hlg_decode(c):
    """HLG signal 0..1 -> scene linear, 1.0 = nominal 1000 nits."""
    c = min(max(c, 0.0), 1.0)
    a, b, r = 0.17883277, 1 - 4 * 0.17883277, 0.5
    if c <= 0.5:
        return c * c / 3
    return (_math.exp((c - r) / a) + b) / 12


def _icc_tags(profile):
    """{sig: bytes} for an ICC profile, or {} when unparseable."""
    tags = {}
    try:
        if not profile or len(profile) < 132:
            return tags
        count = struct.unpack_from(">I", profile, 128)[0]
        if count > 256:
            return {}
        for i in range(count):
            entry = 132 + i * 12
            sig = profile[entry:entry + 4]
            off, size = struct.unpack_from(">II", profile, entry + 4)
            if off + size <= len(profile) and size >= 8:
                tags.setdefault(sig, profile[off:off + size])
    except Exception:
        return {}
    return tags


def _trc_spec(blob):
    """Decode spec for an ICC TRC tag: ('srgb',) / ('gamma', g) /
    ('para', params) / ('table', [values 0..1]) or None."""
    if not blob or len(blob) < 12:
        return None
    kind = blob[:4]
    if kind == b"curv":
        count = struct.unpack_from(">I", blob, 8)[0]
        if count == 0:
            return ("gamma", 1.0)
        if count == 1 and len(blob) >= 14:
            return ("gamma", struct.unpack_from(">H", blob, 12)[0] / 256)
        if 2 <= count <= 65536 and len(blob) >= 12 + 2 * count:
            vals = [struct.unpack_from(">H", blob, 12 + 2 * i)[0] / 65535
                    for i in range(count)]
            return ("table", vals)
        return None
    if kind == b"para" and len(blob) >= 12:
        ftype = struct.unpack_from(">H", blob, 8)[0]
        n = (1, 3, 4, 5, 7)[ftype] if ftype < 5 else 0
        if not n or len(blob) < 12 + 4 * n:
            return None
        params = [struct.unpack_from(">i", blob, 12 + 4 * i)[0] / 65536
                  for i in range(n)]
        return ("para", ftype, params)
    return None


def icc_float_spec(profile):
    """(xyz_matrix_rows_d50, [trc_spec x3]) from a matrix ICC profile,
    or None. This is the float replacement for the LCMS path: the
    profile's own primaries/TRC at full precision, never 8-bit."""
    tags = _icc_tags(profile)
    cols = []
    for sig in (b"rXYZ", b"gXYZ", b"bXYZ"):
        blob = tags.get(sig)
        if not blob or len(blob) < 20 or blob[:4] != b"XYZ ":
            return None
        cols.append(tuple(struct.unpack_from(">i", blob, 8 + 4 * j)[0]
                          / 65536 for j in range(3)))
    trcs = []
    for sig in (b"rTRC", b"gTRC", b"bTRC"):
        spec = _trc_spec(tags.get(sig))
        if spec is None:
            return None
        trcs.append(spec)
    return _columns_matrix(cols), trcs


def _decode_operand(x, spec):
    """ImageMath operand: encoded x (0..1) -> linear."""
    from PIL import ImageMath
    kind = spec[0]
    if kind == "srgb":
        return ((x <= 0.04045) * (x / 12.92)
                + (x > 0.04045) * (((x + 0.055) / 1.055) ** 2.4))
    if kind == "gamma":
        return ImageMath.imagemath_max(x, 0) ** spec[1]
    if kind == "bt2020":
        return ((x < 0.081) * (x / 4.5)
                + (x >= 0.081) * (((x + 0.099) / 1.099) ** (1 / 0.45)))
    if kind.startswith("gamma"):
        return ImageMath.imagemath_max(x, 0) ** float(kind[5:])
    if kind == "para":
        _, ftype, p = spec
        if ftype == 0:
            return ImageMath.imagemath_max(x, 0) ** p[0]
        if ftype == 1:
            return ImageMath.imagemath_max(p[1] * x + p[2], 0) ** p[0]
        if ftype == 2:
            return ImageMath.imagemath_max(p[1] * x + p[2], 0) ** p[0] + p[3]
        if ftype == 3:
            return ((x >= p[4])
                    * (ImageMath.imagemath_max(p[1] * x + p[2], 0) ** p[0])
                    + (x < p[4]) * (p[3] * x))
        return ((x >= p[4])
                * (ImageMath.imagemath_max(p[1] * x + p[2], 0) ** p[0] + p[5])
                + (x < p[4]) * (p[3] * x + p[6]))
    if kind == "table":
        vals = spec[1]
        steps = 16
        pts = [(i / steps, vals[round(i * (len(vals) - 1) / steps)])
               for i in range(steps + 1)]
        out = pts[0][1]
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            slope = (y1 - y0) / (x1 - x0)
            out = out + slope * ImageMath.imagemath_min(
                ImageMath.imagemath_max(x - x0, 0), x1 - x0)
        return out
    return x


def _encode_operand(x):
    """ImageMath operand: linear x -> P3-encoded, sign-preserving
    (out-of-P3-gamut negatives and HDR >1 survive, never clipped)."""
    a = abs(x)
    enc = ((a <= 0.0031308) * (12.92 * a)
           + (a > 0.0031308) * (1.055 * a ** (1 / 2.4) - 0.055))
    return ((x < 0) * -1 + (x >= 0)) * enc


def _image_math(fn, **planes):
    from PIL import ImageMath
    return ImageMath.lambda_eval(fn, **planes)


def channels_to_p3_encoded(channels, *, profile=None, space=None,
                           linear_input=False, scale=1.0):
    """Three 'F' planes -> Display-P3-encoded 'F' planes at float
    precision. Input is transfer-encoded 0..1 in `profile`'s space
    (or named `space`), or already linear when linear_input (then
    `scale` maps input units to SDR-white=1, e.g. 1.25 for the
    100-nit linear zscale emits, 125 for PQ-normalized).
    Returns None when the profile cannot be read as matrix+TRC."""
    if profile:
        spec = icc_float_spec(profile)
        if spec is None:
            return None
        matrix, specs = spec
        # ICC PCS is D50: adapt to D65, then into linear P3.
        to_p3 = _mat_mul(_mat_inv(_columns_matrix(
            _primaries_xyz(_P3_PRIMARIES, _D65))),
            _mat_mul(_BRADFORD_D50_D65, matrix))
    else:
        primaries, white, trc = KNOWN_SPACES[space or "srgb"]
        cols = _primaries_xyz(primaries, white)
        if white != _D65:
            cols = tuple(_adapt_d50(c) for c in cols)
            to_p3 = _mat_mul(_mat_inv(_columns_matrix(
                _primaries_xyz(_P3_PRIMARIES, _D65))),
                _mat_mul(_BRADFORD_D50_D65, _columns_matrix(cols)))
        else:
            to_p3 = _mat_mul(_mat_inv(_columns_matrix(
                _primaries_xyz(_P3_PRIMARIES, _D65))),
                _columns_matrix(cols))
        specs = [(trc,)] * 3
    if to_p3 is None:
        return None
    names = ("r", "g", "b")
    planes = dict(zip(names, channels))

    def linear(a, name, spec):
        if linear_input:
            return a[name] * scale
        return _decode_operand(a[name], spec)

    out = []
    for row in to_p3:
        def combo(a, row=row):
            total = None
            for coef, name, spec in zip(row, names, specs):
                term = coef * linear(a, name, spec)
                total = term if total is None else total + term
            return _encode_operand(total)
        out.append(_image_math(combo, **planes))
    return tuple(out)


# --- Ultra HDR gain maps (ISO 21496-1 / hdrgm) -----------------------

_GAINMAP_FIELDS = ("GainMapMin", "GainMapMax", "Gamma", "OffsetSDR",
                   "OffsetHDR", "HDRCapacityMin", "HDRCapacityMax")


def parse_gainmap_metadata(data):
    """hdrgm XMP fields from JPEG bytes -> dict of per-channel lists
    (scalars broadcast to 3), or None. Handles attribute form and
    rdf:Seq form; values are plain floats in the file."""
    try:
        text = data[:2 * 1024 * 1024].decode("utf-8", "ignore")
    except Exception:
        return None
    if "hdrgm" not in text and "GainMap" not in text:
        return None
    meta = {}
    for field in _GAINMAP_FIELDS:
        values = None
        m = _re.search(rf"hdrgm:{field}\s*=\s*\"([^\"]+)\"", text)
        if m:
            values = [float(v) for v in
                      _re.split(r"[\s,]+", m.group(1).strip()) if v]
        else:
            m = _re.search(rf"<hdrgm:{field}>(.*?)</hdrgm:{field}>",
                           text, _re.S)
            if m:
                values = [float(v) for v in _re.findall(
                    r"<rdf:li>([^<]+)</rdf:li>", m.group(1))]
                if not values:
                    values = [float(m.group(1).strip())]
        if values:
            import math as _math
            if len(values) == 2 or not all(_math.isfinite(v) for v in values):
                return None  # malformed channel list / nan / inf
            meta[field] = (values * 3)[:3] if len(values) == 1 else values[:3]
    if "GainMapMax" not in meta:
        return None
    # clamp to the spec's sane envelope: 2**boost must stay finite and
    # gamma a usable exponent, whatever the XMP claims
    meta["GainMapMax"] = [max(-4.0, min(8.0, v)) for v in meta["GainMapMax"]]
    for _f, _lo, _hi in (("GainMapMin", -4.0, 8.0), ("Gamma", 0.1, 10.0),
                         ("OffsetSDR", 0.0, 1.0), ("OffsetHDR", 0.0, 1.0)):
        if _f in meta:
            meta[_f] = [max(_lo, min(_hi, v)) for v in meta[_f]]
    meta.setdefault("GainMapMin", [0.0] * 3)
    meta.setdefault("Gamma", [1.0] * 3)
    meta.setdefault("OffsetSDR", [1 / 64] * 3)
    meta.setdefault("OffsetHDR", [1 / 64] * 3)
    m = _re.search(r'hdrgm:BaseRenditionIsHDR\s*=\s*"(true|false)"', text)
    meta["BaseRenditionIsHDR"] = bool(m and m.group(1) == "true")
    return meta


def reconstruct_gainmap(base_channels, gain_channels, meta):
    """SDR base 'F' planes (encoded 0..1) + gain-map 'F' planes
    (0..1, same size) -> linear HDR 'F' planes in the base space,
    full reconstruction (weight 1): the canvas/browser tone-maps by
    real display headroom, so nothing is pre-clipped here.
    HDR = (SDR_linear + OffsetSDR) * 2^log_boost - OffsetHDR."""
    out = []
    for i, (base, gain) in enumerate(zip(base_channels, gain_channels)):
        gamma = meta["Gamma"][i] or 1.0
        lo, hi = meta["GainMapMin"][i], meta["GainMapMax"][i]
        off_s, off_h = meta["OffsetSDR"][i], meta["OffsetHDR"][i]

        def expr(a, gamma=gamma, lo=lo, hi=hi, off_s=off_s, off_h=off_h):
            from PIL import ImageMath
            recovery = (ImageMath.imagemath_min(
                ImageMath.imagemath_max(a["g"], 0), 1) ** (1.0 / gamma))
            boost = lo + (hi - lo) * recovery
            return ((_decode_operand(a["b"], ("srgb",)) + off_s)
                    * (2 ** boost) - off_h)
        out.append(_image_math(expr, b=base, g=gain))
    return tuple(out)
