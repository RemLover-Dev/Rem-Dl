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


def convert_for_display(im):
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
            target, outputMode="RGB")
        if converted is None:
            return im, False, False
        if alpha is not None:
            converted.putalpha(alpha)
        if wide:
            converted.info["icc_profile"] = display_p3_icc()
        return converted, wide, False
    except Exception:
        return im, False, False
