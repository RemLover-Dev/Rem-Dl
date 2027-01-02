"""core/dedup_store.py — Persistent perceptual-hash dedup store for Rems-Dl.

Every image that gets downloaded is hashed once and its signature is saved
to a small SQLite database (database/dedup.sqlite3, next to the other files
DatabaseManager already manages). Every NEW image is checked against
everything stored so far before it's kept, so duplicates (including
re-uploads/re-encodes across different boorus) get caught even across
separate download sessions.

Detection logic:
  - phash / dhash / ahash / whash (structural perceptual hashing)
  - global color histogram + 4x4 grid color histograms
A pair only counts as a duplicate if structural hashes AND color profiles
are both sufficiently similar.

Normalization (so the same artwork with different padding/canvas matches):
  - transparency is flattened onto white (never onto whatever RGB happens to
    sit under transparent pixels, which differs between encoders)
  - the picture is then trimmed to its content box (flat uniform border /
    letterbox) before hashing, so padding and canvas size don't matter
Keep-larger: when a new image is a duplicate of a stored one but has more
content pixels (ties: bigger file), the new file is kept, the stored record is
repointed to it (all source hashes stay attached) and the smaller old file is
removed; the result comes back with is_duplicate=False and replaced_path set.

Performance & Stability:
  - Pure Python + Pillow: zero heavy scientific dependencies required (no scipy/pywt/numpy),
    meaning instant startup and lightweight RAM footprint (< 2MB).
  - The pure implementation is the only hashing pipeline (see SIG_VERSION):
    every install type must produce identical hashes for one shared database.
  - Thread-safe SQLite handling with WAL mode and in-memory phash index.
  - Auto-prunes ghost records if an original file was deleted from disk so redownload works.
"""

import atexit
import hashlib
from core import fastjson as json
import math
import multiprocessing
import os
import re
import sqlite3
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass
from typing import cast

from PIL import Image, ImageChops, ImageOps

from core.privacy import print_redacted

try:
    import pillow_jxl  # noqa: F401  registers the JXL plugin for Image.open
except ImportError:  # pragma: no cover - plugin is a hard requirement
    # Without this, .jxl signatures silently fail (kept, never deduped)
    # unless some other module happened to register the plugin first.
    pass

# --- paths, following the same convention as core/database.py -------------
from core.runtime_paths import app_base_dir as _app_base_dir

DATABASE_DIR = os.path.join(_app_base_dir(), "database")
DEDUP_DB_FILE = os.path.join(DATABASE_DIR, "dedup.sqlite3")


# every hash format the supported sites can be matched with; the API fields
# all answer md5 today, sha1/sha256 are kept so a site that switches or a
# future site with another format still finds its images
HASH_ALGOS = ("md5", "sha1", "sha256")
_HASH_HEX_LEN = {"md5": 32, "sha1": 40, "sha256": 64}


def normalize_source_hash(algo, value) -> str | None:
    """Valid lowercase hex digest of the named algorithm, else None."""
    n = _HASH_HEX_LEN.get(str(algo).lower())
    if not n or not isinstance(value, str):
        return None
    v = value.strip().lower()
    if len(v) != n:
        return None
    if any(c not in "0123456789abcdef" for c in v):
        return None
    return v


def normalize_source_md5(value) -> str | None:
    """Valid 32-hex md5 -> lowercase; anything else (incl. 40-hex sha1) -> None."""
    return normalize_source_hash("md5", value)


def normalize_any_source_hash(value) -> tuple | None:
    """(algo, lowercase hex) for a bare digest of any supported length, else None.

    Length alone picks the algo: md5/sha1/sha256 never share a hex length,
    so whatever hash type a site hands us classifies itself.
    """
    if not isinstance(value, str):
        return None
    v = value.strip().lower()
    algo = next((a for a, n in _HASH_HEX_LEN.items() if len(v) == n), None)
    digest = normalize_source_hash(algo, v) if algo else None
    return (algo, digest) if digest else None


def normalize_generated_hashes(hashes) -> dict:
    """{algo: hex} -> validated lowercase subset (unknown/ill-formed dropped)."""
    out = {}
    if isinstance(hashes, dict):
        for algo, value in hashes.items():
            v = normalize_source_hash(algo, value)
            if v:
                out[str(algo).lower()] = v
    return out


def hash_bytes(data: bytes) -> dict:
    """{algo: hexdigest} of these exact bytes — the formats to store for a
    site whose file we just received."""
    return {algo: hashlib.new(algo, data).hexdigest() for algo in HASH_ALGOS}


def hash_file(filepath: str) -> dict:
    """{algo: hexdigest} of the file's bytes — one read, all algorithms."""
    hashers = {algo: hashlib.new(algo) for algo in HASH_ALGOS}
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            for h in hashers.values():
                h.update(chunk)
    return {algo: h.hexdigest() for algo, h in hashers.items()}


# --- hashing config (tuned so palette-swaps/recolors are NOT duplicates,
#     while resizes/recompressions ARE; crops beyond ~1% and flips/rotations
#     are NOT caught — verified empirically 2026-12-30, see dedup tests) -----

MAX_DIM = 512
# in-process decode ceiling (same as display/JXL): header dims above
# this are rejected before load(), so a decompression bomb never
# materializes a frame here; the file is kept, just not deduped
MAX_DECODE_PIXELS = 160_000_000
HASH_SIZE = 16
GRID = 4
COLOR_BINS = 24

THRESHOLDS = {
    "phash": 12,
    "dhash": 10,
    "ahash": 12,
    "whash": 12,
}

# bump when the hashing pipeline changes: rows stored with an older version are
# recomputed in place by DedupStore.rehash_outdated()
# v3: the pure-Python hashes below are the only pipeline. v2 rows may have
# been written by the external imagehash library (source/Docker installs),
# whose values differ from the pure ones the frozen exe always used — one
# shared database must not mix the two.
SIG_VERSION = 3
AUTO_UPGRADE_SIGNATURES = True      # get_store() rehashes old rows in a background thread

# content-box trimming
BORDER_TOL = 18                     # per-channel tolerance for the flat border color
MIN_CONTENT_FRAC = 0.04             # ignore a trim that would leave less than this

# keep-larger behaviour
KEEP_LARGER = True                  # a bigger duplicate replaces the stored smaller one
DELETE_REPLACED = True              # remove the smaller file from disk when replaced
LARGER_PIXEL_MARGIN = 1.02          # needs >2% more content pixels; closer -> file size decides

# parallel batch processing (check_and_add_many / add_missing / rehash_outdated)
DEFAULT_WORKERS = max(2, min(8, os.cpu_count() or 2))
PARALLEL_EXECUTOR = "thread"        # "thread" | "process" (see _make_pool)
PARALLEL_WINDOW = 4                 # signatures kept in flight per worker (bounds memory)
COLOR_SIM_THRESHOLD = 0.80
LOCAL_COLOR_SIM_THRESHOLD = 0.75
PREFILTER_MARGIN = THRESHOLDS["phash"]

# Chunked phash index: if at most PREFILTER_MARGIN bits differ, some chunk
# differs by at most PREFILTER_MARGIN // 8 bits. With 8 chunks and margin 12,
# at least one chunk differs by <= 1, so probing each chunk's 33 neighbours
# finds every candidate without scanning the whole library.
_PHASH_CHUNKS = 8
_PHASH_BITS = HASH_SIZE * HASH_SIZE
_PHASH_CHUNK_BITS = (_PHASH_BITS + _PHASH_CHUNKS - 1) // _PHASH_CHUNKS
_PHASH_CHUNK_MASK = (1 << _PHASH_CHUNK_BITS) - 1
assert PREFILTER_MARGIN < _PHASH_CHUNKS * 2, "phash chunk index needs margin < 16"


def _phash_bucket_keys(value: int) -> list[tuple[int, int]]:
    return [((value >> (i * _PHASH_CHUNK_BITS)) & _PHASH_CHUNK_MASK, i)
            for i in range(_PHASH_CHUNKS)]


# --- Pure-Python Perceptual Hash Implementation --------------------------

class PureHash:
    """Lightweight 64/256-bit perceptual image hash with zero external dependencies."""
    __slots__ = ("bits", "value")

    def __init__(self, value: int, bits: int = 256):
        self.value = int(value)
        self.bits = bits

    def __sub__(self, other) -> int:
        if isinstance(other, PureHash):
            diff = self.value ^ other.value
        elif isinstance(other, int):
            diff = self.value ^ other
        elif isinstance(other, str):
            diff = self.value ^ int(other, 16)
        else:
            diff = self.value ^ int(str(other), 16)
        return diff.bit_count()

    def __str__(self) -> str:
        hex_len = (self.bits + 3) // 4
        return f"{self.value:0{hex_len}x}"

    def __repr__(self) -> str:
        return f"PureHash({self!s})"

    def __int__(self) -> int:
        return self.value

    def __eq__(self, other) -> bool:
        if isinstance(other, PureHash):
            return self.value == other.value
        return str(self) == str(other)

    def __hash__(self) -> int:
        return hash(self.value)

    def __len__(self) -> int:
        return self.bits


