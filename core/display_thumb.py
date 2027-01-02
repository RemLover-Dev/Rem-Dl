"""Display-copy and thumbnail generation cluster, extracted from Rems_Dl.py.

Owns: fit-to-screen display copies, thumbnail generation/caching/warming,
cache pruning/eviction, and the decode gate. Media decoding itself is
isolated in child processes (core/media_sandbox.py); this module only
orchestrates cache paths and generation calls.

Rems_Dl-owned globals are read through configure() getters (call-time
lambdas over Rems_Dl's namespace) so monkeypatching Rems_Dl.MASTER_FOLDER
/ THUMB_CACHE / DISPLAY_CACHE_DIR / PREVIEW_CACHE_DIR in tests keeps
working exactly as when this code lived in Rems_Dl.py.
"""
import contextlib
import ctypes
import hashlib
import io
import os
import re
import subprocess
import sys
import tempfile
import threading
import weakref
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from flask import make_response, send_file
from werkzeug.security import safe_join
from PIL import Image

try:
    import pillow_jxl  # noqa: F401  registers the JXL plugin
except (ImportError, OSError):
    pillow_jxl = None

from core import jxl_fast, media_sandbox, shared
from core.database import DATABASE_DIR, DatabaseManager
from core.jobs import submit_shared
from core.privacy import print_redacted
from core.preview_cache import evict as evict_preview
from core.preview_cache import preview_path

try:
    _libc = ctypes.CDLL("libc.so.6")
except OSError:
    _libc = None

_cfg: dict = {}

# The media-sandbox child reports which format it wrote; that string is
# child-controlled, so it is never spliced into a filesystem path raw
# (tmp_base + ext in os.replace, cache path suffix). Only these two
# display/thumb formats are legitimate sandbox outputs.
_SANDBOX_EXT_MIME = {".jpg": "image/jpeg", ".png": "image/png"}


def _validated_sandbox_ext(res):
    """(ext, mime) from a sandbox result, or None if ext is not allowlisted.

    Mime is derived from the allowlist, not trusted from the child."""
    if not res:
        return None
    ext = res.get("ext", ".jpg")
    if ext not in _SANDBOX_EXT_MIME:
        return None
    return ext, _SANDBOX_EXT_MIME[ext]


def configure(*, master_folder, thumb_cache, display_cache_dir, preview_cache_dir,
              gallery_roots, forget_fp_cache_path,
              ts_cache, socketio, viewer_mute_active, background_mute_hold,
              ext_image, ext_video):
    _cfg.update({
        "master_folder": master_folder, "thumb_cache": thumb_cache,
        "display_cache_dir": display_cache_dir,
        "preview_cache_dir": preview_cache_dir,
        "gallery_roots": gallery_roots,
        "forget_fp_cache_path": forget_fp_cache_path, "ts_cache": ts_cache,
        "socketio": socketio, "viewer_mute_active": viewer_mute_active,
        "background_mute_hold": background_mute_hold,
        "ext_image": ext_image, "ext_video": ext_video,
    })


def _master_folder():
    return _cfg["master_folder"]()


def _thumb_cache_dir():
    return _cfg["thumb_cache"]()


def _display_cache_dir():
    return _cfg["display_cache_dir"]()


def _preview_cache_dir():
    return _cfg["preview_cache_dir"]()


def _allowed_base(full):
    """The master/extra root containing `full`, or None. The containment
    test is a bare startswith because CodeQL's path-injection query only
    recognises that shape as a barrier (a delegated helper call is not) —
    keep the loop inline here rather than delegating to Rems_Dl."""
    # normpath first: safe_join joins with "/" even on Windows, so a
    # contained path can arrive as "C:\\root/photo.png" and a bare
    # startswith(root + "\\") would wrongly reject it.
    full = os.path.normpath(full)
    for b in [os.path.realpath(_master_folder())] + [os.path.realpath(r) for r in _cfg["gallery_roots"]()]:
        if full.startswith(b + os.sep):
            return b
    return None


def _roots():
    return [Path(_master_folder()).resolve()] + [Path(r).resolve() for r in _cfg["gallery_roots"]()]


def _contained_path(full):
    """Resolved path iff inside a gallery root, else None.

    Built on werkzeug's safe_join (the containment sanitizer CodeQL
    recognizes): relpath against each root + join + equality re-check
    rejects `..` escapes and symlink tricks at the same time."""
    real = os.path.realpath(full or "")
    for base in _roots():
        try:
            rel = os.path.relpath(real, str(base))
        except ValueError:
            continue  # different drive (Windows): cannot be contained
        # Split rel into components (safe_join joins with "/" even on
        # Windows) and normpath the result back to native separators,
        # so callers' startswith(root + os.sep) barriers hold.
        joined = safe_join(str(base), *rel.split(os.sep))
        if joined is not None and os.path.realpath(joined) == real:
            return os.path.normpath(joined)
    return None


