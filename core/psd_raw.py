"""PSD + camera RAW viewing (Lane C, T5).

Flattened rendering only — layers are composited, never edited.
Engine order, all optional with graceful absence:

PSD/PSB: psd-tools (MIT) ``PSDImage.composite()`` (merged image when
the file carries one, layer composite otherwise), then Pillow's
merged-image reader. imagecodecs has no PSD codec, so it is not in
this chain.

RAW: embedded-preview fast path first (the camera JPEG inside
CR2/NEF/ARW/DNG/... — no demosaic, milliseconds), then rawpy
(MIT wrapper; LibRaw LGPL-2.1/CDDL, dynamically linked by the wheel)
``extract_thumb()``, then a full rawpy ``postprocess()`` demosaic —
only for full views, never for thumbnails. Thumbnail policy: preview
or nothing; a grid of RAW files must not demosaic on scroll.

decode() returns (PIL.Image | None, source) where source names the
path that produced it ("psd-tools", "pillow-psd", "embedded-preview",
"rawpy-thumb", "rawpy-demosaic", "unavailable").
"""
import hashlib
import io
import os
import tempfile

from PIL import Image

PSD_EXTS = frozenset({".psd", ".psb"})
RAW_EXTS = frozenset({
    ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2",
    ".dng", ".orf", ".rw2", ".raf", ".pef", ".srw", ".erf", ".kdc",
    ".mos", ".x3f", ".iiq", ".3fr", ".fff", ".mef", ".mrw",
})
ALL_EXTS = PSD_EXTS | RAW_EXTS
_SCAN_CAP = 128 * 1024 * 1024  # embedded previews live well inside this


def _fit(image, max_edge):
    try:
        max_edge = max(0, min(16384, int(max_edge or 0)))
    except (TypeError, ValueError):
        max_edge = 0
    if max_edge and max(image.size) > max_edge:
        image = image.copy()
        image.thumbnail((max_edge, max_edge), Image.LANCZOS)
    return image


def _decode_psd(path):
    try:
        from psd_tools import PSDImage
        image = PSDImage.open(path).composite()
        if image is not None:
            return image.convert("RGBA"), "psd-tools"
    except Exception:
        pass
    try:
        with Image.open(path) as opened:  # Pillow reads the merged image
            opened.load()
            return opened.convert("RGBA"), "pillow-psd"
    except Exception:
        return None, "unavailable"


def embedded_preview(path):
    """Largest valid JPEG embedded in a RAW container, or None.

    TIFF-based RAW (CR2/DNG/NEF/...) stores full-size JPEG previews;
    scanning SOI..EOI candidates and verifying with Pillow avoids a
    per-vendor IFD parser and works with zero optional deps."""
    try:
        with open(path, "rb") as fh:
            data = fh.read(_SCAN_CAP)
    except OSError:
        return None
    best = None
    start = 0
    decoded = 0
    while decoded < 64:  # candidate cap: scan stays bounded on junk
        soi = data.find(b"\xff\xd8\xff", start)
        if soi < 0:
            break
        eoi = data.find(b"\xff\xd9", soi + 3)
        if eoi < 0:
            break
        blob = data[soi:eoi + 2]
        start = soi + 3
        # rank by pixels only: a smaller-byte JPEG can be the larger
        # preview (less noise), byte-size ranking skipped it
        decoded += 1
        try:
            with Image.open(io.BytesIO(blob)) as probe:
                if probe.width * probe.height > 160_000_000:
                    continue
                probe.verify()
            with Image.open(io.BytesIO(blob)) as opened:
                opened.load()
                image = opened.convert("RGB")
        except Exception:
            continue
        if best is None or image.width * image.height > best[1]:
            best = (len(blob), image.width * image.height, image)
    return best[2] if best else None


def _decode_raw(path, thumbnail):
    preview = embedded_preview(path)
    if preview is not None:
        return preview, "embedded-preview"
    try:
        import rawpy
    except Exception:
        return None, "unavailable"
    try:
        with rawpy.imread(path) as raw:
            try:
                thumb = raw.extract_thumb()
            except Exception:
                thumb = None
            if thumb is not None:
                if thumb.format == rawpy.ThumbFormat.JPEG:
                    with Image.open(io.BytesIO(thumb.data)) as opened:
                        opened.load()
                        return opened.convert("RGB"), "rawpy-thumb"
                return Image.fromarray(thumb.data).convert("RGB"), \
                    "rawpy-thumb"
            if thumbnail:
                return None, "unavailable"  # never demosaic for a thumb
            rgb = raw.postprocess(use_camera_wb=True)
            return Image.fromarray(rgb).convert("RGB"), "rawpy-demosaic"
    except Exception:
        return None, "unavailable"


def decode(path, max_edge=0, thumbnail=False):
    """(image | None, source). max_edge downscales the result."""
    ext = os.path.splitext(str(path))[1].lower()
    if ext in PSD_EXTS:
        image, source = _decode_psd(path)
    elif ext in RAW_EXTS:
        image, source = _decode_raw(path, thumbnail)
    else:
        return None, "unavailable"
    if image is None:
        return None, source
    return _fit(image, max_edge), source


def render_cached(path, cache_dir, max_edge=0, thumbnail=False):
    """Cached PNG render for the file/display/thumb routes, or None
    when no engine can decode it (route answers 415 with the install
    hint). Cache key includes mtime+size so edits re-render."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = hashlib.sha1(
        f"{os.path.abspath(path)}:{st.st_mtime_ns}:{st.st_size}:"
        f"{max_edge}:{int(thumbnail)}".encode(
            "utf-8", "surrogateescape")).hexdigest()
    dst = os.path.join(cache_dir, key + ".png")
    if os.path.isfile(dst) and os.path.getsize(dst) > 0:
        return dst
    image, _source = decode(path, max_edge=max_edge, thumbnail=thumbnail)
    if image is None:
        return None
    os.makedirs(cache_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=cache_dir, prefix=".psdraw-",
                               suffix=".png")
    try:
        with os.fdopen(fd, "wb") as fh:
            image.save(fh, "PNG")
        os.replace(tmp, dst)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return dst