# Precomputed 16x32 DCT-II basis matrix for 256-bit pHash
_DCT_M16 = [
    [math.cos(math.pi * (2 * n + 1) * k / 64.0) for n in range(32)]
    for k in range(16)
]


def _compute_phash_pure(img: Image.Image) -> PureHash:
    gray = img.convert('L').resize((32, 32), Image.Resampling.BILINEAR)
    pixels = list(gray.tobytes())
    trans = [[0.0] * 32 for _ in range(16)]
    for k in range(16):
        m_row = _DCT_M16[k]
        for col in range(32):
            s = 0.0
            for n in range(32):
                s += m_row[n] * pixels[n * 32 + col]
            trans[k][col] = s
    coeffs = []
    for k in range(16):
        t_row = trans[k]
        for l in range(16):
            m_col = _DCT_M16[l]
            s = 0.0
            for col in range(32):
                s += t_row[col] * m_col[col]
            coeffs.append(s)
    # Exclude DC term (0,0) for median threshold
    ac = coeffs[1:]
    sorted_ac = sorted(ac)
    med = sorted_ac[len(sorted_ac) // 2]
    h = 0
    for i, c in enumerate(coeffs):
        if c > med:
            h |= (1 << i)
    return PureHash(h, bits=256)


def _compute_dhash_pure(img: Image.Image) -> PureHash:
    gray = img.convert('L').resize((17, 16), Image.Resampling.BILINEAR)
    pixels = list(gray.tobytes())
    h = 0
    for r in range(16):
        row = r * 17
        for c in range(16):
            if pixels[row + c] > pixels[row + c + 1]:
                h |= (1 << (r * 16 + c))
    return PureHash(h, bits=256)


def _compute_ahash_pure(img: Image.Image) -> PureHash:
    gray = img.convert('L').resize((16, 16), Image.Resampling.BILINEAR)
    pixels = list(gray.tobytes())
    avg = sum(pixels) / 256.0
    h = 0
    for i, p in enumerate(pixels):
        if p > avg:
            h |= (1 << i)
    return PureHash(h, bits=256)


def _compute_whash_pure(img: Image.Image) -> PureHash:
    gray = img.convert('L').resize((16, 16), Image.Resampling.BILINEAR)
    pixels = [float(p) for p in gray.tobytes()]
    med = sorted(pixels)[128]
    val = 0
    for i, p in enumerate(pixels):
        if p > med:
            val |= (1 << i)
    return PureHash(val, bits=256)


@dataclass
class Signature:
    phash: PureHash
    dhash: PureHash
    ahash: PureHash
    whash: PureHash
    color_hist: list[float]
    grid_hists: list[list[float]]
    content_w: int = 0   # size of the picture itself (transparent/flat margins excluded)
    content_h: int = 0


@dataclass
class DedupResult:
    is_duplicate: bool
    filepath: str
    matched_path: str | None = None
    matched_site: str | None = None
    matched_post_id: str | None = None
    matched_by: str = "phash"  # "phash" | "source_md5"
    # set when the new file was a duplicate but larger: it is kept
    # (is_duplicate=False) and this smaller stored file was replaced by it
    replaced_path: str | None = None
    # (mtime_ns, size) captured before unlink; versioned cache eviction can
    # still derive the old cache keys after the source file is gone.
    replaced_stat: tuple[int, int] | None = None


# --- color histogram / correlation helpers --------------------------------

def _color_histogram(img: Image.Image, bins: int = COLOR_BINS) -> list[float]:
    thumb = img.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR)
    hist: list[float] = []
    for channel in thumb.split():
        h = channel.histogram()
        step = 256 // bins
        rebinned = [sum(h[i:i + step]) for i in range(0, 256, step)]
        # 3-point kernel smoothing to avoid quantization noise at bin boundaries
        smoothed = [0.0] * bins
        for i in range(bins):
            left = rebinned[i - 1] if i > 0 else rebinned[i]
            center = rebinned[i]
            right = rebinned[i + 1] if i < bins - 1 else rebinned[i]
            smoothed[i] = 0.2 * left + 0.6 * center + 0.2 * right
        total = sum(smoothed) or 1.0
        hist.extend([v / total for v in smoothed])
    return hist


def _grid_histograms(img: Image.Image, grid: int = GRID) -> list[list[float]]:
    thumb = img.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR)
    w, h = thumb.size
    cw, ch = w // grid, h // grid
    hists = []
    for gy in range(grid):
        for gx in range(grid):
            box = (gx * cw, gy * ch, (gx + 1) * cw, (gy + 1) * ch)
            hists.append(_color_histogram(thumb.crop(box)))
    return hists


def _hist_corr(h1: list[float], h2: list[float]) -> float:
    n = len(h1)
    if n == 0:
        return 1.0
    m1 = sum(h1) / n
    m2 = sum(h2) / n
    num = sum((a - m1) * (b - m2) for a, b in zip(h1, h2))
    d1 = sum((a - m1) ** 2 for a in h1) ** 0.5
    d2 = sum((b - m2) ** 2 for b in h2) ** 0.5
    if d1 == 0 or d2 == 0:
        return 1.0 if d1 == d2 else 0.0
    return num / (d1 * d2)


def _content_bbox(rgb: Image.Image):
    """Box of the actual picture inside a flat-colored border, else None.

    Works on the image AFTER transparency is flattened onto white, so a
    transparent PNG and its white-background re-upload trim to the same box
    (an alpha-based box would include faint near-invisible fringe pixels that
    a flattened copy no longer has). Only trims when all four corners agree on
    the border color, i.e. real padding / letterboxing.
    """
    w, h = rgb.size
    corners = [cast(tuple[int, int, int], rgb.getpixel(p))
               for p in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]
    bg = corners[0]
    for c in corners[1:]:
        if max(abs(c[i] - bg[i]) for i in range(3)) > BORDER_TOL:
            return None
    diff = ImageChops.difference(rgb, Image.new("RGB", rgb.size, bg))
    r, g, b = diff.split()
    diff = ImageChops.lighter(ImageChops.lighter(r, g), b)
    return diff.point([0] * (BORDER_TOL + 1) + [255] * (255 - BORDER_TOL)).getbbox()


# The shared-decode thumbnail builder is passed explicitly
# (add_missing(thumb_hook=...)): it used to be a module global set
# before a rescan backfill and cleared after, so a concurrent
# download's signature decode inherited the rescan hook — and the
# rescan's clear could strip it mid-backfill for another caller.


def _flatten_to_rgb(img: Image.Image) -> Image.Image:
    """Convert to RGB, compositing onto white only when alpha/transparency exists."""
    has_alpha = ("A" in img.getbands()) or ("transparency" in img.info)
    if not has_alpha:
        return img if img.mode == "RGB" else img.convert("RGB")
    try:
        rgba = img if img.mode == "RGBA" else img.convert("RGBA")
    except Exception:
        return img.convert("RGB")
    if cast(tuple[int, int], rgba.getchannel("A").getextrema())[0] < 255:
        rgba = Image.alpha_composite(Image.new("RGBA", rgba.size, (255, 255, 255, 255)), rgba)
    return rgba.convert("RGB")


def _trim_content_rgb(rgb: Image.Image) -> Image.Image:
    """Two-pass uniform border / letterbox trim on an RGB image."""
    for _ in range(2):
        full_area = rgb.width * rgb.height
        box = _content_bbox(rgb)
        if box is None or box == (0, 0, rgb.width, rgb.height):
            break
        bw, bh = box[2] - box[0], box[3] - box[1]
        if bw * bh < MIN_CONTENT_FRAC * full_area:
            break  # degenerate (almost blank) -> keep what we have
        rgb = rgb.crop(box)
    return rgb


def _check_decode_pixels(path: str, size=None) -> None:
    """Reject over-cap header dims before any pixel decode. JXL needs
    the header probe first: pillow_jxl decodes inside Image.open."""
    if size is None and str(path).lower().endswith(".jxl"):
        try:
            from core import jxl_fast
            with open(path, "rb") as fh:
                size = jxl_fast.jxl_dimensions(fh.read(65536))
        except Exception:
            size = None
    if size and size[0] > 0 and size[1] > 0 \
            and size[0] * size[1] > MAX_DECODE_PIXELS:
        raise ValueError(
            f"image {size[0]}x{size[1]} exceeds the in-process pixel cap")