_JXL_DISPLAY_DECODE_THREADS = max(1, min(4, (os.cpu_count() or 4) // 2))

# Same ceiling as core/jxl/resources.MAX_PIXELS: no in-process decode of
# an image above it, however the sandboxed/ffmpeg paths failed. A hostile
# or accidental gigapixel file must crash a disposable child, not balloon
# the server; REM_DL_ALLOW_INPROCESS_DECODE=1 is the explicit opt-in.
MAX_INPROCESS_PIXELS = 160_000_000


def _inprocess_opt_in():
    return os.environ.get("REM_DL_ALLOW_INPROCESS_DECODE", "").strip().lower() in (
        "1", "true", "yes", "on")


def _inprocess_decode_allowed(width, height):
    """True when an in-process PIL decode of width*height pixels is allowed:
    within the pixel cap, or the operator explicitly opted in. Unknown or
    non-positive dimensions are refused (fail closed)."""
    try:
        pixels = int(width) * int(height)
    except (TypeError, ValueError):
        return False
    if pixels <= 0:
        return False
    if pixels <= MAX_INPROCESS_PIXELS:
        return True
    return _inprocess_opt_in()


def _jxl_display_image(data, long_edge):
    """Decode JXL bytes for a viewer display copy. Delegates to
    core.jxl_fast: embedded-JPEG draft decode for JPEG-reconstructed
    files (no full frame), single Decoder pass for native files.
    Thread budget unchanged (not raised)."""
    assert pillow_jxl is not None
    return jxl_fast.decode_jxl_image(
        data, long_edge, num_threads=_JXL_DISPLAY_DECODE_THREADS,
        max_pixels=None if _inprocess_opt_in() else MAX_INPROCESS_PIXELS)


def _open_display_source(full, long_edge):
    """Source image for a viewer display copy. Everything else keeps
    Image.open; JXL surprises fall back to the ordinary decode."""
    contained = _contained_path(full)
    if contained is None:
        raise OSError(f"Refusing to open untrusted path: {full!r}")
    full = contained
    if os.path.splitext(full)[1].lower() == ".jxl" and pillow_jxl is not None:
        try:
            with open(full, "rb") as f:
                im = _jxl_display_image(f.read(), long_edge)
            if im is not None:
                return im
        except Exception:
            pass  # numeric/pixel surprises fall back to the ordinary decode
    return Image.open(full)


_alpha_hint_cache = {}
_ALPHA_HINT_MAX = 4096


_probe_cache = {}
_hdr_meta_cache = {}

_FD_UNSUPPORTED_MARKERS = (
    b"unrecognized option 'fd'", b"option fd not found",
    b"protocol 'fd'", b"pass file descriptor",
    b"error opening input file fd:", b"bad file descriptor")


def _run_media_file_input(cmd, fh, timeout, **kwargs):
    """run_media with `fh` as a seekable ffmpeg/ffprobe input.

    `cmd` carries the pipe form ("-i", "pipe:0" or a bare "pipe:0"
    for ffprobe). On POSIX the already-open, containment-checked
    file is stdin and ffmpeg reads it as fd:0 instead of pipe:0:
    the fd protocol can seek (MP4 moov-at-end, PNG/JXL box walks)
    without ffmpeg ever opening a path itself, so no symlink-swap
    window opens. (pass_fds cannot be used: the sandbox spawn
    deliberately strips it.) An ffmpeg too old for -fd fails with
    a recognizable stderr and the pipe form retries once; genuine
    decode failures do not retry. Windows keeps the pipe."""
    if os.name != "posix":
        return media_sandbox.run_media(cmd, stdin=fh, timeout=timeout,
                                       **kwargs)
    try:
        fh.fileno()
        fh.seek(0)
    except (OSError, ValueError):
        return media_sandbox.run_media(cmd, stdin=fh, timeout=timeout,
                                       **kwargs)
    fd_cmd = []
    i = 0
    while i < len(cmd):
        if cmd[i] == "-protocol_whitelist" and i + 1 < len(cmd):
            value = cmd[i + 1]
            if "fd" not in value.split(","):
                value += ",fd"
            fd_cmd += [cmd[i], value]
            i += 2
        elif cmd[i] == "-i" and i + 1 < len(cmd) and cmd[i + 1] == "pipe:0":
            fd_cmd += ["-fd", "0", "-i", "fd:"]
            i += 2
        elif cmd[i] == "pipe:0":
            fd_cmd += ["-fd", "0", "fd:"]
            i += 1
        else:
            fd_cmd.append(cmd[i])
            i += 1
    if not kwargs.get("capture_output"):
        kwargs.setdefault("stderr", subprocess.PIPE)
    proc = media_sandbox.run_media(
        fd_cmd, stdin=fh, timeout=timeout, **kwargs)
    if proc.returncode != 0:
        err = proc.stderr or b""
        if isinstance(err, str):
            err = err.encode(errors="replace")
        if any(marker in err.lower()
               for marker in _FD_UNSUPPORTED_MARKERS):
            fh.seek(0)
            return media_sandbox.run_media(cmd, stdin=fh,
                                           timeout=timeout, **kwargs)
    return proc


def _prepare_tmp_output(tmp):
    """Create `tmp` as a fresh regular file for an ffmpeg output.

    The deterministic per-thread tmp name must never be a planted
    symlink ffmpeg -y would follow out of the cache dir: unlink any
    existing entry, then O_EXCL-create 0600."""
    try:
        os.unlink(tmp)
    except OSError:
        pass
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)


def _probe_stream(contained):
    """ONE ffprobe for (width, height, pix_fmt), memoized per stat version.

    Dimensions and alpha used to spawn ffprobe separately (and the
    display path probed alpha twice more); each spawn is ~0.33s of
    process + libjxl init for a JXL header. Returns (dims|None, pix_fmt)."""
    try:
        st = os.stat(contained)
        key = (contained, st.st_mtime_ns, st.st_size)
    except OSError:
        return None, "", "", "", "", ""
    hit = _probe_cache.get(key)
    if hit is not None:
        return hit
    dims, fmt, transfer, primaries, space, color_range = None, "", "", "", "", ""
    try:
        with open(contained, "rb") as fh:
            proc = _run_media_file_input(
                ["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                 "-select_streams", "v:0",
                 "-show_entries", "stream=width,height,pix_fmt,color_transfer,color_primaries,color_space,color_range:stream_side_data=max_luminance,max_content,max_average",
                 # key=value, not csv: ffprobe csv field order is the
                 # stream's internal order, not the requested order
                 "-of", "default=nw=1", "pipe:0"], fh,
                capture_output=True, text=True, timeout=20, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        fields = {}
        for line in (proc.stdout or "").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                fields[k.strip()] = v.strip().lower()
        if "width" in fields and "height" in fields:
            dims = (int(fields["width"]), int(fields["height"]))
            fmt = fields.get("pix_fmt", "")
            transfer = fields.get("color_transfer", "")
            primaries = fields.get("color_primaries", "")
            space = fields.get("color_space", "")
            color_range = fields.get("color_range", "")
        hdr_meta = {}
        for _k, _name in (("max_luminance", "mastering_peak_nits"),
                          ("max_content", "max_cll_nits"),
                          ("max_average", "max_fall_nits")):
            _v = fields.get(_k, "")
            try:
                _num = float(_v.split("/")[0])
                _den = float(_v.split("/")[1]) if "/" in _v else 1.0
                if _den and _num / _den > 0:
                    hdr_meta[_name] = round(_num / _den)
            except (ValueError, IndexError):
                pass
        if len(_hdr_meta_cache) >= _ALPHA_HINT_MAX:
            _hdr_meta_cache.clear()
        _hdr_meta_cache[key] = hdr_meta
    except Exception:
        pass
    if len(_probe_cache) >= _ALPHA_HINT_MAX:
        _probe_cache.clear()
        _hdr_meta_cache.clear()  # same keys: never outlive the probe memo
    _probe_cache[key] = (dims, fmt, transfer, primaries, space, color_range)
    return dims, fmt, transfer, primaries, space, color_range


def _probe_hdr_meta(contained):
    """Mastering peak / MaxCLL / MaxFALL (nits), parsed by the merged
    _probe_stream ffprobe. Surfaced for honesty; never used to
    pre-tone-map — the display/compositor does final mapping."""
    try:
        st = os.stat(contained)
        key = (contained, st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    hit = _hdr_meta_cache.get(key)
    if hit is not None:
        return hit
    _probe_stream(contained)
    return _hdr_meta_cache.get(key, {})


def _fast_image_dimensions(full, ext):
    """Header-only (width, height) or None. JXL dimensions come from a
    pure-Python SizeHeader parse (microseconds, no ffprobe spawn, no
    decode); ffprobe is only the fallback for unparseable headers.
    Lets _make_display_copy skip the full decode when no resize is
    needed — that decode used to run (seconds of CPU) just to be
    discarded."""
    contained = _contained_path(full)
    if contained is None:
        return None
    try:
        if ext == ".jxl":
            with open(contained, "rb") as fh:
                dims = jxl_fast.jxl_dimensions(fh.read(65536))
            if dims:
                return dims
            return _probe_stream(contained)[0]
        with Image.open(contained) as im:
            return im.width, im.height
    except Exception:
        return None


_color_hint_cache = {}


def _is_hdr_source(contained, ext):
    """HDR still detection from container metadata (header bytes only):
    Ultra HDR gain-map JPEG (hdrgm XMP), PNG cICP PQ/HLG, AVIF colr
    nclx PQ/HLG. JXL/TIFF transfer comes from ffprobe in the hint.
    HDR sources are served as the original — any SDR display copy
    would tone-map/clip highlights the float pipeline can carry."""
    try:
        with open(contained, "rb") as fh:
            head = fh.read(1024 * 1024)
    except OSError:
        return False
    if ext in (".jpg", ".jpeg"):
        return b"hdrgm" in head or b"GainMap" in head
    if ext == ".png":
        o = 8
        while o + 16 <= len(head):
            length = int.from_bytes(head[o:o + 4], "big")
            ctype = head[o + 4:o + 8]
            if ctype == b"cICP" and length >= 4:
                # primaries, transfer (16=PQ, 18=HLG), matrix, range
                return head[o + 9] in (16, 18)
            if ctype in (b"IDAT", b"IEND") or length > len(head):
                return False
            o += 12 + length
        return False
    if ext in (".avif", ".heic", ".heif"):
        i = head.find(b"colrnclx")
        if i >= 0 and i + 12 <= len(head):
            transfer = int.from_bytes(head[i + 10:i + 12], "big")
            return transfer in (16, 18)
        return False
    return False


def _display_color_hint(full):
    """(wide, deep, p3_like, hdr) for display-copy routing, memoized per
    stat version. Header-only: PIL ICC/mode, PNG IHDR bit depth, and
    the shared ffprobe pix_fmt for formats PIL can't describe
    (AVIF/JXL/TIFF depth). Wide/deep copies must not take the plain
    sRGB JPEG path — that was the upstream gamut/depth truncation."""
    contained = _contained_path(full)
    if contained is None:
        return False, False, False, False
    ext = os.path.splitext(contained)[1].lower()
    try:
        st = os.stat(contained)
        key = (contained, st.st_mtime_ns, st.st_size)
    except OSError:
        return False, False, False, False
    hit = _color_hint_cache.get(key)
    if hit is not None:
        return hit
    wide = deep = p3_like = False
    hdr = _is_hdr_source(contained, ext)
    if ext in (".exr", ".heic", ".heif"):
        deep = True
        hdr = hdr or ext == ".exr"
    try:
        from core import color as _color
        if ext == ".png":
            with open(contained, "rb") as fh:
                head = fh.read(33)
            # IHDR bit depth at byte 24; >8 means 16-bit channels.
            if len(head) >= 25 and head[12:16] == b"IHDR" and head[24] > 8:
                deep = True
        if ext != ".jxl":
            with Image.open(contained) as im:
                profile = im.info.get("icc_profile")
                wide = _color.is_wide_gamut(profile)
                p3_like = _color.is_p3_like(profile)
                deep = deep or _color.is_deep_mode(im.mode)
        if ext in (".avif", ".jxl", ".tif", ".tiff"):
            _dims, fmt, transfer, _prim, _space, _range = _probe_stream(contained)
            deep = deep or any(tag in fmt for tag in
                               ("10", "12", "14", "16", "float", "half"))
            hdr = hdr or transfer in ("smpte2084", "arib-std-b67")
    except Exception:
        pass
    result = (wide, deep, p3_like, hdr)
    if len(_color_hint_cache) >= _ALPHA_HINT_MAX:
        _color_hint_cache.clear()
    _color_hint_cache[key] = result
    return result


def _display_copy_via_ffmpeg(full, cache_path, deep=False, p3=False):
    """Isolated decode for the fit-to-screen copy: an ffmpeg child process
    decodes, rotates (EXIF autorotation), and scales — hostile JXL/PNG
    bytes crash a disposable child, not this server process. Returns
    True when cache_path was written; False falls through to PIL."""
    contained = _contained_path(full)
    if contained is None:
        return False
    if os.path.splitext(contained)[1].lower() != ".jxl":
        # Image.open() on a JXL decodes the whole frame in the plugin
        # (~0.4s at 12MP) just to count frames; JXL animation is
        # handled by the worker/in-process paths instead.
        try:
            with Image.open(contained) as probe_im:
                if getattr(probe_im, "n_frames", 1) > 1:
                    return False  # animated: PIL path returns None (serve original)
        except Exception:
            pass
    alpha = _thumb_alpha_hint(full)
    png = alpha or deep or p3
    tmp = f"{cache_path}.{threading.get_ident()}.tmp" + (".png" if png else ".jpg")
    vf = (f"scale={VIEWER_DISPLAY_LONG_EDGE}:{VIEWER_DISPLAY_LONG_EDGE}"
          ":force_original_aspect_ratio=decrease:flags=lanczos")
    if deep or p3:
        # Tag primaries explicitly: untagged input is sRGB, P3-like
        # input stays P3 (ffmpeg carries its ICC through), and the
        # 16-bit pix_fmt keeps every sample — no depth truncation.
        primaries = "smpte432" if p3 else "bt709"
        vf += (f":in_primaries={primaries}:in_transfer=iec61966-2-1"
               f":out_primaries={primaries}:out_transfer=iec61966-2-1")
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
           "-y", "-i", "pipe:0", "-vf", vf, "-frames:v", "1"]
    if png:
        pix_fmt = "rgba64be" if (alpha and deep) else "rgb48be" if deep else "rgba"
        # tmp-file output (not image2pipe capture): a 2560px 16-bit
        # PNG payload no longer round-trips through proc.stdout RAM.
        # compression_level 1 matches the PIL display encode.
        cmd += ["-pix_fmt", pix_fmt, "-f", "image2", "-vcodec", "png",
                "-compression_level", "1"]
    else:
        cmd += ["-q:v", "3", "-pix_fmt", "yuvj444p"]
    cmd.append(tmp)
    in_fh = open(contained, "rb")
    try:
        _prepare_tmp_output(tmp)
        proc = _run_media_file_input(
            cmd, in_fh, timeout=120, check=False,
            stdout=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if proc.returncode != 0 or not os.path.getsize(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
            return False
        os.replace(tmp, cache_path)
        return True
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False
    finally:
        in_fh.close()


def _make_display_copy(full):
    ext = os.path.splitext(full)[1].lower()
    if ext in _cfg["ext_video"]:
        return None
    # Dimensions first (JXL: header parse, no probe/decode): a
    # fit-to-screen original needs no alpha probe or cache path.
    dims = _fast_image_dimensions(full, ext)
    if dims and max(dims) <= VIEWER_DISPLAY_LONG_EDGE:
        return None  # already fit-to-screen size: serving the original is the copy
    if _display_color_hint(full)[3]:
        return None  # HDR: serve original (gain map/PQ/HLG intact)
    cache_path = _display_cache_path(full)
    if os.path.exists(cache_path):
        _touch_cache(cache_path)
        return cache_path
    contained = _contained_path(full)
    if contained is None:
        return None
    full = contained
    os.makedirs(_display_cache_dir(), exist_ok=True)
    # JXL: sandboxed worker FIRST — it draft-decodes the embedded JPEG
    # (or single-pass native decode) instead of ffmpeg's full decode
    # plus spawn. Other formats keep ffmpeg-first (bounded child).
    # Wide/deep sources: ffmpeg only when it can carry them losslessly
    # (deep sRGB or deep P3-like at 16-bit); other wide profiles go
    # through the worker's LCMS conversion to Display-P3 first.
    # Either way the in-process path below is only the last resort.
    wide, deep, p3_like, hdr = _display_color_hint(full)
    if hdr:
        return None  # HDR original: browser decodes PQ/HLG/gain-map
        # natively into the float pipeline; an SDR copy would clip
    ffmpeg_deep = deep and (not wide or p3_like)
    if ext == ".jxl" or (wide and not ffmpeg_deep):
        order = ("worker", "ffmpeg")
    else:
        order = ("ffmpeg", "worker")
    for step in order:
        if step == "ffmpeg":
            try:
                if _display_copy_via_ffmpeg(
                        full, cache_path,
                        deep=ffmpeg_deep, p3=bool(p3_like and deep)):
                    _prune_generated_caches()
                    return cache_path
            except Exception:
                pass
            continue
        tmp_base = f"{cache_path}.{threading.get_ident()}.tmp"
        res = media_sandbox.run_media_python(
            "display_copy", {"src": full, "out": tmp_base, "long_edge": VIEWER_DISPLAY_LONG_EDGE},
            timeout=180)
        if res and res.get("reason") == "animated":
            return None
        validated = _validated_sandbox_ext(res) if res and res.get("ok") else None
        if validated is not None:
            try:
                os.replace(tmp_base + validated[0], cache_path)
            except OSError:
                pass
            else:
                _prune_generated_caches()
                return cache_path
    if not media_sandbox.inprocess_decode_allowed():
        return None  # sandbox failed: do not decode hostile bytes in-process
    if dims and not _inprocess_decode_allowed(dims[0], dims[1]):
        return None  # over the pixel cap: child paths failed, do not decode here
    try:
        with _decode_gate(full), _open_display_source(full, VIEWER_DISPLAY_LONG_EDGE) as src:
            if src and not _inprocess_decode_allowed(src.size[0], src.size[1]):
                return None
            if not src:
                return None  # animated reconstructed JPEG: unshrinkable
            if getattr(src, "is_animated", False) or getattr(src, "n_frames", 1) > 1:
                return None
            w, h = src.size
            scale = VIEWER_DISPLAY_LONG_EDGE / max(w, h)
            if scale >= 1:
                return None  # already small enough for the raw fit-to-screen
            # EXIF rotate after downscale: browsers honor rotation on
            # the original but PIL saves unrotated pixels, so portrait
            # shots would display sideways until the original swaps in.
            # Transposing first forced a full-frame copy and blocked
            # draft scaling; capture orientation, draft, shrink, rotate.
            try:
                orientation = src.getexif().get(0x0112)
            except Exception:
                orientation = None
            alpha = "A" in src.getbands() or "transparency" in src.info
            jxl_fast.draft_decode(src, VIEWER_DISPLAY_LONG_EDGE)
            # Downscale FIRST (integer reduce + Lanczos on the small
            # image), convert after: converting/resizing the full
            # frame first was a full-frame copy + full-frame filter.
            im = jxl_fast.downscale(src, VIEWER_DISPLAY_LONG_EDGE)
            if orientation not in (None, 1):
                im = jxl_fast.apply_orientation(im, orientation)
            from core.color import convert_for_display, is_deep_mode
            if alpha and im.mode != "RGBA" and not is_deep_mode(im.mode):
                im = im.convert("RGBA")
            im, wide, deep = convert_for_display(im)
    except Exception:
        return None
    if not alpha and not wide and not deep and im.mode != "RGB":
        im = im.convert("RGB")
    # per-thread tmp + atomic replace: concurrent request threads never read
    # a torn file (same pattern as _cached_thumb)
    tmp = f"{cache_path}.{threading.get_ident()}.tmp"
    try:
        if alpha or wide or deep:
            save_kw = {"format": "PNG", "compress_level": 1}
            if wide and im.info.get("icc_profile"):
                save_kw["icc_profile"] = im.info["icc_profile"]
            im.save(tmp, **save_kw)
        else:
            im.save(tmp, format="JPEG", quality=93, subsampling=0)
        os.replace(tmp, cache_path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return None
    finally:
        _trim_decode_heap()
    _prune_generated_caches()
    return cache_path


THUMB_CACHE = os.path.join(DATABASE_DIR, "thumb_cache")
os.makedirs(THUMB_CACHE, exist_ok=True)
# gallery tiles render at ~250px in the app's windows; 300px thumbs decoded
# 360KB+ each and paging accumulated them in the webview's image cache —
# 256px keeps tiles sharp while cutting decoded thumb RAM ~30%
THUMB_PX = 256
# Size buckets (Gwenview ThumbnailGroup Normal/Large/XLarge,
# lib/thumbnailgroup.h + thumbnailprovider group dirs): a request for
# a small render (filmstrip cells are 56-160 CSS px) must not pay for
# or transfer the gallery-tile size, and vice versa. Requests snap UP
# to the next bucket so a bucket never upscales in the browser; the
# default bucket is THUMB_PX and keeps its existing cache filenames.
THUMB_BUCKETS = (128, 256, 512)


def _thumb_bucket(px):
    """Snap a requested long-edge px to its cache bucket."""
    try:
        px = int(px)
    except (TypeError, ValueError):
        return THUMB_PX
    for bucket in THUMB_BUCKETS:
        if px <= bucket:
            return bucket
    return THUMB_BUCKETS[-1]
# cache filenames embed THUMB_PX: a size change must not be shadowed by
# entries generated at the old size
_LEGACY_THUMB_RE = re.compile(r"^[0-9a-f]{16}\.(jpg|png|json)$")


def _cleanup_legacy_thumbs():
    marker = os.path.join(_thumb_cache_dir(), ".v256_cleaned")
    if os.path.exists(marker):
        return
    try:
        for name in os.listdir(_thumb_cache_dir()):
            if _LEGACY_THUMB_RE.match(name):
                try:
                    os.remove(os.path.join(_thumb_cache_dir(), name))
                except OSError:
                    pass
        with open(marker, "w", encoding="utf-8") as f:
            f.write("1")
    except OSError:
        pass


# audio-free remuxes for hover previews: WebKitGTK blocks the main thread for
# seconds when a muted <video> with an audio track is stopped (see preview_cache)
PREVIEW_CACHE_DIR = os.path.join(DATABASE_DIR, "preview_cache")
os.makedirs(PREVIEW_CACHE_DIR, exist_ok=True)
# fit-to-screen JPEGs for the viewer's instant open (see gallery_display route)
DISPLAY_CACHE_DIR = os.path.join(DATABASE_DIR, "display_cache")
os.makedirs(DISPLAY_CACHE_DIR, exist_ok=True)
VIEWER_DISPLAY_LONG_EDGE = 2560


def _display_cache_path_raw(full, suffix, stat_info=None, version="display-v4"):
    """Suffix-specified display key; accepts pre-unlink stat identity."""
    if stat_info is None:
        st = os.stat(full)
        size, mtime_ns = st.st_size, st.st_mtime_ns
    else:
        mtime_ns, size = stat_info
    identity = f"{version}:{os.path.realpath(full)}:{size}:{mtime_ns}"
    return os.path.join(_display_cache_dir(), hashlib.sha256(identity.encode()).hexdigest()[:24] + suffix)


def _display_cache_path(full):
    st = os.stat(full)
    # Version the derived format and source bytes, not only the pathname.
    identity = f"display-v4:{os.path.realpath(full)}:{st.st_size}:{st.st_mtime_ns}"
    wide, deep, _p3, _hdr = _display_color_hint(full)
    suffix = ".png" if (_thumb_alpha_hint(full) or wide or deep) else ".jpg"
    return os.path.join(_display_cache_dir(), hashlib.sha256(identity.encode()).hexdigest()[:24] + suffix)


def _bucket_path(full, thumb_ext, bucket):
    # Default bucket keeps the historical 2-arg _thumb_cache_path call
    # shape (tests monkeypatch it with that signature).
    if bucket == THUMB_PX:
        return _thumb_cache_path(full, thumb_ext)
    return _thumb_cache_path(full, thumb_ext, bucket)


def _thumb_cache_path(full, thumb_ext=".jpg", bucket=THUMB_PX):
    # .png and .jpg are separate cache files for the same key: an old
    # flattened JPEG of a transparent source must never be mistaken for a
    # transparency-preserving thumbnail. The .json kind hint is shared
    # across buckets and keeps its historical t256 name.
    if thumb_ext == ".json":
        bucket = THUMB_PX
    return os.path.join(_thumb_cache_dir(), hashlib.sha256(full.encode()).hexdigest()[:16] + f"t{bucket}" + thumb_ext)


class _GenerationStamps:
    """Publish-vs-evict generations (the preview_cache pattern).

    The thumb cache key is path-only, so a generator that decoded the
    old source must not publish over a replacement, and an eviction
    during generation must not be undone by the generator's later
    os.replace. A generator captures the stamp via begin(); evict /
    stale-invalidate stamps a fresh sequence number; publish re-checks
    under `guard` across check+replace so either the stamp is seen
    (discard) or the eviction deletes the published file. Stamps are
    bounded, but an entry whose generator is still in flight is never
    dropped — dropping it would let that generator publish after an
    eviction. Dropping a stamp with no generator in flight is safe: a
    later generator captures the then-current stamp either way."""

    _MAX = 4096

    def __init__(self):
        self.guard = threading.Lock()
        self._seq = 0
        self._stamps = {}
        self._inflight = {}

    def _prune_locked(self):
        while len(self._stamps) > self._MAX:
            for key in list(self._stamps):
                if key not in self._inflight:
                    del self._stamps[key]
                    break
            else:
                return  # everything left is in flight; keep it all

    def begin(self, key):
        """Register an in-flight generator; returns its stamp."""
        with self.guard:
            self._inflight[key] = self._inflight.get(key, 0) + 1
            return self._stamps.get(key, 0)

    def end(self, key):
        with self.guard:
            left = self._inflight.get(key, 0) - 1
            if left > 0:
                self._inflight[key] = left
            else:
                self._inflight.pop(key, None)
            self._prune_locked()

    def invalidate(self, key):
        with self.guard:
            self._seq += 1
            self._stamps.pop(key, None)  # refresh eviction order
            self._stamps[key] = self._seq
            self._prune_locked()

    def current_locked(self, key):
        """Stamp for `key`; caller must hold `guard` (publish check)."""
        return self._stamps.get(key, 0)


# Thumb stamps keyed by realpath (all buckets + the hint share one
# identity, and evict/route spellings of the same file must agree);
# pixel stamps keyed by cache base (already source-versioned).
_thumb_stamps = _GenerationStamps()
_pixel_stamps = _GenerationStamps()
# Per-source lock serializing want/evict/publish decisions for one
# file: _thumb_want's destructive stale branch used to run unlocked,
# so a reader that had read a stale hint could delete a fresh thumb
# + hint another thread had just published. Weak values: no growth.
_thumb_path_locks = weakref.WeakValueDictionary()
_thumb_path_guard = threading.Lock()


def _thumb_key(full):
    return os.path.realpath(full)


def _thumb_path_lock(full):
    key = _thumb_key(full)
    with _thumb_path_guard:
        return _thumb_path_locks.setdefault(key, threading.RLock())


DISPLAY_CACHE_MAX_BYTES = 512 * 1024 * 1024
THUMB_CACHE_MAX_BYTES = 256 * 1024 * 1024
_CACHE_PRUNE_EVERY = 100
_cache_writes_since_prune = 0
_cache_prune_lock = threading.Lock()


def _touch_cache(path):
    """Stamp last access for LRU eviction (ImageGlass
    ThumbnailDiskCache.TryGetAsync touches on every hit; ours pruned by
    creation mtime, so a thumb viewed daily was evicted before one
    generated yesterday and never opened)."""
    try:
        os.utime(path)
    except OSError:
        pass


def _prune_cache_dir(cache_dir, max_bytes):
    """Delete the least-recently-accessed cache files until the
    directory fits max_bytes (ImageGlass ThumbnailDiskCache.TryEvict:
    byte budget, oldest-access first). Last access is max(mtime,
    atime): serving stamps mtime via _touch_cache, and where utime
    cannot write it the read still bumps atime."""
    try:
        names = os.listdir(cache_dir)
    except OSError:
        return 0
    entries = []
    total = 0
    for name in names:
        # In-flight generation tmps: "<cache>.<ident>.tmp" plus the
        # ffmpeg/display variants ".tmp.png"/".tmp.jpg" and pixel
        # ".json.tmp" — only the bare ".tmp" suffix was skipped, so a
        # prune mid-generation deleted the file being written and the
        # publish replace then failed (or served a missing thumb).
        if ".tmp" in name or name.endswith(".part"):
            continue
        path = os.path.join(cache_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            st = os.stat(path)
        except OSError:
            continue
        entries.append((max(st.st_mtime, st.st_atime), st.st_size, path,
                        st.st_ino, st.st_mtime_ns))
        total += st.st_size
    if total <= max_bytes:
        return 0
    removed = 0
    for _access, size, path, ino, mtime_ns in sorted(entries):
        if total <= max_bytes:
            break
        # The list is stale by construction: a file touched (served)
        # or regenerated since the scan is no longer the LRU entry
        # that was measured — deleting it on the old timestamp threw
        # away a live cache entry. Re-stat and skip anything changed.
        try:
            st = os.stat(path)
        except OSError:
            continue
        if (st.st_ino, st.st_mtime_ns, st.st_size) != (ino, mtime_ns, size):
            continue
        try:
            os.remove(path)
            total -= size
            removed += 1
        except OSError:
            pass
    return removed


def _prune_generated_caches(force=False):
    """Bound display and thumbnail caches; called at startup and periodically."""
    global _cache_writes_since_prune
    with _cache_prune_lock:
        if not force:
            _cache_writes_since_prune += 1
            if _cache_writes_since_prune < _CACHE_PRUNE_EVERY:
                return 0
        _cache_writes_since_prune = 0
        removed = _prune_cache_dir(_display_cache_dir(), DISPLAY_CACHE_MAX_BYTES)
        removed += _prune_cache_dir(_thumb_cache_dir(), THUMB_CACHE_MAX_BYTES)
        return removed


def _evict_caches(full, stat_info=None):
    """Drop thumb, preview-remux and display cache entries for a file.

    ``stat_info`` is the old ``(mtime_ns, size)`` identity captured before a
    dedup replacement unlinks the file. Manual delete paths call this before
    unlink and can leave it unset.
    """
    try:
        evict_preview(full, _preview_cache_dir(), stat_info=stat_info)
    except TypeError:
        # Keep compatibility with preview-cache adapters from older bundles.
        try:
            evict_preview(full, _preview_cache_dir())
        except Exception:
            pass
    except Exception:
        pass
    # Stamp first: a thumb generator already decoding this path must
    # not publish after the eviction, however the removes below go.
    # Deletes run under the per-path lock so they cannot interleave
    # with a publish's replace+hint pair.
    _thumb_stamps.invalidate(_thumb_key(full))
    with _thumb_path_lock(full):
        for bucket in THUMB_BUCKETS:
            for thumb_ext in (".png", ".jpg", ".json"):
                try:
                    os.remove(_bucket_path(full, thumb_ext, bucket))
                except OSError:
                    pass
    for ver in ("display-v4", "display-v3", "display-v2"):
        for suf in (".png", ".jpg"):
            try:
                os.remove(_display_cache_path_raw(full, suf, stat_info, version=ver))
            except OSError:
                pass
    for long_edge in (0, VIEWER_DISPLAY_LONG_EDGE):
        try:
            base = _pixel_cache_path(full, long_edge, stat_info)
        except OSError:
            continue  # source already gone and no pre-unlink identity
        _pixel_stamps.invalidate(base)
        for suf in (".f16", ".json"):
            try:
                os.remove(base + suf)
            except OSError:
                pass


def _dedup_replaced_cleanup(old_path, stat_info=None):
    """Remove stale gallery/history rows and caches after a keep-larger swap.

    This runs from a download worker thread after the dedup store confirms
    the old physical file was unlinked. Exact canonical path identity is used;
    a same-named file in another folder is never removed.
    """
    fn = os.path.basename(old_path)
    _cfg["forget_fp_cache_path"](old_path)
    try:
        _evict_caches(old_path, stat_info=stat_info)
    except Exception as e:
        print_redacted("Dedup replace cache-evict error:", e)

    removed_id = None
    stored_path = None
    try:
        old_key = shared.gallery_path_key(old_path)
        with shared._GALLERY_LOCK:
            gallery = shared.load_gallery()
            for index, item in enumerate(gallery.get("images", [])):
                # a row at old_path must carry its basename — prefilter by
                # name so one replacement doesn't realpath the whole library
                if item.get("filename") != fn:
                    continue
                if shared.gallery_path_key(item.get("filepath"), master_root=_master_folder()) == old_key:
                    removed_id = item.get("id")
                    stored_path = item.get("filepath")
                    if removed_id:
                        shared._store().delete(removed_id)
                    gallery["images"].pop(index)
                    shared.drop_gallery_path_index(item)
                    break
    except Exception as e:
        print_redacted("Dedup replace gallery cleanup error:", e)

    try:
        for k in list(_cfg["ts_cache"]):
            if isinstance(k, tuple) and k and k[0] in (stored_path, old_path):
                _cfg["ts_cache"].pop(k, None)
    except Exception:
        pass

    try:
        target = stored_path or old_path
        removed_h = DatabaseManager.remove_image_history_by_filepath(target)
        if not removed_h and not stored_path:
            # no gallery row — history may store the master-relative form
            # while old_path is absolute (exact-match delete can't see it)
            rel = os.path.relpath(old_path, _master_folder()).replace("\\", "/")
            if not rel.startswith(".."):
                DatabaseManager.remove_image_history_by_filepath(rel)
    except Exception as e:
        print_redacted("Dedup replace history cleanup error:", e)

    # Always announce the swap: without the row the UI never learns the file
    # died and its log card lingers (fallback path in the master-relative
    # form the front-end cards carry). A no-match emission is harmless.
    emit_fp = stored_path if stored_path else os.path.relpath(old_path, _master_folder())
    _cfg["socketio"].emit("image_deleted", {
        "id": removed_id, "filename": fn, "filepath": emit_fp,
    })


shared.dedup_replaced_hook = _dedup_replaced_cleanup
shared.history_delete_hook = DatabaseManager.remove_image_history_by_filepath


def _thumb_alpha_hint(full):
    """Cheap alpha probe from the image/stream header (no pixel decode).
    Memoized per stat-version in-process; the .json sidecar persists it across
    restarts. False on unreadable files — a broken header also defeats
    generation and falls through to the error path."""
    contained = _contained_path(full)
    if contained is None:
        return False
    ext = os.path.splitext(full)[1].lower()
    if ext in (".jpg", ".jpeg"):
        return False
    try:
        st = os.stat(contained)
        memo_key = (full, st.st_mtime_ns, st.st_size)
    except OSError:
        return False
    cached = _alpha_hint_cache.get(memo_key)
    if cached is None:
        probed = False
        if ext in _cfg["ext_image"] and ext != ".jxl":
            try:
                with Image.open(contained) as im:
                    cached = "A" in im.getbands() or "transparency" in im.info
                probed = True
            except Exception:
                probed = False
        if not probed:
            try:
                # merged probe: dims+pix_fmt in one ffprobe, shared
                # with _fast_image_dimensions' fallback
                fmt = _probe_stream(contained)[1]
                # pal8 carries GIF/PNG-8 transparency through the palette
                cached = fmt.startswith(
                    ("rgba", "bgra", "argb", "abgr", "ya", "yuva", "gbrap", "pal8"))
            except FileNotFoundError:
                try:
                    with Image.open(contained) as im:
                        cached = "A" in im.getbands() or "transparency" in im.info
                except Exception:
                    cached = False
            except Exception:
                cached = False
        if len(_alpha_hint_cache) >= _ALPHA_HINT_MAX:
            _alpha_hint_cache.clear()
        _alpha_hint_cache[memo_key] = cached
    return cached


def _thumb_source_version(full):
    contained = _contained_path(full)
    if contained is None:
        raise OSError(f"Refusing to stat untrusted path: {full!r}")
    st = os.stat(contained)
    return [st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def _write_thumb_hint(full, suffix, version):
    """Raw hint write; caller holds the path lock (and, on publish,
    the stamp guard) so hint and thumb land as one unit."""
    from core.atomic_io import write_json
    try:
        write_json(_thumb_cache_path(full, ".json"), {
            "version": version, "suffix": suffix}, backup=False)
    except OSError:
        pass  # A missing hint may cost a header probe, never a thumbnail.


def _remember_thumb_kind(full, suffix, version=None):
    # `version` is the source identity the thumb was generated from,
    # captured before generation. Re-statting here blessed old pixels
    # with a replaced source's version — stale forever, because the
    # hint then matched the new source. Callers that did not generate
    # (suffix guesses in _thumb_want) leave it None and stamp current.
    with _thumb_path_lock(full):
        if version is None:
            try:
                version = _thumb_source_version(full)
            except OSError:
                return
        _write_thumb_hint(full, suffix, version)


def _thumb_want_fast(full, bucket=THUMB_PX):
    """Disk/json-only want decision: NEVER decodes the source (no alpha
    probe). None when undecidable without a probe — the calling route then
    decides whether to probe (generation) or fast-fail (serving)."""
    import json
    try:
        with open(_thumb_cache_path(full, ".json"), encoding="utf-8") as stream:
            hint = json.load(stream)
        suffix = hint.get("suffix")
        if suffix in (".png", ".jpg") and hint.get("version") == _thumb_source_version(full):
            return _bucket_path(full, suffix, bucket), "image/png" if suffix == ".png" else "image/jpeg"
        # hint exists but disagrees with the source (edited/replaced):
        # the disk thumb is stale — fall through to _thumb_want, which
        # drops it and regenerates, instead of fast-serving old pixels
        # via the video/PNG guesses below
        return None
    except FileNotFoundError:
        pass  # legacy entry, no hint: the guesses below still apply
    except (OSError, ValueError, AttributeError):
        return None  # unreadable/corrupt hint: regenerate, don't guess
    if os.path.splitext(full)[1].lower() in _cfg["ext_video"]:
        return _bucket_path(full, ".jpg", bucket), "image/jpeg"
    if os.path.isfile(_bucket_path(full, ".png", bucket)):
        return _bucket_path(full, ".png", bucket), "image/png"
    return None


def _thumb_want(full, bucket=THUMB_PX):
    # Serialized per source: the stale branch below deletes files, and
    # unlocked it raced publish — a reader holding a stale-hint verdict
    # deleted the fresh thumb+hint another thread had just written.
    with _thumb_path_lock(full):
        return _thumb_want_locked(full, bucket)


def _thumb_want_locked(full, bucket=THUMB_PX):
    """Restore the cached format without opening the source on every launch.

    Old JPEG thumbnails still get a one-time alpha check, so legacy flattened
    transparent sources regenerate as PNG. Hints expire if the source changes:
    a mismatch (edited source) or a missing hint (legacy entry, renames never
    got one) drops the on-disk files so nobody serves stale pixels.
    Caller holds the per-path lock (see _thumb_want)."""
    import json
    try:
        with open(_thumb_cache_path(full, ".json"), encoding="utf-8") as stream:
            hint = json.load(stream)
        trusted = hint.get("suffix") in (".png", ".jpg") and \
            hint.get("version") == _thumb_source_version(full)
    except (OSError, ValueError, AttributeError):
        trusted = False
    if not trusted and any(os.path.isfile(_bucket_path(full, ext, b))
                           for b in THUMB_BUCKETS
                           for ext in (".json", ".png", ".jpg")):
        _remove_stale_thumb(full)
    try:
        with open(_thumb_cache_path(full, ".json"), encoding="utf-8") as stream:
            suffix = json.load(stream).get("suffix")
    except (OSError, ValueError, AttributeError):
        suffix = None
    if suffix in (".png", ".jpg"):
        return _bucket_path(full, suffix, bucket), "image/png" if suffix == ".png" else "image/jpeg"
    if os.path.splitext(full)[1].lower() in _cfg["ext_video"]:
        suffix = ".jpg"
    elif os.path.isfile(_bucket_path(full, ".png", bucket)):
        suffix = ".png"  # Only alpha-preserving thumbnails use this suffix.
    else:
        # A fresh (never-cached) source is about to be generated anyway —
        # probing alpha here decodes the whole file (pillow_jxl decodes at
        # open). Skip it: _cached_thumb derives alpha during generation, and
        # the serving routes re-derive the want after that writes the hint.
        suffix = None
    if suffix is None:
        return None, None
    _remember_thumb_kind(full, suffix)
    return _bucket_path(full, suffix, bucket), "image/png" if suffix == ".png" else "image/jpeg"


def _preserve_converted_thumb(before, after):
    """Carry a ready thumbnail to the converted path without decoding pixels."""
    try:
        # Do not open an uncached source just to decide that there is no cache.
        if not any(os.path.isfile(_thumb_cache_path(before, ext)) for ext in (".png", ".jpg")):
            return
        cached, _mime = _thumb_want(before)
        if not cached or not os.path.isfile(cached):
            return
        suffix = os.path.splitext(cached)[1]
        # Publish through the same stamp+version gate as generation:
        # an eviction of `after` (or its replacement) during the copy
        # must not be undone by this carry-over, and the hint must
        # carry the version captured now, not a later re-stat.
        stamp = _thumb_stamps.begin(_thumb_key(after))
        try:
            version = _thumb_source_version(after)
            with open(cached, "rb") as fh:
                data = fh.read()
            _thumb_cache_write(data, suffix, after,
                               stamp=stamp, version=version)
        finally:
            _thumb_stamps.end(_thumb_key(after))
    except OSError:
        pass  # Cache failure must not break a verified image conversion.


def _generate_thumb_bytes(full, px=THUMB_PX):
    """(bytes, cache_ext, mime): px thumb. Prefers one ffmpeg pass
    (no in-process decode, so a huge source costs a bounded child instead
    of a resident frame) and falls back to Pillow when ffmpeg is absent or
    fails. PNG (alpha kept, palette transparency included) for transparent
    sources; JPEG otherwise."""
    contained = _contained_path(full) if full else None
    if contained is None:
        raise RuntimeError(f"Refusing to thumbnail untrusted path: {full!r}")
    full = contained
    # bare startswith: CodeQL path/command barrier at the sinks below
    root = _allowed_base(full)
    if root is None or not full.startswith(root + os.sep):
        raise RuntimeError(f"Refusing to thumbnail untrusted path: {full!r}")
    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    ext = os.path.splitext(full)[1].lower()
    if ext in _cfg["ext_video"]:
        # VA-API decode + GPU scale measured ~45% faster than software for
        # 4K H.264 first-frame extraction; falls back to the software chain
        # unchanged when the hardware path is unavailable or fails
        endargs = ["-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"]
        vf_soft = f"scale={px}:{px}:force_original_aspect_ratio=decrease,pad={px}:{px}:(ow-iw)/2:(oh-ih)/2"
        cmd_soft = ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe", "-threads", "1", "-filter_threads", "1",
                    "-y", "-i", "pipe:0", "-vframes", "1", "-ss", "0", "-vf", vf_soft, *endargs]
        if sys.platform.startswith("linux"):
            try:
                with open(full, "rb") as fh:
                    proc = _run_media_file_input(
                        ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
                         "-threads", "1", "-filter_threads", "1",
                         "-hwaccel", "vaapi", "-hwaccel_output_format", "vaapi",
                         "-y", "-i", "pipe:0", "-vframes", "1", "-ss", "0",
                         "-vf", f"scale_vaapi=w={px}:h={px}:force_original_aspect_ratio=decrease,"
                         f"hwdownload,format=nv12,format=yuvj420p",
                         *endargs], fh,
                        capture_output=True, timeout=10, check=False,
                        creationflags=no_window)
                if proc.returncode == 0 and proc.stdout:
                    return proc.stdout, ".jpg", "image/jpeg"
            except Exception:
                pass  # documented VAAPI probe: hardware decode unavailable on this system
        with open(full, "rb") as fh:
            proc = _run_media_file_input(cmd_soft, fh, capture_output=True, timeout=10,
                                  check=False, creationflags=no_window)
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout, ".jpg", "image/jpeg"
        raise RuntimeError("ffmpeg frame extraction failed")
    def _pillow_thumb():
        # Isolated decode first (media sandbox child); local PIL fallback.
        fd, tmp = tempfile.mkstemp(prefix=".thumb-", suffix=".tmp")
        os.close(fd)
        try:
            res = media_sandbox.run_media_python(
                "thumb", {"src": full, "out": tmp, "thumb_px": px}, timeout=120)
            validated = _validated_sandbox_ext(res) if res and res.get("ok") else None
            if validated is not None:
                with open(tmp, "rb") as fh:
                    return fh.read(), validated[0], validated[1]
        except Exception:
            pass
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        if not media_sandbox.inprocess_decode_allowed():
            raise RuntimeError(
                "media sandbox failed; in-process decode refused "
                "(set REM_DL_ALLOW_INPROCESS_DECODE=1 to opt in)")
        return _pillow_thumb_local()

    def _pillow_thumb_local():
        try:
            if ext == ".jxl" and pillow_jxl is not None:
                with _decode_gate(full), open(full, "rb") as fh:
                    source = jxl_fast.decode_jxl_image(
                        fh.read(), px,
                        num_threads=_JXL_DISPLAY_DECODE_THREADS,
                        max_pixels=None if _inprocess_opt_in() else MAX_INPROCESS_PIXELS)
                if source is None:
                    raise RuntimeError("animated JXL")
                ctx = source
            else:
                ctx = Image.open(full)
            with _decode_gate(full), ctx as source:
                if not _inprocess_decode_allowed(source.size[0], source.size[1]):
                    raise RuntimeError("image exceeds the in-process pixel cap")
                img = source
                try:
                    orientation = img.getexif().get(0x0112)
                except Exception:
                    orientation = None
                alpha = "A" in img.getbands() or "transparency" in img.info
                # draft before load (aspect box), transpose the small
                # frame after: transposing first fully decoded the
                # source and made draft a no-op
                jxl_fast.draft_decode(img, px)
                # downscale before convert: no full-frame convert copy
                img = jxl_fast.downscale(img, px)
                if orientation not in (None, 1):
                    img = jxl_fast.apply_orientation(img, orientation)
                if alpha:
                    if img.mode != "RGBA":
                        img = img.convert("RGBA")
                    buf = io.BytesIO()
                    img.save(buf, format="PNG", compress_level=1)
                    return buf.getvalue(), ".png", "image/png"
                if img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=82)
                return buf.getvalue(), ".jpg", "image/jpeg"
        finally:
            _trim_decode_heap()

    if ext == ".jxl":
        # Embedded-JPEG draft / single-pass native decode in the
        # sandboxed worker; alpha is decided from the decoded image
        # there, so no ffprobe spawn and no ffmpeg full decode.
        try:
            return _pillow_thumb()
        except Exception:
            pass  # fall through to ffmpeg/PIL below
    # Route by pixels, not bytes: a >12MiB JPEG is usually just a
    # high-quality 24MP file the worker draft-decodes in ~100ms,
    # while ffmpeg full-decodes it through a pipe; a 2MiB flat
    # 100MP PNG is the reverse (worker materialises the frame,
    # ffmpeg scales streaming). JPEG always worker-first (draft
    # decode is bounded at any pixel count); other formats worker
    # up to the pixel-buffer cap, ffmpeg beyond it. Unknown dims
    # keep the ffmpeg-first order below.
    dims = _fast_image_dimensions(full, ext) if ext != ".jxl" else None
    worker_first = ext in (".jpg", ".jpeg") or (
        dims is not None
        and dims[0] * dims[1] <= _THUMB_WORKER_MAX_PIXELS)
    if worker_first:
        try:
            return _pillow_thumb()
        except Exception:
            pass

    # image: one ffmpeg pass (alpha sources keep PNG), isolating large/JXL decodes
    vf = (f"scale={px}:{px}:force_original_aspect_ratio=decrease"
          ":flags=lanczos")
    if _thumb_alpha_hint(full):
        codec, thumb_ext, mime = (["-f", "image2pipe", "-vcodec", "png", "pipe:1"],
                                  ".png", "image/png")
    else:
        codec, thumb_ext, mime = (["-f", "image2pipe", "-vcodec", "mjpeg",
                                   "-q:v", "4", "pipe:1"], ".jpg", "image/jpeg")
    proc = None
    with _thumb_child_slot:
        try:
            with open(full, "rb") as fh:
                proc = _run_media_file_input(
                    ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe", "-y", "-i", "pipe:0", "-vframes", "1",
                     "-vf", vf, *codec], fh, capture_output=True, timeout=120,
                    check=False, creationflags=no_window)
        except FileNotFoundError:
            proc = None
    if proc is not None and proc.returncode == 0 and proc.stdout:
        return proc.stdout, thumb_ext, mime
    # Pillow fallback when ffmpeg is not installed (e.g. stock Windows) or fails
    return _pillow_thumb()


_BIG_SOURCE_BYTES = 12 * 1024 * 1024
# Thumb routing cap (pixels, not bytes — see _generate_thumb_bytes):
# matches the float pixel-buffer cap; beyond it ffmpeg's streaming
# scale beats materialising the frame in the PIL worker.
_THUMB_WORKER_MAX_PIXELS = 64 * 1024 * 1024
_big_decode_slot = threading.Semaphore(1)
_thumb_child_slot = threading.Semaphore(2)


def _decode_gate(full):
    # Path trust boundary: decodes are the expensive/unsafe operation, so
    # refuse anything outside the master + extra gallery roots outright.
    real = _contained_path(full)
    root = _allowed_base(real) if real else None
    if real is None or root is None or not real.startswith(root + os.sep):
        raise OSError(f"Refusing to decode untrusted path: {full!r}")
    try:
        big = os.path.getsize(real) > _BIG_SOURCE_BYTES
    except OSError:
        big = False
    return _big_decode_slot if big else contextlib.nullcontext()


def _trim_decode_heap():
    """A 79MP JXL decode peaks ~700MB (raw frame held twice by pillow_jxl and
    PIL, ~9 bytes/px); glibc keeps that arena resident so the RSS ratchets
    toward GBs over a browsing session. Hand freed blocks back to the OS after
    each decode (Linux-only; no-op elsewhere)."""
    if _libc is None:
        return
    try:
        _libc.malloc_trim(0)
    except Exception:
        pass


def _cap_malloc_arenas():
    """Python threads each get their own 64MB glibc arena, so a few concurrent
    decodes fragment the heap and RSS never comes back down. Two arenas keep
    the post-decode floor near the idle baseline."""
    if _libc is None:
        return
    try:
        _libc.mallopt(-8, 2)  # M_ARENA_MAX
    except Exception:
        pass


def _thumb_cache_write(data, thumb_ext, full, bucket=THUMB_PX,
                       stamp=None, version=None):
    """Atomic disk write + versioned hint for a freshly generated thumb.

    With `stamp`/`version` (captured before generation) the publish is
    gated: an eviction/stale-invalidate during generation, or a source
    replaced under the generator, discards the bytes instead of
    publishing old pixels under the new source's hint. Returns the
    cache path, or None when discarded. The stamp guard is held across
    check+replace+hint so eviction either is seen here or deletes the
    published pair afterwards — never interleaves between them."""
    cache_path = _bucket_path(full, thumb_ext, bucket)
    tmp = f"{cache_path}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        with _thumb_path_lock(full), _thumb_stamps.guard:
            if stamp is not None and \
                    _thumb_stamps.current_locked(_thumb_key(full)) != stamp:
                return None
            if version is not None:
                try:
                    current = _thumb_source_version(full)
                except OSError:
                    return None  # source vanished mid-generation
                if current != version:
                    return None
            else:
                try:
                    version = _thumb_source_version(full)
                except OSError:
                    version = None
            os.replace(tmp, cache_path)
            if version is not None:
                _write_thumb_hint(full, thumb_ext, version)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    _prune_generated_caches()
    return _bucket_path(full, thumb_ext, bucket)


def _dedup_shared_decode_thumb(path, _source):
    """Rescan hook: the dedup job just decoded `path` — persist a thumbnail for
    it if none exists. Generation is one ffmpeg pass (no second in-process
    decode), so the caller's decode is not reused. Goes through
    _cached_thumb: the old existence-only check treated a stale thumb
    as done forever, and generating outside the per-bucket lock
    stampeded against route requests for the same file."""
    want, _mime = _thumb_want(path)
    if want and os.path.isfile(want):
        return
    _cached_thumb(path)


# Generation coalescing (Gwenview ThumbnailGenerator cancel/coalesce
# policy): the gallery route already joins the warm pool's shared job,
# but redirect_to_thumb and bucket requests called _cached_thumb
# directly — two concurrent misses decoded the same source twice.
# One per-(path,bucket) lock; waiters re-check the cache and serve
# the winner's file. Weak values so the registry cannot grow.
_thumb_gen_locks = weakref.WeakValueDictionary()
_thumb_gen_guard = threading.Lock()


def _thumb_gen_lock(full, bucket):
    with _thumb_gen_guard:
        return _thumb_gen_locks.setdefault((full, bucket), threading.Lock())


def _cached_thumb(full, bucket=THUMB_PX):
    """THUMB_PX thumb on disk under thumb_cache — survives restarts, nothing in
    RAM. The disk thumb is trusted only through the versioned hint: legacy
    entries and edited sources regenerate, not serve stale. Exceptions aren't
    cached, so a mid-download read retries next request. Returns
    (cache_path, mime); .png and .jpg caches never collide on one key."""
    cache_path, mime = _thumb_want(full, bucket)
    if cache_path and os.path.isfile(cache_path):
        return cache_path, mime
    with _thumb_gen_lock(full, bucket):
        # A publish can be discarded when the source was replaced (or
        # the cache evicted) mid-generation; regenerate against the
        # current source instead of serving the old pixels. Bounded:
        # a source being rewritten continuously fails this request
        # (exceptions aren't cached, the next request retries).
        for _attempt in range(3):
            cache_path, mime = _thumb_want(full, bucket)
            if cache_path and os.path.isfile(cache_path):
                return cache_path, mime
            stamp = _thumb_stamps.begin(_thumb_key(full))
            try:
                version = _thumb_source_version(full)
                data, thumb_ext, mime = _generate_thumb_bytes(full, bucket)
                cache_path = _thumb_cache_write(
                    data, thumb_ext, full, bucket,
                    stamp=stamp, version=version)
            finally:
                _thumb_stamps.end(_thumb_key(full))
            if cache_path is not None:
                return cache_path, \
                    "image/jpeg" if thumb_ext == ".jpg" else "image/png"
        raise RuntimeError("thumbnail source kept changing during generation")


def _remove_stale_thumb(full):
    """Invalidate unusable thumb entries for `full` — only when a hint exists
    but disagrees with the source, or a legacy file sits with no hint.
    Stamps the generation first so an in-flight generator for the old
    source cannot publish over the invalidation; deletes under the
    per-path lock (re-entrant: _thumb_want already holds it)."""
    _thumb_stamps.invalidate(_thumb_key(full))
    with _thumb_path_lock(full):
        for bucket in THUMB_BUCKETS:
            for thumb_ext in (".json", ".png", ".jpg"):
                try:
                    p = _bucket_path(full, thumb_ext, bucket)
                    if os.path.isfile(p):
                        os.remove(p)
                except OSError:
                    pass


# gallery page returns, then the browser starts asking for its thumbs —
# generate them onto disk here first with a bounded background pool, so
# browser requests share existing work and hit the cache instead of
# paying ~100-300ms of PNG decode each. Failures aren't cached, so the
# browser request still retries.
_thumb_warm_pool = ThreadPoolExecutor(max_workers=min(2, max(2, (os.cpu_count() or 4) // 2)), thread_name_prefix="thumbwarm")
# own pool: a remux can run minutes (ffmpeg timeout), never block thumb workers
_preview_warm_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="previewwarm")
# in-flight thumb decodes: warm pool + the 6 browser connections hit the same
# page seconds apart — without this, every PNG is decoded twice per fresh page
_thumb_inflight = {}
_thumb_inflight_lock = threading.RLock()
_preview_inflight = {}
_preview_inflight_lock = threading.RLock()

def _warm_preview(full):
    try:
        _cfg["background_mute_hold"]()  # image opens own the box first
        preview_path(full, _preview_cache_dir())
    except Exception as e:
        print_redacted("Preview remux failed:", full, e)


def _queue_thumb_warm(full, background=False):
    return submit_shared(_thumb_warm_pool, _thumb_inflight,
                         _thumb_inflight_lock, full, _warm_thumb,
                         max_pending=32 if background else None)


def _queue_preview_warm(full):
    return submit_shared(_preview_warm_pool, _preview_inflight,
                         _preview_inflight_lock, full, _warm_preview,
                         max_pending=8)


def _warm_thumb(full):
    try:
        _cfg["background_mute_hold"]()  # image opens own the box first
        _cached_thumb(full)
    except Exception:
        pass
    # Audio probes/remuxes belong to the separate preview pool. Thumbnail
    # requests must never wait for minutes of preview work.


def warm_page_thumbs(images):
    for img in images:
        fp = img.get("filepath")
        if fp:
            afp = os.path.join(_master_folder(), fp)
            _queue_thumb_warm(afp, background=True)
            # Video conversion starts on hover, not for every search result.


def _send_thumb(cache_path, mimetype: str | None = "image/jpeg"):
    """Serve the disk-cached THUMB_PX thumb. no-cache: the browser keeps the copy
    but revalidates, so a deleted source 404s instead of showing a ghost."""
    _touch_cache(cache_path)
    resp = send_file(cache_path, mimetype=mimetype, conditional=True)
    resp.headers["Cache-Control"] = "private, no-cache"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return resp


def _serve_stale_thumb(full):
    """Deleted-source fallback: any existing thumb (old JPEG included) still
    beats a broken icon."""
    for path, mime in ((_thumb_cache_path(full, ".png"), "image/png"),
                       (_thumb_cache_path(full, ".jpg"), "image/jpeg")):
        if os.path.exists(path):
            return _send_thumb(path, mime)
    return "Image was deleted", 404


def redirect_to_thumb(full_path):
    contained = _contained_path(full_path)
    if contained is None:
        return "Forbidden", 403
    full_path = contained
    try:
        if os.path.isfile(full_path):
            hit = _thumb_want_fast(full_path)
            if hit and os.path.exists(hit[0]):
                return _send_thumb(hit[0], hit[1])
            # never stall a browser connection behind an open: miss during
            # mute answers at once; the viewer's card re-requests later
            if _cfg["viewer_mute_active"]():
                resp = make_response("", 503)
                resp.headers["Retry-After"] = "2"
                return resp
            want, mime = _thumb_want(full_path)
            if want and os.path.exists(want):
                return _send_thumb(want, mime)
            _cfg["background_mute_hold"]()  # an open image owns the decode cores first
            path, mime = _cached_thumb(full_path)
        else:
            return _serve_stale_thumb(full_path)
        return _send_thumb(path, mime)
    except Exception:
        return "Thumbnail generation failed", 415


# --- Float pixel buffer (deep/wide/HDR viewer path) ------------------
# Browsers truncate 16-bit PNG decode to 8 bits and tone-map HDR
# inside <img>, so deep/wide/HDR stills bypass browser decode: the
# server decodes in a sandbox child and ships float16 planar pixels
# (G,B,R,A planes, Display-P3 primaries) the frontend puts straight
# into its float16 canvas. Plain sRGB 8-bit returns None and keeps
# the exact <img> path. Full-size buffers cap at 64 MP / 16384 px
# (the existing GPU raster budget); past that the fit-size buffer
# still serves and deep zoom keeps the tiled <img> path.

PIXEL_MAX_PIXELS = 64 * 1024 * 1024
PIXEL_MAX_DIM = 16384


def _pixel_cache_path(full, long_edge, stat_info=None):
    if stat_info is None:
        st = os.stat(full)
        size, mtime_ns = st.st_size, st.st_mtime_ns
    else:
        mtime_ns, size = stat_info
    identity = (f"pixels-v1:{os.path.realpath(full)}:{size}:{mtime_ns}"
                f":{int(long_edge)}")
    return os.path.join(
        _display_cache_dir(),
        hashlib.sha256(identity.encode()).hexdigest()[:24] + "-px")


def _is_animated_source(contained, ext):
    """Header sniff mirroring the frontend: animated rasters keep the
    live <img> path, never a frozen float frame."""
    if ext in (".gif", ".apng"):
        return True
    if ext not in (".png", ".webp", ".avif", ".jxl"):
        return False
    try:
        with open(contained, "rb") as fh:
            head = fh.read(64 * 1024)
    except OSError:
        return False
    if ext == ".png":
        o = 8
        while o + 8 <= len(head):
            length = int.from_bytes(head[o:o + 4], "big")
            ctype = head[o + 4:o + 8]
            if ctype == b"acTL":
                return True
            if ctype in (b"IDAT", b"IEND") or length > len(head):
                return False
            o += 12 + length
        return False
    if ext == ".webp":
        return b"ANIM" in head or b"ANMF" in head
    if ext == ".avif":
        return b"avis" in head[:64]
    # JXL: PIL/plugin frame count is a decode; the worker/ffmpeg paths
    # check n_frames, and the frontend sniff already gated the open.
    return False


_ZSCALE_PRIMARIES = {
    "bt709": "bt709", "smpte432": "smpte432", "bt2020": "bt2020",
    "smpte431": "smpte431", "smpte428": "smpte428", "film": "film",
    "bt470m": "bt470m", "bt470bg": "bt470bg", "jedec-p22": "jedec-p22",
}
_ZSCALE_TRANSFER = {
    "smpte2084": "smpte2084", "arib-std-b67": "arib-std-b67",
    "iec61966-2-1": "iec61966-2-1", "bt709": "bt709",
    "linear": "linear", "bt2020-10": "bt2020-10",
    "bt2020-12": "bt2020-12", "smpte170m": "smpte170m",
    "bt470m": "bt470m", "bt470bg": "bt470bg",
}
# ICC primaries (D50 PCS chromaticities are close to xy) -> zscale name
# + expected TRC kind; anything else goes through the float ICC path.
_ICC_KNOWN = (
    ("bt709", ((0.640, 0.330), (0.300, 0.600), (0.150, 0.060)), "srgb"),
    ("smpte432", ((0.680, 0.320), (0.265, 0.690), (0.150, 0.060)), "srgb"),
    ("bt2020", ((0.708, 0.292), (0.170, 0.797), (0.131, 0.046)), "bt2020"),
    ("jedec-p22", ((0.640, 0.330), (0.210, 0.710), (0.150, 0.060)), "gamma2.2"),
)


def _icc_zscale_route(profile):
    """(primaries, transfer) when zscale can carry this ICC exactly,
    else None (float ICC conversion in the worker)."""
    from core import color as _color
    primaries = _color.icc_primaries(profile)
    spec = _color.icc_float_spec(profile)
    if primaries is None or spec is None:
        return None
    for name, known, trc in _ICC_KNOWN:
        if not all(abs(px - qx) < 0.03 and abs(py - qy) < 0.03
                   for (px, py), (qx, qy) in zip(primaries, known)):
            continue
        trc_spec = spec[1][0]
        if trc == "srgb" and trc_spec[0] in ("para", "table"):
            return name, "iec61966-2-1"
        if trc == "gamma2.2" and trc_spec[0] == "gamma" \
                and abs(trc_spec[1] - 2.2) < 0.05:
            return name, "bt470m"
        if trc == "bt2020":
            return name, "bt2020-10"
        return None
    return None


# PNG chunk probe: IHDR/cICP/cLLI/mDCv answer everything _pixel_classify
# used to spawn ffprobe for (dims, pix_fmt, primaries/transfer/matrix/
# range, HDR mastering/CLL). Codes are the H.273 values cICP carries.
_PNG_CICP_PRIMARIES = {1: "bt709", 4: "bt470m", 5: "bt470bg", 6: "smpte170m",
                       8: "film", 9: "bt2020", 10: "smpte428",
                       11: "smpte431", 12: "smpte432", 22: "jedec-p22"}
_PNG_CICP_TRANSFER = {1: "bt709", 4: "bt470m", 5: "bt470bg", 6: "smpte170m",
                      8: "linear", 13: "iec61966-2-1", 14: "bt2020-10",
                      15: "bt2020-12", 16: "smpte2084", 18: "arib-std-b67"}
_PNG_CICP_MATRIX = {0: "gbr", 1: "bt709", 5: "bt470bg", 6: "smpte170m",
                    9: "bt2020nc", 10: "bt2020c"}
_PNG_PIX_FMT = {(0, 8): "gray", (0, 16): "gray16be", (2, 8): "rgb24",
                (2, 16): "rgb48be", (3, 8): "pal8", (4, 8): "ya8",
                (4, 16): "ya16be", (6, 8): "rgba", (6, 16): "rgba64be"}


def _png_probe(contained, allow_chrm=False):
    """(probe_tuple, hdr_meta) from PNG chunks, or None to fall back to
    ffprobe (malformed header, unknown cICP code, or a bare cHRM whose
    primaries only ffprobe used to name). Seeks over chunk payloads —
    a multi-MB iCCP before IDAT is never read."""
    try:
        with open(contained, "rb") as fh:
            if fh.read(8) != b"\x89PNG\r\n\x1a\n":
                return None
            dims = None
            fmt = transfer = primaries = space = color_range = ""
            hdr_meta = {}
            saw_chrm = saw_cicp = False
            for _ in range(4096):
                header = fh.read(8)
                if len(header) < 8:
                    return None
                length = int.from_bytes(header[:4], "big")
                ctype = header[4:8]
                if ctype in (b"IDAT", b"IEND"):
                    break
                if length > 256 * 1024 * 1024:
                    return None
                if ctype in (b"IHDR", b"cICP", b"cLLI", b"mDCv") \
                        and length > 1024:
                    return None  # fixed-size chunks; never read a lie
                if ctype == b"IHDR" and length >= 10:
                    data = fh.read(length)
                    if len(data) < 10:
                        return None
                    dims = (int.from_bytes(data[0:4], "big"),
                            int.from_bytes(data[4:8], "big"))
                    fmt = _PNG_PIX_FMT.get((data[9], data[8]), "")
                    fh.seek(4, 1)  # CRC
                elif ctype == b"cICP" and length >= 4:
                    data = fh.read(length)
                    if len(data) < 4:
                        return None
                    saw_cicp = True
                    primaries = _PNG_CICP_PRIMARIES.get(data[0], "")
                    transfer = _PNG_CICP_TRANSFER.get(data[1], "")
                    space = _PNG_CICP_MATRIX.get(data[2], "")
                    if not (primaries and transfer and space):
                        return None  # unknown code: ffprobe names it
                    color_range = "pc" if data[3] else "tv"
                    fh.seek(4, 1)
                elif ctype == b"cLLI" and length >= 8:
                    data = fh.read(length)
                    if len(data) < 8:
                        return None
                    # uint32 in 0.0001 cd/m2
                    cll = int.from_bytes(data[0:4], "big") / 10000
                    fall = int.from_bytes(data[4:8], "big") / 10000
                    if cll > 0:
                        hdr_meta["max_cll_nits"] = round(cll)
                    if fall > 0:
                        hdr_meta["max_fall_nits"] = round(fall)
                    fh.seek(4, 1)
                elif ctype == b"mDCv" and length >= 24:
                    data = fh.read(length)
                    if len(data) < 24:
                        return None
                    peak = int.from_bytes(data[16:20], "big") / 10000
                    if peak > 0:
                        hdr_meta["mastering_peak_nits"] = round(peak)
                    fh.seek(4, 1)
                else:
                    if ctype == b"cHRM":
                        saw_chrm = True
                    fh.seek(length + 4, 1)
            if dims is None or (saw_chrm and not saw_cicp and not allow_chrm):
                return None
            return (dims, fmt, transfer, primaries, space,
                    color_range), hdr_meta
    except OSError:
        return None


def _pixel_classify(full):
    """Routing dict for the float buffer, or None for plain sRGB
    8-bit / animated / video (the <img> path stays exact there)."""
    contained = _contained_path(full)
    if contained is None:
        return None
    ext = os.path.splitext(contained)[1].lower()
    if ext in _cfg["ext_video"] or ext not in _cfg["ext_image"]:
        return None
    if _is_animated_source(contained, ext):
        return None
    wide, deep, _p3, hdr = _display_color_hint(contained)
    gainmap = hdr and ext in (".jpg", ".jpeg")
    if not (wide or deep or hdr):
        return None
    dims = _fast_image_dimensions(contained, ext)
    profile = None
    orientation = None
    if ext != ".jxl":
        try:
            with Image.open(contained) as im:
                profile = im.info.get("icc_profile")
                if getattr(im, "n_frames", 1) > 1:
                    return None
                try:
                    orientation = im.getexif().get(0x0112)
                except Exception:
                    orientation = None
                if dims is None:
                    dims = im.size
        except Exception:
            pass
    probe = (None, "", "", "", "", "")
    png_hdr_meta = None
    if ext == ".png":
        # IHDR/cICP already answered; spawning ffprobe per PNG open
        # gated first paint on a process spawn for plain sRGB files.
        # allow_chrm with an ICC: the ICC route owns primaries, so a
        # bare cHRM beside it needs no ffprobe naming either.
        parsed = _png_probe(contained, allow_chrm=bool(profile))
        if parsed is not None:
            probe, png_hdr_meta = parsed
        else:
            probe = _probe_stream(contained)
        if dims is None:
            dims = probe[0]
    elif ext in (".avif", ".jxl", ".tif", ".tiff"):
        probe = _probe_stream(contained)
        if dims is None:
            dims = probe[0]
    if not dims or dims[0] <= 0 or dims[1] <= 0:
        return None
    natural = dims
    if orientation in (5, 6, 7, 8):
        natural = (dims[1], dims[0])
    return {
        "path": contained, "ext": ext, "wide": wide, "deep": deep,
        "hdr": hdr, "gainmap": gainmap, "dims": dims,
        "natural": natural, "profile": profile,
        "primaries": probe[3], "transfer": probe[2],
        "space": probe[4], "range": probe[5], "pix_fmt": probe[1],
        "hdr_meta": (png_hdr_meta if png_hdr_meta is not None
                     else _probe_hdr_meta(contained)) if hdr else {},
    }


def _pixel_target_dims(natural, long_edge):
    w, h = natural
    if not long_edge or max(w, h) <= long_edge:
        return w, h
    scale = long_edge / max(w, h)
    return max(1, round(w * scale)), max(1, round(h * scale))


def _write_pixel_meta_tmp(cache_base, meta):
    """Meta staged to a tmp path; make_pixel_buffer replaces it together
    with the .f16 under the stamp guard, so the pair never lands
    half-and-half from two interleaved generations."""
    import json
    tmp = f"{cache_base}.{threading.get_ident()}.json.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(meta, fh)
    return tmp


def _read_pixel_meta(cache_base):
    import json
    try:
        with open(cache_base + ".json", encoding="utf-8") as fh:
            meta = json.load(fh)
        expected = meta["width"] * meta["height"] * 8
        if os.path.getsize(cache_base + ".f16") == expected:
            return meta
    except Exception:
        pass
    return None


def _pixel_via_ffmpeg(info, cache_base, long_edge):
    """zscale conversion to Display-P3 float16 planar. HDR transfers
    (PQ/HLG) convert to linear (100-nit units; frontend scales by
    1.25 to SDR-white=1 and encodes) so highlights >1 survive;
    SDR converts primaries at 16-bit+ precision, never 8-bit."""
    contained = info["path"]
    route = _icc_zscale_route(info["profile"]) if info["profile"] else None
    if info["profile"] and route is None and not info["hdr"]:
        return None  # arbitrary ICC: float conversion in the worker
    primaries_in = (route[0] if route else
                    _ZSCALE_PRIMARIES.get(info["primaries"], "bt709"))
    transfer_in = (route[1] if route else
                   _ZSCALE_TRANSFER.get(info["transfer"],
                                        "iec61966-2-1"))
    if info["hdr"] and transfer_in not in ("smpte2084", "arib-std-b67"):
        return None  # HDR without a known transfer: worker/original
    matrix_in = {"gbr": "gbr", "bt2020nc": "2020_ncl",
                 "bt2020c": "2020_cl", "bt709": "bt709",
                 "smpte170m": "smpte170m"}.get(info["space"], "gbr")
    if info["ext"] in (".avif",) and matrix_in == "gbr":
        matrix_in = "2020_ncl" if primaries_in == "bt2020" else "bt709"
    w, h = _pixel_target_dims(info["natural"], long_edge)
    vf = (f"zscale=w={w}:h={h}:filter=lanczos"
          f":primariesin={primaries_in}:transferin={transfer_in}"
          f":matrixin={matrix_in}"
          f":rangein={'limited' if info['range'] == 'tv' else 'full'}"
          f":primaries=smpte432"
          f":transfer={'linear' if info['hdr'] else 'iec61966-2-1'}"
          f":matrix=gbr:range=full,format=gbrapf16le")
    tmp = f"{cache_base}.{threading.get_ident()}.tmp"
    try:
        # Tmp-file output: the f16 payload (up to ~512MB at the
        # 64MP cap) streams to disk instead of capture_output RAM.
        _prepare_tmp_output(tmp)
        with open(contained, "rb") as fh:
            proc = _run_media_file_input(
                ["ffmpeg", "-nostdin", "-v", "error",
                 "-protocol_whitelist", "file,pipe", "-y", "-i", "pipe:0",
                 "-vf", vf, "-frames:v", "1", "-f", "rawvideo", tmp],
                fh, timeout=180, check=False,
                stdout=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if proc.returncode != 0 or os.path.getsize(tmp) != w * h * 8:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return None
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return None
    meta = {"width": w, "height": h,
            "natural_width": info["natural"][0],
            "natural_height": info["natural"][1],
            "format": "linear-p3-f16" if info["hdr"] else "p3-f16",
            "hdr": bool(info["hdr"]), "wide": bool(info["wide"]),
            "deep": bool(info["deep"]),
            **(info.get("hdr_meta") or {})}
    return tmp, meta  # staged; caller publishes the pair atomically


def _pixel_via_worker(info, cache_base, long_edge, kind):
    tmp = f"{cache_base}.{threading.get_ident()}.tmp"
    res = media_sandbox.run_media_python(
        "pixels", {"src": info["path"], "out": tmp,
                   "long_edge": int(long_edge or 0), "kind": kind},
        timeout=300, fsize_mb=700)
    if not res or not res.get("ok"):
        try:
            os.remove(tmp)
        except OSError:
            pass
        return None
    try:
        if os.path.getsize(tmp) != res["width"] * res["height"] * 8:
            os.remove(tmp)
            return None
    except OSError:
        return None
    meta = {"width": res["width"], "height": res["height"],
            "natural_width": info["natural"][0],
            "natural_height": info["natural"][1],
            "format": res.get("format", "p3-f16"),
            "hdr": bool(info["hdr"]), "wide": bool(info["wide"]),
            "deep": bool(info["deep"]),
            **(info.get("hdr_meta") or {})}
    return tmp, meta  # staged; caller publishes the pair atomically


# One generation per cache base: concurrent viewer opens used to
# stampede the same decode and interleave f16/meta replaces, landing
# one generation's pixels under another's meta. Weak values, no growth.
_pixel_gen_locks = weakref.WeakValueDictionary()
_pixel_gen_guard = threading.Lock()


def _pixel_gen_lock(cache_base):
    with _pixel_gen_guard:
        return _pixel_gen_locks.setdefault(cache_base, threading.Lock())


def make_pixel_buffer(full, long_edge=0):
    """(cache_path, meta) float16 planar buffer for deep/wide/HDR
    stills, or None when the <img> path is correct (plain sRGB
    8-bit, animated, video, over the full-size cap, decode failed).
    Cached on disk beside the display copies."""
    info = _pixel_classify(full)
    if info is None:
        return None
    if not long_edge:
        w, h = info["natural"]
        if w * h > PIXEL_MAX_PIXELS or max(w, h) > PIXEL_MAX_DIM:
            return None
    cache_base = _pixel_cache_path(info["path"], long_edge)
    with _pixel_gen_lock(cache_base):
        if os.path.exists(cache_base + ".f16"):
            meta = _read_pixel_meta(cache_base)
            if meta is not None:
                return cache_base + ".f16", meta
        os.makedirs(_display_cache_dir(), exist_ok=True)
        stamp = _pixel_stamps.begin(cache_base)
        staged = None
        meta_tmp = None
        try:
            if info["ext"] in (".heic", ".heif", ".exr"):
                staged = _pixel_via_worker(info, cache_base, long_edge, "codecs")
            elif info["gainmap"]:
                # imagecodecs bundles libultrahdr; worker tries it first and
                # falls back to our gain-map reconstruction when unavailable
                staged = _pixel_via_worker(info, cache_base, long_edge, "codecs")
                if staged is None:
                    staged = _pixel_via_worker(info, cache_base, long_edge, "gainmap")
            elif info["profile"] and _icc_zscale_route(info["profile"]) is None \
                    and not info["hdr"]:
                staged = _pixel_via_worker(info, cache_base, long_edge, "icc")
            else:
                staged = _pixel_via_ffmpeg(info, cache_base, long_edge)
                if staged is None and not info["hdr"]:
                    staged = _pixel_via_worker(info, cache_base, long_edge, "icc")
            if staged is None:
                return None
            tmp, meta = staged
            meta_tmp = _write_pixel_meta_tmp(cache_base, meta)
            # Publish the pair under the stamp guard: an eviction
            # during the decode either is seen here (discard both) or
            # deletes both after; f16 and meta never split across
            # generations or across an eviction.
            with _pixel_stamps.guard:
                if _pixel_stamps.current_locked(cache_base) != stamp:
                    return None
                os.replace(tmp, cache_base + ".f16")
                os.replace(meta_tmp, cache_base + ".json")
                meta_tmp = None
        finally:
            _pixel_stamps.end(cache_base)
            for leftover in (staged[0] if staged else None, meta_tmp):
                if leftover:
                    try:
                        os.remove(leftover)
                    except OSError:
                        pass
    _prune_generated_caches()
    return cache_base + ".f16", meta
