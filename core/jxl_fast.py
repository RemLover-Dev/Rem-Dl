"""Single-thread-friendly JXL decode helpers for thumbs/display copies.

Why this exists (measured 2026-12-29, 4000x3000, num_threads=1):
- PIL's pillow_jxl plugin decodes the WHOLE frame inside Image.open()
  (plus an im.tobytes() full-frame copy for JPEG-reconstructed files),
  so every ``Image.open(jxl)`` probe paid a full decode: ~0.41s before
  a single thumbnail pixel was produced.
- ``pillow_jxl.Decoder`` returns the reconstructed JPEG bitstream for
  JPEG-repack files; draft-decoding that JPEG (libjpeg 1/8..1/2 IDCT)
  is ~37ms vs ~89ms full JPEG load, and avoids materialising the
  full RGB frame at all.
- Native files: Decoder payload -> Image.frombytes is one copy;
  ``thumbnail()`` (integer reduce + Lanczos) is ~22ms vs ~171ms for a
  direct full-frame Lanczos resize to 256px.

Nothing here adds threads or GPU work: callers pass their existing
thread budget (thumbs/display keep theirs; benchmarks use 1).
"""
import io

from PIL import Image

_RATIOS = (None, (1, 1), (12, 10), (4, 3), (3, 2), (16, 9), (5, 4), (2, 1))
# U32 selector -> payload bit width in SizeHeader (validated against
# libjxl-encoded files at the 512/8192/262144 boundaries).
_U32_WIDTHS = (9, 13, 18, 30)


class _BitReader:
    __slots__ = ("data", "pos")

    def __init__(self, data):
        self.data = data
        self.pos = 0

    def u(self, n):
        value = 0
        data, pos = self.data, self.pos
        for i in range(n):
            value |= ((data[pos >> 3] >> (pos & 7)) & 1) << i
            pos += 1
        self.pos = pos
        return value

    def u32(self):
        return self.u(_U32_WIDTHS[self.u(2)])


def _codestream(data):
    """Codestream bytes from a raw codestream or ISOBMFF container.

    Only the head is needed for SizeHeader, so jxlp parts are joined
    lazily by the caller passing a head slice; a partial last part is
    fine because SizeHeader sits in the first bytes."""
    if data[:2] == b"\xff\x0a":
        return data[2:]
    parts = []
    off = 0
    while off + 8 <= len(data):
        size = int.from_bytes(data[off:off + 4], "big")
        typ = data[off + 4:off + 8]
        hdr = 8
        if size == 1:
            if off + 16 > len(data):
                break
            size = int.from_bytes(data[off + 8:off + 16], "big")
            hdr = 16
        elif size == 0:
            size = len(data) - off
        if size < hdr:
            break
        if typ == b"jxlc":
            body = data[off + hdr:off + size]
            return body[2:] if body[:2] == b"\xff\x0a" else body
        if typ == b"jxlp":
            # 4-byte part index precedes the codestream fragment
            parts.append(data[off + hdr + 4:off + size])
            if sum(len(p) for p in parts) >= 64:
                break
        off += size
    if parts:
        body = b"".join(parts)
        return body[2:] if body[:2] == b"\xff\x0a" else body
    return None


def jxl_dimensions(data):
    """(width, height) from the JXL SizeHeader, or None.

    Pure header parse (microseconds) — replaces an ffprobe spawn
    (~0.33s measured, mostly process + libjxl init) just to learn the
    size. ``data`` may be a head slice of the file. Returns None on
    anything unexpected; callers fall back to ffprobe/PIL."""
    try:
        cs = _codestream(data)
        if not cs or len(cs) < 4:
            return None
        r = _BitReader(cs)
        if r.u(1):  # small image: sizes are multiples of 8
            ysize = (r.u(5) + 1) * 8
            ratio = r.u(3)
            if ratio == 0:
                xsize = (r.u(5) + 1) * 8
            else:
                a, b = _RATIOS[ratio]
                xsize = ysize * a // b
        else:
            ysize = r.u32() + 1
            ratio = r.u(3)
            if ratio == 0:
                xsize = r.u32() + 1
            else:
                a, b = _RATIOS[ratio]
                xsize = ysize * a // b
        if xsize <= 0 or ysize <= 0 or xsize > 1_000_000 or ysize > 1_000_000:
            return None
        return xsize, ysize
    except Exception:
        return None