@contextmanager
def _open_capped(path: str):
    """Image.open with the pixel cap enforced on header dims first;
    PIL's own decompression-bomb error (dims past its limit, raised
    inside open) becomes the same cap rejection."""
    _check_decode_pixels(path)
    try:
        img = Image.open(path)
    except Image.DecompressionBombError:
        raise ValueError("image exceeds the in-process pixel cap") from None
    with img:
        _check_decode_pixels(path, img.size)
        yield img


def _prepare_content(path: str, work_max_dim: int = 1024,
                     thumb_hook=None) -> tuple[Image.Image, int, int]:
    """Bounded-RAM content extraction: downscale before alpha flatten & border trim,
    returning (trimmed_rgb, original_content_w, original_content_h).
    thumb_hook(path, PIL.Image), when given, runs inside the decode
    while the image is still open (shared-decode thumbnails)."""
    hook = thumb_hook
    with _open_capped(path) as img:
        orig_w, orig_h = img.size
        try:
            orient = img.getexif().get(0x0112, 1)
        except Exception:
            orient = 1
        if orient in (5, 6, 7, 8):
            orig_w, orig_h = orig_h, orig_w
        has_alpha = ("A" in img.getbands()) or ("transparency" in img.info)
        if hook is not None:
            img.load()
            try:
                hook(path, img)
            except Exception:
                pass
        elif not has_alpha and img.format == "JPEG" and max(img.size) > work_max_dim * 2:
            img.draft("RGB", (work_max_dim * 2, work_max_dim * 2))
        img.load()
        if orient != 1:
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass
        work = img
        if max(work.size) > work_max_dim:
            scale = work_max_dim / max(work.size)
            work = work.resize(
                (max(1, int(work.width * scale)), max(1, int(work.height * scale))),
                Image.Resampling.BILINEAR,
            )
        rgb = _flatten_to_rgb(work)
    work_w, work_h = rgb.size
    rgb = _trim_content_rgb(rgb)
    if rgb.size == (work_w, work_h):
        cw, ch = orig_w, orig_h
    else:
        cw = max(1, round(orig_w * (rgb.width / max(1, work_w))))
        ch = max(1, round(orig_h * (rgb.height / max(1, work_h))))
    return rgb, cw, ch


def _prepare(path: str, thumb_hook=None):
    """(RGB thumbnail for hashing, content_w, content_h)."""
    rgb, cw, ch = _prepare_content(path, thumb_hook=thumb_hook)
    if max(rgb.size) > MAX_DIM:
        scale = MAX_DIM / max(rgb.size)
        new_size = (max(1, int(rgb.width * scale)), max(1, int(rgb.height * scale)))
        rgb = rgb.resize(new_size, Image.Resampling.BILINEAR)
    return rgb, cw, ch


def image_quality(path: str) -> tuple:
    """(content_pixels, file_size): what 'bigger' means for keep-larger."""
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    try:
        _, cw, ch = _prepare_content(path)
        return (cw * ch, size)
    except Exception:
        return (0, size)


def is_larger(new_q: tuple, old_q: tuple, compare_bytes: bool = True) -> bool:
    """True if `new_q` (pixels, bytes) beats `old_q`. Pixels first, bytes break ties."""
    new_px, new_sz = new_q
    old_px, old_sz = old_q
    if new_px > old_px * LARGER_PIXEL_MARGIN:
        return True
    if new_px * LARGER_PIXEL_MARGIN < old_px:
        return False
    return compare_bytes and new_sz > old_sz


def sizes_comparable(new_path: str, old_path: str) -> bool:
    """Bytes only break a keep-larger tie within one format family.

    Auto-JXL shrinks a file without changing its pixels, so the stored JXL is
    always smaller than the PNG/JPEG it replaced. Comparing bytes across the
    two would keep the bigger original and throw the converted file away.
    """
    def _is_jxl(p):
        return os.path.splitext(str(p or ""))[1].lower() == ".jxl"
    return _is_jxl(new_path) == _is_jxl(old_path)


def compute_signature(path: str, thumb_hook=None) -> Signature:
    rgb, cw, ch = _prepare(path, thumb_hook=thumb_hook)

    return Signature(
        phash=_compute_phash_pure(rgb),
        dhash=_compute_dhash_pure(rgb),
        ahash=_compute_ahash_pure(rgb),
        whash=_compute_whash_pure(rgb),
        color_hist=_color_histogram(rgb),
        grid_hists=_grid_histograms(rgb),
        content_w=cw, content_h=ch,
    )


# --- parallel hashing -------------------------------------------------------
#
# Hashing (decode + trim + pure-Python DCT) is the expensive, order-independent
# part of a duplicate check; the check/add itself must stay serial and ordered
# so images inside one batch dedupe against each other. So: signatures are
# computed in parallel and handed back in input order through a bounded window.

_UNREADABLE = object()   # sentinel: signature job failed (corrupt/unreadable image)


def _signature_job(path: str, thumb_hook=None):
    """Worker: (Signature, None) or (None, error text). Module-level so a
    process pool can pickle it (thumb_hook only ever rides the
    thread pool; see iter_signatures)."""
    try:
        return compute_signature(path, thumb_hook=thumb_hook), None
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def _hash_job(path: str):
    try:
        return hash_file(path), None
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def _make_pool(kind: str, workers: int):
    """Thread pool by default. 'process' gives true multi-core hashing for the
    pure-Python parts but uses the spawn start method, which re-imports the
    app's main module in each child — it must be guarded by
    `if __name__ == "__main__":`. Frozen builds and any pool failure fall back
    to threads (Pillow releases the GIL while decoding, so threads still help)."""
    if kind == "process" and not getattr(sys, "frozen", False):
        try:
            return ProcessPoolExecutor(max_workers=workers,
                                       mp_context=multiprocessing.get_context("spawn"))
        except Exception as e:
            print_redacted(f"[DEDUP] process pool unavailable ({e}); using threads")
    return ThreadPoolExecutor(max_workers=workers, thread_name_prefix="dedup-hash")


def _ordered_parallel(func, items, workers=None, kind=None):
    """Yield (item, result, error) for each item, IN INPUT ORDER, running
    `func(item) -> (result, error)` on a pool with at most workers*PARALLEL_WINDOW
    jobs in flight (so huge batches don't pile up results in memory)."""
    items = list(items)
    workers = DEFAULT_WORKERS if workers is None else max(1, int(workers))
    if workers <= 1 or len(items) <= 1:
        for item in items:
            res, err = func(item)
            yield item, res, err
        return
    pool = _make_pool(kind or PARALLEL_EXECUTOR, min(workers, len(items)))
    window = workers * PARALLEL_WINDOW
    source = iter(items)
    pending = deque()

    def fill():
        while len(pending) < window:
            try:
                item = next(source)
            except StopIteration:
                return
            pending.append((item, pool.submit(func, item)))

    try:
        fill()
        while pending:
            item, fut = pending.popleft()
            try:
                res, err = fut.result()
            except Exception:
                res, err = func(item)  # broken pool etc.: redo this one inline
            fill()  # keep workers busy while the consumer handles this result
            yield item, res, err
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def iter_signatures(paths, workers=None, executor=None, thumb_hook=None):
    """Public: yield (path, Signature | None, error | None) in input order,
    hashing in parallel."""
    if thumb_hook is None:
        return _ordered_parallel(_signature_job, paths, workers, executor)
    # A hook is an in-process callback: it cannot pickle to a
    # process pool, so hooked batches always decode on threads.
    from functools import partial
    return _ordered_parallel(partial(_signature_job, thumb_hook=thumb_hook),
                             paths, workers, "thread")


def _hist_corr_shift(h1: list[float], h2: list[float], max_shift: int = 5) -> float:
    """Best histogram correlation allowing a uniform bin shift per channel.

    A global brightness/contrast change moves every channel's histogram
    sideways, which collapses plain correlation (a +5% brightened re-upload
    scored 0.62, +15% scored 0.17) even though the picture is identical.
    Shifting bins back recovers it (0.94 / 0.91) while recolors, channel
    swaps and grayscale stay low (<=0.66), so this only rescues exposure
    changes, not palette changes.
    """
    def _shifted_corr(first, second):
        best = -2.0
        for shift in range(-max_shift, max_shift + 1):
            a: list[float] = []
            b: list[float] = []
            for c in range(3):
                seg1 = first[c * COLOR_BINS:(c + 1) * COLOR_BINS]
                seg2 = second[c * COLOR_BINS:(c + 1) * COLOR_BINS]
                a.extend(seg1)
                b.extend(seg2[i - shift] if 0 <= i - shift < len(seg2) else 0.0
                         for i in range(len(seg2)))
            best = max(best, _hist_corr(a, b))
        return best

    # zero-fill truncation makes one direction lossier than the other;
    # a duplicate judgement must not depend on argument order
    return max(_shifted_corr(h1, h2), _shifted_corr(h2, h1))