def decode_jxl_image(data, long_edge, num_threads=1, max_pixels=None):
    """Decode JXL bytes to a PIL image no larger than ~2x long_edge.

    JPEG-reconstructed files draft-decode the embedded JPEG (no full
    frame materialised); native files decode once via Decoder and map
    bytes straight to PIL (no plugin tobytes() copy). Returns None for
    animated reconstructed JPEGs (caller serves the original)."""
    import pillow_jxl

    if max_pixels is not None:
        dims = jxl_dimensions(data)
        if dims and dims[0] * dims[1] > max_pixels:
            raise ValueError("JXL exceeds the in-process pixel cap")
    jpeg, info, payload, icc_profile, jxl_boxes = pillow_jxl.Decoder(
        num_threads=num_threads)(data)
    if info.mode == "F;16":  # float16 pixels -> float32, like the plugin
        info.mode = "F"
    if jpeg:
        if not payload.startswith(b"\xff\xd8"):
            raise ValueError("invalid JPEG reconstruction")
        im = Image.open(io.BytesIO(payload))
        if getattr(im, "is_animated", False) or getattr(im, "n_frames", 1) > 1:
            im.close()
            return None
        # draft() must be set before load(): libjpeg then IDCT-scales
        # during decode instead of decoding full-size then resizing.
        im.draft("RGB", (long_edge * 2, long_edge * 2))
        return im
    if info.mode not in ("RGB", "RGBA", "L", "LA", "I;16", "F"):
        raise ValueError(f"unsupported JXL pixel mode {info.mode}")
    if max_pixels is not None and info.width * info.height > max_pixels:
        raise ValueError("JXL exceeds the in-process pixel cap")
    im = Image.frombytes(info.mode, (info.width, info.height), payload)
    for box in jxl_boxes:
        if box.box_type == b"Exif" and len(box.data) >= 8:
            im.info["exif"] = (box.data[4:8] in (b"II\x2a\x00", b"MM\x00\x2a")
                               and box.data[4:] or box.data)
    if isinstance(icc_profile, bytes) and icc_profile:
        im.info["icc_profile"] = icc_profile
    return im


def draft_box(size, long_edge):
    """Aspect-shaped draft() box for a long-edge target.

    A square box blocks libjpeg's IDCT scaling on the short side:
    6000x4000 -> 256px with a (512, 512) box decodes 1500x1000,
    while the aspect box (256, 171) decodes 750x500 — still >= the
    target on both axes, so the Lanczos step after it loses nothing
    the square box kept. A 2x box would defeat scaling entirely at
    display sizes (5120x3413 for a 2560 target decodes full-frame)."""
    w, h = size
    if max(w, h) <= long_edge:
        return w, h
    scale = long_edge / max(w, h)
    return max(1, round(w * scale)), max(1, round(h * scale))


def draft_decode(im, long_edge):
    """Ask libjpeg for a scaled decode toward long_edge, before load.

    No-op for non-JPEG formats and modes draft would convert
    (alpha/deep/wide paths must keep their pixels); callers capture
    EXIF orientation first and transpose after downscale."""
    if getattr(im, "format", None) not in ("JPEG", "MPO"):
        return im
    if im.mode not in ("RGB", "L", "CMYK"):
        return im
    try:
        im.draft(im.mode, draft_box(im.size, long_edge))
    except Exception:
        pass
    return im


_ORIENTATION_TRANSPOSE = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


def apply_orientation(im, orientation):
    """EXIF-transpose an already-downscaled image.

    Same mapping as ImageOps.exif_transpose, but driven by the
    orientation captured before draft/downscale (which may drop or
    stale the tag), and the stored tag is reset so a saver that
    carries EXIF through cannot rotate the result a second time."""
    method = _ORIENTATION_TRANSPOSE.get(orientation)
    if method is None:
        return im
    out = im.transpose(method)
    try:
        exif = out.getexif()
        if exif and 0x0112 in exif:
            exif[0x0112] = 1
            out.info["exif"] = exif.tobytes()
    except Exception:
        out.info.pop("exif", None)
    return out


def downscale(im, long_edge):
    """Shrink ``im`` so its long edge is <= long_edge, in place-ish.

    thumbnail() integer-reduces first (fast box) then Lanczos on the
    small image; a direct resize() Lanczos-filters the full frame
    (~8x slower measured at 12MP -> 256px). Returns the image (may be
    the same object, mutated, when thumbnail applies)."""
    if max(im.size) <= long_edge:
        return im
    im.thumbnail((long_edge, long_edge), Image.Resampling.LANCZOS)
    return im