# exposure-change rescue path in _is_full_duplicate: stricter global bar,
# looser grid bar (per-cell shifts are multiplicative, so bright cells move
# more bins than dark ones and grid correlation cannot fully recover)
SHIFT_COLOR_SIM_THRESHOLD = 0.85
SHIFT_LOCAL_COLOR_SIM_THRESHOLD = 0.30


def _is_full_duplicate(sig_a: Signature, sig_b: Signature) -> bool:
    if (sig_a.phash - sig_b.phash) > THRESHOLDS["phash"]:
        return False
    if (sig_a.dhash - sig_b.dhash) > THRESHOLDS["dhash"]:
        return False
    if (sig_a.ahash - sig_b.ahash) > THRESHOLDS["ahash"]:
        return False
    if (sig_a.whash - sig_b.whash) > THRESHOLDS["whash"]:
        return False
    if _hist_corr(sig_a.color_hist, sig_b.color_hist) >= COLOR_SIM_THRESHOLD:
        local_sims = [_hist_corr(a, b)
                      for a, b in zip(sig_a.grid_hists, sig_b.grid_hists)]
        if not local_sims or min(local_sims) >= LOCAL_COLOR_SIM_THRESHOLD:
            return True
    # exposure-changed re-upload: same structure, shifted color histograms
    if _hist_corr_shift(sig_a.color_hist, sig_b.color_hist) < SHIFT_COLOR_SIM_THRESHOLD:
        return False
    local_sims = [_hist_corr_shift(a, b)
                  for a, b in zip(sig_a.grid_hists, sig_b.grid_hists)]
    return not local_sims or min(local_sims) >= SHIFT_LOCAL_COLOR_SIM_THRESHOLD


def is_animated(path: str) -> bool:
    """True for multi-frame images (GIF/WebP/APNG).

    Perceptual signatures only see the first frame, so two different
    animations sharing an opening frame would hash as duplicates and one
    would be deleted. Animated files dedupe by source hash / exact bytes
    only, never perceptually.
    """
    try:
        with Image.open(path) as img:
            return bool(getattr(img, "is_animated", False)) and \
                getattr(img, "n_frames", 1) > 1
    except Exception:
        # fail safe: an unreadable header must not let a first-frame
        # signature delete what might be an animation
        return True


# --- (de)serialization helpers for storing a Signature in SQLite ----------

def _hash_to_str(h) -> str:
    return str(h)


def _hash_from_str(s: str, bits: int = 256) -> PureHash:
    s = str(s).strip()
    return PureHash(int(s, 16) if s else 0, bits=bits or len(s) * 4)


def _sig_to_row(sig: Signature) -> dict:
    return {
        "phash": _hash_to_str(sig.phash),
        "dhash": _hash_to_str(sig.dhash),
        "ahash": _hash_to_str(sig.ahash),
        "whash": _hash_to_str(sig.whash),
        "color_hist": json.dumps(sig.color_hist),
        "grid_hists": json.dumps(sig.grid_hists),
    }


def _row_to_sig(row: sqlite3.Row) -> Signature:
    return Signature(
        phash=_hash_from_str(row["phash"]),
        dhash=_hash_from_str(row["dhash"]),
        ahash=_hash_from_str(row["ahash"]),
        whash=_hash_from_str(row["whash"]),
        color_hist=json.loads(row["color_hist"]),
        grid_hists=json.loads(row["grid_hists"]),
    )


class ClaimResult(tuple):
    """(ok, match) pair carrying the claim's owner token.

    Unpacks exactly like the plain tuple callers already use; new callers
    pass ``result.token`` to release_source_md5 so a late release from a
    previous owner of the same filepath cannot drop the current claim.
    """

    def __new__(cls, ok, match, token=None):
        self = super().__new__(cls, (ok, match))
        self.ok = ok
        self.match = match
        self.token = token
        return self


def _stat_key(path):
    """(mtime_ns, size) identity of a file's current incarnation, or None."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (int(st.st_mtime_ns), int(st.st_size))


# --- store -------------------------------------------------------------

class DedupStore:
    """
    Thread-safe SQLite-backed store of image signatures.

    Maintains a fast in-memory phash index for microsecond candidate prefiltering,
    and safely purges ghost records if an original file was removed by the user.
    """

    def __init__(self, db_path: str | None = None):
        # resolved here, not in the signature: def-arg defaults are bound at
        # import time, so a later redirect of DEDUP_DB_FILE would be ignored
        # and a test would write into the app's real dedup db
        if db_path is None:
            db_path = DEDUP_DB_FILE
        self.db_path = db_path
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._pending_writes = 0
        self._claims: dict = {}
        self._claims_by_fp: dict = {}
        self._claim_tokens: dict = {}
        self._claim_seq = 0
        self._conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self._phash_index = self._load_phash_index()  # {id: int}
        self._phash_buckets: dict[tuple[int, int], set[int]] = {}
        for row_id, value in self._phash_index.items():
            for key in _phash_bucket_keys(value):
                self._phash_buckets.setdefault(key, set()).add(row_id)
        # writes since the last commit — see _maybe_commit_locked
        # in-flight source-md5 claims: {md5: (filepath, token)} + reverse
        # {filepath: md5} + per-filepath owner refcount, guarded by _lock

    def _init_schema(self):
        with self._lock:
            try:
                self._conn.execute("PRAGMA journal_mode = WAL;")
                self._conn.execute("PRAGMA synchronous = NORMAL;")
            except Exception:
                pass
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS image_hashes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    filepath TEXT NOT NULL,
                    site TEXT,
                    post_id TEXT,
                    phash TEXT NOT NULL,
                    dhash TEXT NOT NULL,
                    ahash TEXT NOT NULL,
                    whash TEXT NOT NULL,
                    color_hist TEXT NOT NULL,
                    grid_hists TEXT NOT NULL,
                    added_at REAL NOT NULL
                )
            """)
            # one image -> N (site, algo, hash) pairs, like the gallery's
            # sources badge: a dup caught from a second site keeps BOTH sites'
            # hashes, each stored in the format that site can be matched with
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS source_hashes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    image_id INTEGER NOT NULL,
                    site TEXT,
                    algo TEXT NOT NULL DEFAULT 'md5',
                    hash TEXT NOT NULL,
                    added_at REAL NOT NULL
                )
            """)
            # interim shape from the first cut of this feature (a single md5
            # column): extend in place, carrying the values into `hash`.
            # guarded step by step so an interrupted init can simply rerun
            sh_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(source_hashes)")}
            if "md5" in sh_cols:
                self._conn.execute("DROP INDEX IF EXISTS uq_source_hashes")
                self._conn.execute("DROP INDEX IF EXISTS idx_source_hashes_md5")
                if "algo" not in sh_cols:
                    self._conn.execute(
                        "ALTER TABLE source_hashes ADD COLUMN algo TEXT NOT NULL DEFAULT 'md5'")
                if "hash" not in sh_cols:
                    self._conn.execute(
                        "ALTER TABLE source_hashes ADD COLUMN hash TEXT NOT NULL DEFAULT ''")
                self._conn.execute("UPDATE source_hashes SET hash = md5 WHERE hash = ''")
                try:
                    self._conn.execute("ALTER TABLE source_hashes DROP COLUMN md5")
                except Exception:
                    pass  # ancient sqlite: column stays, simply unused
            # interim single-column image_hashes.source_md5: carry its values
            # into the per-site table, then drop the column (index first — an
            # indexed column cannot be dropped)
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(image_hashes)")}
            if "source_md5" in cols:
                self._conn.execute(
                    "INSERT OR IGNORE INTO source_hashes (image_id, site, algo, hash, added_at) "
                    "SELECT id, site, 'md5', source_md5, added_at FROM image_hashes "
                    "WHERE source_md5 IS NOT NULL"
                )
                self._conn.execute("DROP INDEX IF EXISTS idx_source_md5")
                try:
                    self._conn.execute("ALTER TABLE image_hashes DROP COLUMN source_md5")
                except Exception:
                    pass  # ancient sqlite: column stays, simply unused
            # which hashing pipeline produced the row's signature (see SIG_VERSION)
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(image_hashes)")}
            if "sig_ver" not in cols:
                self._conn.execute(
                    "ALTER TABLE image_hashes ADD COLUMN sig_ver INTEGER NOT NULL DEFAULT 1")
            # size of the picture itself, so keep-larger needn't re-decode stored files
            for col in ("content_w", "content_h"):
                if col not in cols:
                    self._conn.execute(
                        f"ALTER TABLE image_hashes ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_site ON image_hashes(site)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_image_hashes_filepath ON image_hashes(filepath)")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_source_hashes_hash ON source_hashes(hash)"
            )
            self._conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_source_hashes "
                "ON source_hashes(image_id, site, algo, hash)"
            )
            self._conn.commit()

    def _check_open_locked(self):
        if self._closed:
            # A closed store stays closed: using its dead connection was
            # swallowed upstream as "not a duplicate", and resurrecting
            # it would leave two live stores on one DB.
            raise RuntimeError("dedup store is closed")

    def _rebuild_index_locked(self):
        self._phash_index = self._load_phash_index()
        self._phash_buckets = {}
        for row_id, value in self._phash_index.items():
            for key in _phash_bucket_keys(value):
                self._phash_buckets.setdefault(key, set()).add(row_id)

    def _rollback_locked(self):
        """Roll back AND resync the in-memory index with what survived.

        add() indexes rows before the batched commit, so a bare rollback
        (an unrelated writer failing) discarded up to 31 indexed rows
        from the DB while the index kept matching against ghosts.
        """
        try:
            self._conn.rollback()
        finally:
            self._pending_writes = 0
            self._rebuild_index_locked()

    def _commit_locked(self):
        """Commit now and reset the batch counter (caller holds the lock).

        On failure the transaction is rolled back and the index rebuilt,
        so index and DB never diverge silently.
        """
        try:
            self._conn.commit()
        except BaseException:
            self._rollback_locked()
            raise
        self._pending_writes = 0

    @contextmanager
    def _savepoint_locked(self, name):
        """Isolate one writer's failure from batched pending adds.

        Only nested when a transaction is already open (pending adds):
        a savepoint that starts the transaction would commit on RELEASE,
        defeating the batching. With no open transaction a plain
        rollback loses nothing but this writer's own work.
        """
        if not self._conn.in_transaction:
            yield
            return
        self._conn.execute(f"SAVEPOINT {name}")
        try:
            yield
        except BaseException:
            self._conn.execute(f"ROLLBACK TO {name}")
            self._conn.execute(f"RELEASE {name}")
            raise
        self._conn.execute(f"RELEASE {name}")

    def _maybe_commit_locked(self):
        """One fsync per downloaded image makes batches crawl. Commit every
        32 writes instead; close() flushes the rest. A crash mid-batch loses
        at most 32 dedup rows — the rescan backfill re-hashes them."""
        self._pending_writes += 1
        if self._pending_writes >= 32:
            self._commit_locked()

    def _load_phash_index(self):
        with self._lock:
            cur = self._conn.execute("SELECT id, phash FROM image_hashes")
            index = {}
            dropped = 0
            for row in cur.fetchall():
                try:
                    index[row["id"]] = int(str(row["phash"]), 16)
                except Exception:
                    dropped += 1
            if dropped:
                # unparseable rows are excluded from matching — say so once
                # instead of silently shrinking the dedup coverage
                print_redacted(f"[DEDUP] {dropped} rows with unparseable phash skipped at startup")
            return index

    def _index_put_locked(self, row_id: int, value: int):
        self._index_pop_locked(row_id)
        self._phash_index[row_id] = value
        for key in _phash_bucket_keys(value):
            self._phash_buckets.setdefault(key, set()).add(row_id)

    def _index_pop_locked(self, row_id: int):
        value = self._phash_index.pop(row_id, None)
        if value is None:
            return
        for key in _phash_bucket_keys(value):
            bucket = self._phash_buckets.get(key)
            if bucket is not None:
                bucket.discard(row_id)
                if not bucket:
                    self._phash_buckets.pop(key, None)

    def _candidate_ids(self, phash) -> list[int]:
        target = int(phash) if isinstance(phash, PureHash) else int(str(phash), 16)
        out: set[int] = set()
        with self._lock:
            for i in range(_PHASH_CHUNKS):
                base = (target >> (i * _PHASH_CHUNK_BITS)) & _PHASH_CHUNK_MASK
                for value in (base, *(base ^ (1 << b) for b in range(_PHASH_CHUNK_BITS))):
                    bucket = self._phash_buckets.get((value, i))
                    if bucket:
                        out.update(bucket)
        return list(out)

    def _prune_ids(self, ids, expected=None):
        """Delete ghost rows, revalidating each under the lock.

        `expected` maps id -> filepath observed when the row was judged
        stale. Between that judgement and here the row may have been
        repointed at a live file (relocate / keep-larger) or the file
        may have come back — deleting by bare id then removes a live
        record (ABA). A failed prune rolls back to its savepoint so a
        partial prune never rides the next unrelated commit, and pending
        batched adds survive it.
        """
        if not ids:
            return
        with self._lock:
            self._check_open_locked()
            had_txn = self._conn.in_transaction
            try:
                with self._savepoint_locked("prune"):
                    doomed = []
                    for row_id in ids:
                        row = self._conn.execute(
                            "SELECT filepath FROM image_hashes WHERE id = ?",
                            (row_id,)).fetchone()
                        if row is None:
                            continue
                        if expected is not None:
                            if row["filepath"] != expected.get(row_id):
                                continue
                            if os.path.exists(row["filepath"]):
                                continue
                        doomed.append(row_id)
                    if doomed:
                        placeholders = ",".join("?" * len(doomed))
                        self._conn.execute(
                            f"DELETE FROM image_hashes WHERE id IN ({placeholders})",
                            doomed)
                        self._conn.execute(
                            f"DELETE FROM source_hashes WHERE image_id IN ({placeholders})",
                            doomed)
                self._commit_locked()
                for i in doomed:
                    self._index_pop_locked(i)
            except Exception as e:
                if self._closed:
                    raise
                if not had_txn and self._conn.in_transaction:
                    # no savepoint shielded this prune: undo its partial
                    # work instead of letting the next commit flush it
                    self._rollback_locked()
                print_redacted(f"[DEDUP] Error pruning stale IDs: {e}")

    def find_duplicate(self, sig: Signature) -> sqlite3.Row | None:
        with self._lock:
            self._check_open_locked()
        candidate_ids = self._candidate_ids(sig.phash)
        if not candidate_ids:
            return None
        placeholders = ",".join("?" * len(candidate_ids))
        with self._lock:
            cur = self._conn.execute(
                f"SELECT * FROM image_hashes WHERE id IN ({placeholders})",
                candidate_ids,
            )
            rows = cur.fetchall()

        stale_ids = {}
        matched_row = None
        for row in rows:
            candidate_sig = _row_to_sig(row)
            if _is_full_duplicate(sig, candidate_sig):
                matched_fp = row["filepath"]
                if os.path.exists(matched_fp):
                    if is_animated(matched_fp):
                        # stored signature is only its first frame (legacy
                        # rows included): never delete a candidate against it
                        continue
                    matched_row = row
                    break
                # Previous download was deleted from disk: remove ghost record
                stale_ids[row["id"]] = matched_fp

        if stale_ids:
            self._prune_ids(list(stale_ids), expected=stale_ids)

        return matched_row

    def add(self, filepath: str, sig: Signature, site: str | None = None, post_id: str | None = None,
            source_md5: str | None = None, generated_hashes: dict | None = None,
            only_if_missing: bool = False) -> int | None:
        """Insert one signature row; returns its id (None when
        only_if_missing and a row for `filepath` already exists — the
        add_missing backfill hashes from a snapshot, so a concurrent
        insert of the same path must not become a duplicate row)."""
        src = normalize_any_source_hash(source_md5)
        extras = normalize_generated_hashes(generated_hashes)
        data = _sig_to_row(sig)
        with self._lock:
            self._check_open_locked()
            if only_if_missing and self._conn.execute(
                    "SELECT 1 FROM image_hashes WHERE filepath = ?",
                    (filepath,)).fetchone() is not None:
                return None
            had_txn = self._conn.in_transaction
            try:
                with self._savepoint_locked("add_row"):
                    new_id = self._insert_row_locked(
                        filepath, sig, site, post_id, src, extras, data)
            except BaseException:
                if not had_txn and self._conn.in_transaction:
                    self._rollback_locked()
                raise
            self._index_put_locked(new_id, int(data["phash"], 16))
            self._maybe_commit_locked()
        return new_id

    def _insert_row_locked(self, filepath, sig, site, post_id, src, extras, data):
        cur = self._conn.execute(
                """INSERT INTO image_hashes
                   (filepath, site, post_id, phash, dhash, ahash, whash,
                    color_hist, grid_hists, added_at, sig_ver, content_w, content_h)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (filepath, site, post_id, data["phash"], data["dhash"],
             data["ahash"], data["whash"], data["color_hist"],
             data["grid_hists"], time.time(), SIG_VERSION,
             sig.content_w, sig.content_h),
        )
        new_id = cur.lastrowid
        if new_id is None:
            raise RuntimeError("failed to insert image hash row")
        if src:
            self._add_source_hash_locked(new_id, site, src[1], src[0])
        for algo, value in extras.items():
            self._add_source_hash_locked(new_id, site, value, algo)
        return new_id

    def _add_source_hash_locked(self, image_id: int, site: str | None, digest: str,
                                algo: str = "md5") -> bool:
        """Attach one (site, algo, digest) pair to an image row. Caller holds the lock."""
        try:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO source_hashes "
                "(image_id, site, algo, hash, added_at) VALUES (?, ?, ?, ?, ?)",
                (image_id, site, algo, digest, time.time()),
            )
            return cur.rowcount > 0
        except Exception as e:
            print_redacted(f"[DEDUP] source hash insert failed: {e}")
            return False

    # Attached source hashes commit immediately (via _commit_locked)
    # instead of _maybe_commit_locked: an attach is the only record that
    # another site serves this image, and nothing re-derives it after a
    # crash (the duplicate file is deleted), so it must not sit in the
    # implicit transaction waiting for 32 unrelated writes.

    def add_source_hash(self, image_id: int, site: str, value: str, algo: str = "md5") -> bool:
        """Public: record another site's hash for an already-stored image."""
        digest = normalize_source_hash(algo, value)
        if digest is None or image_id is None:
            return False
        with self._lock:
            self._check_open_locked()
            if self._conn.execute(
                    "SELECT 1 FROM image_hashes WHERE id = ?",
                    (int(image_id),)).fetchone() is None:
                return False  # no orphan source hashes for a gone row
            had_txn = self._conn.in_transaction
            try:
                with self._savepoint_locked("add_source_hash"):
                    added = self._add_source_hash_locked(
                        int(image_id), site, digest, algo)
            except BaseException:
                if not had_txn and self._conn.in_transaction:
                    self._rollback_locked()
                raise
            if added:
                self._commit_locked()
            return added

    def _find_source_locked(self, digest: str) -> sqlite3.Row | None:
        """Image row for a hash whose file still exists; prunes rows whose file is gone.

        Caller must hold the lock (RLock — find_duplicate may nest). Algos never
        share a hex length, so a bare value can only match its own format.
        """
        rows = self._conn.execute(
            "SELECT ih.id, ih.filepath, ih.site, ih.post_id FROM source_hashes sh "
            "JOIN image_hashes ih ON ih.id = sh.image_id WHERE sh.hash = ?",
            (digest,),
        ).fetchall()
        stale_ids = {}
        matched = None
        for row in rows:
            if os.path.exists(row["filepath"]):
                matched = row
                break
            stale_ids[row["id"]] = row["filepath"]
        if stale_ids:
            self._prune_ids(list(stale_ids), expected=stale_ids)
        return matched

    def claim_source_md5(self, md5: str, filepath: str):
        """Persisted-dup check + in-flight reservation, atomic under the store lock.

        Returns (ok, match): ok True -> caller may proceed with `filepath`;
        ok False -> the hash is already represented by a stored file (`match`
        is the surviving row) or reserved by another in-flight download
        (`match` is None).
        """
        with self._lock:
            self._check_open_locked()
            match = self._find_source_locked(md5)
            if match is not None:
                return ClaimResult(False, match)
            owner = self._claims.get(md5)
            if owner is not None and owner[0] != filepath:
                return ClaimResult(False, None)
            prior = self._claims_by_fp.get(filepath)
            if prior is not None and prior != md5:
                # filepath re-claimed under a new digest: free the old
                # one or it stays reserved forever after release
                old = self._claims.get(prior)
                if old is not None and old[0] == filepath:
                    del self._claims[prior]
                self._claim_tokens[filepath] = set()
            # Same filepath claiming again is a second owner (a re-queued
            # download reusing the path), not the same claim: refcount it
            # and mint a fresh token, so the first owner's late release
            # cannot drop the second owner's reservation.
            self._claim_seq += 1
            token = self._claim_seq
            self._claims[md5] = (filepath, token)
            self._claims_by_fp[filepath] = md5
            self._claim_tokens.setdefault(filepath, set()).add(token)
            return ClaimResult(True, None, token)

    def release_source_md5(self, filepath: str, token=None):
        """Release one owner's in-flight claim for `filepath` (idempotent).

        With `token` (from the ClaimResult), only that owner's claim is
        released — a stale token is a no-op. Without one, one owner
        reference is dropped; the reservation survives until the last
        owner of the filepath releases.
        """
        with self._lock:
            md5 = self._claims_by_fp.get(filepath)
            if md5 is None:
                return
            owner = self._claims.get(md5)
            tokens = self._claim_tokens.get(filepath, set())
            if token is not None:
                if token not in tokens:
                    return  # stale/already-released owner: no-op
                tokens.discard(token)
            elif tokens:
                tokens.pop()
            if tokens:
                return
            self._claim_tokens.pop(filepath, None)
            if owner is not None and owner[0] == filepath:
                del self._claims[md5]
            del self._claims_by_fp[filepath]

    def claimed_source_md5(self, filepath: str) -> str | None:
        with self._lock:
            return self._claims_by_fp.get(filepath)

    @staticmethod
    def _row_quality(row) -> tuple:
        """(content_pixels, file_size) of a stored row; decodes only for rows
        stored before content sizes were recorded."""
        path = row["filepath"]
        try:
            w, h = row["content_w"], row["content_h"]
        except (IndexError, KeyError):
            w = h = 0
        if w > 0 and h > 0:
            try:
                size = os.path.getsize(path)
            except OSError:
                size = 0
            return (w * h, size)
        return image_quality(path)

    def check_and_add(self, filepath: str, site: str | None = None, post_id: str | None = None,
                      source_md5: str | None = None, generated_hashes: dict | None = None,
                      signature=None) -> DedupResult:
        """
        Check the candidate against source hashes (when provided) and perceptual
        signatures, and add it if not a duplicate.
        The source-hash check runs first, so a known cross-site duplicate is
        recognized without computing a perceptual signature.

        `signature` lets a caller that already hashed the file (see
        check_and_add_many) skip the hashing here.
        """
        with self._lock:
            self._check_open_locked()
        src = normalize_any_source_hash(source_md5)
        extras = normalize_generated_hashes(generated_hashes)

        def _attach(image_id):
            # gallery-sources behavior: the surviving image keeps this site's
            # hashes — the API-claimed source digest (any supported type) and
            # every format computed from the bytes this site served — so a
            # later listing from any of its sites dedupes pre-download
            added = False
            if src:
                added = self._add_source_hash_locked(
                    image_id, site, src[1], src[0]) or added
            for algo, value in extras.items():
                added = self._add_source_hash_locked(
                    image_id, site, value, algo) or added
            if added:
                # durable now: the candidate file is about to be deleted,
                # so a crash before the next batched commit would lose
                # this site's hashes for good (see _commit_locked)
                self._commit_locked()

        if src:
            with self._lock:
                match = self._find_source_locked(src[1])
                if match is not None:
                    _attach(match["id"])
                    return DedupResult(
                        is_duplicate=True,
                        filepath=filepath,
                        matched_path=match["filepath"],
                        matched_site=match["site"],
                        matched_post_id=match["post_id"],
                        matched_by="source_md5",
                    )
        if is_animated(filepath):
            # first-frame signature would false-match other animations (and
            # a stored row for it would false-match static first frames);
            # source-hash dedup above already had its chance
            return DedupResult(is_duplicate=False, filepath=filepath)
        if signature is _UNREADABLE:
            return DedupResult(is_duplicate=False, filepath=filepath)
        try:
            sig = signature if signature is not None else compute_signature(filepath)
        except Exception:
            # Unreadable or corrupted image: don't block
            return DedupResult(is_duplicate=False, filepath=filepath)

        # hold the lock across find+add — released in between, two threads
        # downloading the same image both pass the check and both insert
        with self._lock:
            # another download may have persisted this hash while we hashed
            if src:
                match = self._find_source_locked(src[1])
                if match is not None:
                    _attach(match["id"])
                    return DedupResult(
                        is_duplicate=True,
                        filepath=filepath,
                        matched_path=match["filepath"],
                        matched_site=match["site"],
                        matched_post_id=match["post_id"],
                        matched_by="source_md5",
                    )
            match = self.find_duplicate(sig)
            if match is not None:
                # the killed candidate never gets its own row (no dangling
                # record); its (site, hashes) pairs are added to the survivor
                _attach(match["id"])
                if KEEP_LARGER and match["filepath"] != filepath:
                    try:
                        new_size = os.path.getsize(filepath)
                    except OSError:
                        new_size = 0
                    new_q = (sig.content_w * sig.content_h, new_size)
                    if is_larger(new_q, self._row_quality(match),
                                 sizes_comparable(filepath, match["filepath"])):
                        return self._replace_with_larger_locked(
                            match, filepath, sig, site, post_id)
                return DedupResult(
                    is_duplicate=True,
                    filepath=filepath,
                    matched_path=match["filepath"],
                    matched_site=match["site"],
                    matched_post_id=match["post_id"],
                )
            self.add(filepath, sig, site=site, post_id=post_id,
                     source_md5=source_md5, generated_hashes=extras)
        return DedupResult(is_duplicate=False, filepath=filepath)

    def _replace_with_larger_locked(self, match, new_path: str, sig: Signature,
                                    site, post_id) -> DedupResult:
        """The new file is a bigger copy of a stored image: keep it, drop the old.

        The stored row (and every source hash attached to it) is repointed at
        the new file with its fresh signature, then the smaller file is removed.
        Returns is_duplicate=False so callers keep the new file as usual.
        Caller holds the lock.
        """
        old_path = match["filepath"]
        try:
            old_st = os.stat(old_path)
            old_stat = (int(old_st.st_mtime_ns), int(old_st.st_size))
        except OSError:
            old_stat = None
        data = _sig_to_row(sig)
        new_site = site if site is not None else match["site"]
        new_pid = post_id if site is not None else match["post_id"]
        had_txn = self._conn.in_transaction
        try:
            with self._savepoint_locked("keep_larger"):
                self._conn.execute(
                    "UPDATE image_hashes SET filepath = ?, site = ?, post_id = ?, "
                    "phash = ?, dhash = ?, ahash = ?, whash = ?, "
                    "color_hist = ?, grid_hists = ?, sig_ver = ?, added_at = ?, "
                    "content_w = ?, content_h = ? WHERE id = ? AND filepath = ?",
                    (new_path, new_site, new_pid, data["phash"], data["dhash"],
                     data["ahash"], data["whash"], data["color_hist"], data["grid_hists"],
                     SIG_VERSION, time.time(), sig.content_w, sig.content_h,
                     match["id"], old_path),
                )
            self._commit_locked()
        except Exception as e:
            if not had_txn and self._conn.in_transaction:
                self._rollback_locked()
            print_redacted(f"[DEDUP] keep-larger swap failed, keeping stored file: {e}")
            return DedupResult(
                is_duplicate=True, filepath=new_path, matched_path=old_path,
                matched_site=match["site"], matched_post_id=match["post_id"])
        self._index_put_locked(match["id"], int(data["phash"], 16))
        replaced_path = None
        replaced_stat = None
        if DELETE_REPLACED:
            try:
                os.remove(old_path)
                replaced_path = old_path
                replaced_stat = old_stat
            except OSError as e:
                # The DB points at the larger new file, but the stale file may
                # still be present. Do not announce a completed replacement
                # cleanup until its physical removal actually succeeded.
                print_redacted(f"[DEDUP] could not remove replaced file {old_path}: {e}")
        return DedupResult(
            is_duplicate=False, filepath=new_path, matched_path=old_path,
            matched_site=match["site"], matched_post_id=match["post_id"],
            replaced_path=replaced_path, replaced_stat=replaced_stat)

    def check_and_add_many(self, entries, workers=None, executor=None, progress=None) -> list:
        """check_and_add for many images, hashing them in parallel.

        `entries`: iterable of file paths, (path, site) tuples, or dicts with
        filepath / site / post_id / source_md5 / generated_hashes keys.
        Returns one DedupResult per entry, in input order.

        Only the hashing runs in parallel. The check/add runs one image at a
        time in input order, so images inside the same batch dedupe against
        each other exactly as if they had been submitted one by one (including
        keep-larger). Entries whose source hash already identifies a stored
        image skip hashing entirely. `progress(done, total, result)` is called
        from the calling thread after each entry.
        """
        items = [self._coerce_entry(e) for e in entries]
        total = len(items)
        if not total:
            return []

        # entries a known source hash already resolves never need a signature
        need = []
        for i, it in enumerate(items):
            src = normalize_any_source_hash(it["source_md5"])
            hit = False
            if src:
                with self._lock:
                    hit = self._find_source_locked(src[1]) is not None
            if not hit:
                need.append(i)
        need_set = set(need)

        gen = iter_signatures([items[i]["filepath"] for i in need], workers, executor)
        results = []
        try:
            for i, it in enumerate(items):
                signature = None
                if i in need_set:
                    _path, sig, err = next(gen)
                    if sig is None:
                        print_redacted(f"[DEDUP] could not hash {it['filepath']}: {err}")
                        signature = _UNREADABLE
                    else:
                        signature = sig
                try:
                    res = self.check_and_add(signature=signature, **it)
                except Exception as e:
                    if self._closed:
                        raise  # closed store is not "not a duplicate"
                    print_redacted(f"[DEDUP] check failed for {it['filepath']}: {e}")
                    res = DedupResult(is_duplicate=False, filepath=it["filepath"])
                results.append(res)
                if progress:
                    try:
                        progress(i + 1, total, res)
                    except Exception:
                        pass
        finally:
            gen.close()
        return results

    @staticmethod
    def _coerce_entry(e) -> dict:
        if isinstance(e, dict):
            d = {"filepath": str(e["filepath"]), "site": e.get("site"),
                 "post_id": e.get("post_id"), "source_md5": e.get("source_md5"),
                 "generated_hashes": e.get("generated_hashes")}
        elif isinstance(e, (tuple, list)):
            d = {"filepath": str(e[0]), "site": e[1] if len(e) > 1 else None,
                 "post_id": e[2] if len(e) > 2 else None,
                 "source_md5": e[3] if len(e) > 3 else None,
                 "generated_hashes": e[4] if len(e) > 4 else None}
        else:
            d = {"filepath": str(e), "site": None, "post_id": None,
                 "source_md5": None, "generated_hashes": None}
        return d

    def rehash_outdated(self, workers=None) -> int:
        """Recompute signatures stored by an older hashing pipeline.

        Rows written before the current SIG_VERSION were hashed without
        transparency flattening / margin trimming, so they would not line up
        with new signatures. Rows whose file is gone are skipped (the stale
        prune removes them on lookup). Hashing runs in parallel. Safe to
        interrupt: finished rows keep their new version, the rest resume on
        the next run.
        """
        with self._lock:
            self._check_open_locked()
            rows = self._conn.execute(
                "SELECT id, filepath FROM image_hashes WHERE sig_ver < ?", (SIG_VERSION,)
            ).fetchall()
        # capture each file's incarnation: hashing takes a while, and a
        # file replaced at the same path (ABA) must not receive the old
        # file's signature
        live = [(r, _stat_key(r["filepath"])) for r in rows
                if os.path.isfile(r["filepath"])]
        done = 0
        gen = iter_signatures([r["filepath"] for r, _ in live], workers)
        try:
            for (row, stat_key), (fp, sig, err) in zip(live, gen):
                if sig is None:
                    print_redacted(f"[DEDUP] rehash failed for {fp}: {err}")
                    continue
                if _stat_key(fp) != stat_key:
                    continue  # file changed under us; next run rehashes it
                data = _sig_to_row(sig)
                try:
                    with self._lock:
                        self._check_open_locked()
                        if _stat_key(fp) != stat_key:
                            continue
                        cur = self._conn.execute(
                            "UPDATE image_hashes SET phash = ?, dhash = ?, ahash = ?, whash = ?, "
                            "color_hist = ?, grid_hists = ?, sig_ver = ?, "
                            "content_w = ?, content_h = ? "
                            "WHERE id = ? AND filepath = ? AND sig_ver < ?",
                            (data["phash"], data["dhash"], data["ahash"], data["whash"],
                             data["color_hist"], data["grid_hists"], SIG_VERSION,
                             sig.content_w, sig.content_h, row["id"], fp,
                             SIG_VERSION),
                        )
                        if cur.rowcount:
                            self._index_put_locked(row["id"], int(data["phash"], 16))
                            done += 1
                            if done % 50 == 0:
                                self._commit_locked()
                except Exception as e:  # store closed mid-run, etc.
                    with self._lock:
                        if not self._closed and self._conn.in_transaction:
                            self._rollback_locked()
                    print_redacted(f"[DEDUP] rehash stopped: {e}")
                    break
        finally:
            gen.close()
        try:
            with self._lock:
                if not self._closed:
                    self._commit_locked()
        except Exception:
            pass
        if done:
            print_redacted(f"[DEDUP] re-hashed {done} stored images with the current pipeline")
        return done

    def add_missing(self, entries, workers=None, thumb_hook=None) -> int:
        """Hash image files that have no record yet (e.g. added manually).

        `entries` is an iterable of (absolute filepath, site). Files already
        recorded by filepath are skipped; one bad file never stops the run.
        Hashing runs in parallel. Returns the number of records added.
        """
        with self._lock:
            self._check_open_locked()
            existing = {r["filepath"] for r in self._conn.execute("SELECT filepath FROM image_hashes")}
        todo = []
        for filepath, site in entries:
            fp = str(filepath)
            if fp in existing:
                continue
            existing.add(fp)
            todo.append((fp, site))
        added = 0
        gen = iter_signatures([fp for fp, _ in todo], workers,
                              thumb_hook=thumb_hook)
        try:
            # pace the backfill: sleep between signatures hands cores back to
            # thumbnail decodes — the user's first gallery view must not wait
            # minutes behind 100MB of perceptual hashing (startup only)
            for i, ((fp, site), (_p, sig, err)) in enumerate(zip(todo, gen)):
                if i and i % 4 == 0:
                    time.sleep(0.03)
                if sig is None:
                    print_redacted(f"[DEDUP] backfill failed for {fp}: {err}")
                    continue
                try:
                    # recheck at insert time: a concurrent download may
                    # have recorded this path while we hashed the snapshot
                    if self.add(fp, sig, site=site,
                                only_if_missing=True) is None:
                        continue
                except Exception as e:
                    if self._closed:
                        raise
                    print_redacted(f"[DEDUP] backfill failed for {fp}: {e}")
                    continue
                added += 1
        finally:
            gen.close()
        return added

    def backfill_source_hashes(self, workers=None) -> int:
        """Generate the sites' hash formats for stored images that lack them.

        Old installs stored only perceptual signatures; files dropped in and
        rows written outside the download path lack source hashes too. One
        pass over the rows with no `source_hashes` at all — a row that has
        any pair is done, so an interrupted run resumes on the next start and
        the steady state is a single cheap query. The site's own hash is
        recovered from the filename when the booru naming embeds it
        (-<32hex>.ext for most, bare <32hex> for moebooru/danbooru); the rest
        come from hashing the bytes we hold (read in parallel — hashlib
        releases the GIL, so threads scale). Files rewritten by
        write_image_metadata hash differently than their source, so their
        recovered filename md5 is the listing-matchable one.
        Returns the number of images that gained pairs.
        """
        with self._lock:
            self._check_open_locked()
            rows = self._conn.execute(
                "SELECT ih.id, ih.filepath, ih.site FROM image_hashes ih "
                "LEFT JOIN source_hashes sh ON sh.image_id = ih.id "
                "WHERE sh.id IS NULL"
            ).fetchall()
        # a gone file is skipped; the stale-prune removes the row on lookup.
        # Stat keys pin each file's incarnation (ABA guard at write time).
        live = [(r, _stat_key(r["filepath"])) for r in rows
                if os.path.isfile(r["filepath"])]
        done = 0
        gen = _ordered_parallel(_hash_job, [r["filepath"] for r, _ in live], workers, "thread")
        try:
            for (row, stat_key), (filepath, hashes, err) in zip(live, gen):
                if hashes is None:
                    print_redacted(f"[DEDUP] source-hash generation failed for {filepath}: {err}")
                    continue
                pairs = []
                m = re.search(r'(?<![0-9a-f])([0-9a-f]{32})(?![0-9a-f])',
                              os.path.basename(filepath).lower())
                if m:
                    pairs.append(("md5", m.group(1)))
                pairs.extend(hashes.items())
                with self._lock:
                    self._check_open_locked()
                    # The row/file may have moved on while we hashed:
                    # attaching these hashes to a repointed row (or a
                    # replaced file at the same path) would poison it.
                    current = self._conn.execute(
                        "SELECT filepath, site FROM image_hashes WHERE id = ?",
                        (row["id"],)).fetchone()
                    if current is None or current["filepath"] != filepath \
                            or current["site"] != row["site"] \
                            or _stat_key(filepath) != stat_key:
                        continue
                    had_txn = self._conn.in_transaction
                    try:
                        with self._savepoint_locked("backfill_hashes"):
                            added = False
                            for algo, value in pairs:
                                added = self._add_source_hash_locked(
                                    row["id"], row["site"], value, algo) or added
                        if added:
                            self._commit_locked()
                            done += 1
                    except Exception as e:
                        if not had_txn and self._conn.in_transaction:
                            self._rollback_locked()
                        print_redacted(
                            f"[DEDUP] source-hash backfill stopped: {e}")
                        break
        finally:
            gen.close()
        if done:
            print_redacted(f"[DEDUP] generated source hashes for {done} stored images")
        return done

    def relocate_filepath(self, old, new):
        """Keep source-hash/perceptual identities attached to a replaced image."""
        with self._lock:
            self._check_open_locked()
            had_txn = self._conn.in_transaction
            try:
                with self._savepoint_locked("relocate"):
                    self._conn.execute('UPDATE image_hashes SET filepath = ? WHERE filepath = ?', (new, old))
                self._commit_locked()
            except BaseException:
                if not had_txn and self._conn.in_transaction:
                    self._rollback_locked()
                raise

    def remove_by_filepath(self, filepath: str):
        with self._lock:
            self._check_open_locked()
            had_txn = self._conn.in_transaction
            try:
                with self._savepoint_locked("remove_by_filepath"):
                    cur = self._conn.execute("SELECT id FROM image_hashes WHERE filepath = ?", (filepath,))
                    ids = [r["id"] for r in cur.fetchall()]
                    if ids:
                        self._conn.execute("DELETE FROM image_hashes WHERE filepath = ?", (filepath,))
                        placeholders = ",".join("?" * len(ids))
                        self._conn.execute(
                            f"DELETE FROM source_hashes WHERE image_id IN ({placeholders})", ids)
                if ids:
                    self._commit_locked()
                    for i in ids:
                        self._index_pop_locked(i)
            except Exception as e:
                # half a prune must never ride the next unrelated commit,
                # and pending batched adds must survive the failure
                if not had_txn and self._conn.in_transaction:
                    self._rollback_locked()
                print_redacted(f"[DEDUP] Error removing filepath: {e}")

    def count_missing_files(self) -> int:
        """Count records whose file is gone from disk. On request they are
        KEPT: a moved or re-added image must retain its hash/name identity
        (its thumb cache, dedup match and tags). A matching re-add prunes a
        ghost record on lookup instead. Returns the missing count."""
        with self._lock:
            rows = self._conn.execute("SELECT id, filepath FROM image_hashes").fetchall()
        return sum(1 for r in rows if not os.path.isfile(r["filepath"]))

    def count(self) -> int:
        with self._lock:
            self._check_open_locked()
            return self._conn.execute("SELECT COUNT(*) AS c FROM image_hashes").fetchone()["c"]

    def clear(self):
        with self._lock:
            self._check_open_locked()
            had_txn = self._conn.in_transaction
            try:
                with self._savepoint_locked("clear"):
                    self._conn.execute("DELETE FROM image_hashes")
                    self._conn.execute("DELETE FROM source_hashes")
                self._commit_locked()
            except BaseException:
                if not had_txn and self._conn.in_transaction:
                    self._rollback_locked()
                raise
            self._phash_index = {}
            self._phash_buckets = {}

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._claims.clear()
            self._claims_by_fp.clear()
            self._claim_tokens.clear()
            try:
                self._conn.commit()
                self._pending_writes = 0
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            except Exception:
                try:
                    self._conn.rollback()
                except Exception:
                    pass
            try:
                self._conn.close()
            except Exception:
                pass


# --- module-level singleton ------------------------------------------------

_store_lock = threading.Lock()
_store_instance: DedupStore | None = None


def get_store() -> DedupStore:
    global _store_instance
    with _store_lock:
        if _store_instance is None:
            _store_instance = DedupStore()
            if AUTO_UPGRADE_SIGNATURES:
                # half the workers: leave CPU for the app while it upgrades
                threading.Thread(
                    target=_store_instance.rehash_outdated,
                    kwargs={"workers": max(1, DEFAULT_WORKERS // 2)},
                    name="dedup-rehash", daemon=True).start()
        return _store_instance


def close_store():
    """Close the live singleton, committing and truncating its WAL."""
    global _store_instance
    with _store_lock:
        if _store_instance is not None:
            _store_instance.close()
            _store_instance = None


atexit.register(close_store)
