"""PIL jobs that must not decode untrusted media in the server process.

Verification status: covered by the automated test suite and direct
worker smoke tests (thumb/display_copy/normalize/embed executed
standalone). Live visual verification in the running desktop app is
still pending — see CHANGELOG [Unreleased].

Invoked as: <exe> --media-worker <task>   (see core/media_sandbox.py)
Reads one JSON object from stdin, writes files per args, prints one JSON
result line to stdout. Keep imports lazy (PIL + core.shared only inside
tasks) so the parent import path stays light and the child starts fast.
"""
import json
import os
import sys
import tempfile

# Same pixel ceiling as core.jxl.resources.MAX_PIXELS: a hostile header
# must not make this child allocate an unbounded frame, sandbox or not.
MAX_PIXELS = 160_000_000
# Sources are read/decoded whole; refuse absurd inputs outright instead
# of falling through to a full plugin decode of the same bytes.
MAX_SRC_BYTES = 512 * 1024 * 1024


def _validate_size(size):
    try:
        width, height = int(size[0]), int(size[1])
    except Exception:
        raise ValueError(f"invalid image size {size!r}") from None
    if width <= 0 or height <= 0 or width * height > MAX_PIXELS:
        raise ValueError(f"image size {width}x{height} exceeds pixel cap")
    return width, height


def _save_atomic(image, out, **kwargs):
    """Save via a same-directory temp file + os.replace, so a crash or
    kill mid-save never leaves a partial file at the served path."""
    # mkstemp: unpredictable name, 0600 — replacing an mkstemp'd thumb
    # must not widen it to umask permissions in a shared /tmp.
    fd, tmp = tempfile.mkstemp(
        dir=os.path.dirname(os.path.abspath(out)),
        prefix=os.path.basename(out) + ".tmp-")
    os.close(fd)
    try:
        image.save(tmp, **kwargs)
        os.replace(tmp, out)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def _result(ok, **extra):
    print(json.dumps({"ok": bool(ok), **extra}), flush=True)
    return 0


def _open_image(src, long_edge=None):
    """Open without paying PIL-plugin full-frame JXL decode.

    JXL: core.jxl_fast draft-decodes the embedded JPEG (JPEG-repack)
    or single-pass decodes native files; Image.open() on a JXL
    decodes the whole frame inside _open plus a tobytes() copy.
    Returns None for animated reconstructed JPEGs."""
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    if os.path.getsize(src) > MAX_SRC_BYTES:
        raise ValueError("source file exceeds size cap")
    if str(src).lower().endswith(".jxl"):
        try:
            from core import jxl_fast
            with open(src, "rb") as fh:
                decoded = jxl_fast.decode_jxl_image(
                    fh.read(), long_edge or 2560, num_threads=1,
                    max_pixels=MAX_PIXELS)
        except ValueError as exc:
            if "pixel cap" in str(exc):
                raise  # cap violation: never fall through to full decode
            decoded = None
            _plugin_fallback = True
        except Exception:
            decoded = None
            _plugin_fallback = True
        else:
            _plugin_fallback = False
        if not _plugin_fallback:
            if decoded is not None:
                _validate_size(decoded.size)
            return decoded
    try:
        # pylint: disable-next=unused-import  # import itself registers the plugin
        import pillow_jxl  # noqa: F401  registers the JXL plugin
    except Exception:
        pass
    opened = Image.open(src)
    try:
        _validate_size(opened.size)  # header dims, before any decode
    except Exception:
        opened.close()
        raise
    return opened


def _to_srgb(im):
    """Convert an embedded ICC profile to sRGB, preserving alpha.

    Display copies/thumbs are saved without the source profile; without
    conversion a wide-gamut (Display-P3/AdobeRGB) source displayed
    desaturated until the original swapped in. Runs on the already
    downscaled image, so cost is small. Any failure keeps the pixels
    as-is (previous behaviour) rather than failing the copy.
    """
    profile = im.info.get("icc_profile")
    if not profile:
        return im
    try:
        import io

        from PIL import ImageCms
        alpha = im.getchannel("A") if im.mode in ("RGBA", "LA") else None
        inp = im if im.mode in ("RGB", "L", "CMYK") else im.convert("RGB")
        converted = ImageCms.profileToProfile(
            inp, ImageCms.ImageCmsProfile(io.BytesIO(profile)),
            ImageCms.createProfile("sRGB"), outputMode="RGB")
        if converted is None:
            return im
        if alpha is not None:
            converted.putalpha(alpha)
        return converted
    except Exception:
        return im


def _task_display_copy(args):
    """args: {src, out, long_edge} -> writes out+'.png' or out+'.jpg'."""
    from core import optional_engines
    _le = max(16, min(8192, int(args["long_edge"])))
    if not str(args["src"]).lower().endswith(".jxl"):
        _v = optional_engines.vips_display_copy(args["src"], args["out"], _le)
        if _v is not None:
            return _result(True, ext=_v[0], wide=_v[1], deep=_v[2])
    from core import jxl_fast
    args["long_edge"] = max(16, min(8192, int(args["long_edge"])))
    opened = _open_image(args["src"], args["long_edge"])
    if opened is None:
        return _result(False, reason="animated")
    with opened as src:
        if getattr(src, "n_frames", 1) > 1:
            return _result(False, reason="animated")
        if max(src.size) <= args["long_edge"] and not str(args["src"]).lower().endswith(".jxl"):
            return _result(False, reason="already_small")
        # capture orientation, draft-decode toward the target, and
        # transpose only the downscaled frame: transposing first
        # forced a full-frame load+copy and blocked draft scaling
        try:
            orientation = src.getexif().get(0x0112)
        except Exception:
            orientation = None
        alpha = "A" in src.getbands() or "transparency" in src.info
        jxl_fast.draft_decode(src, args["long_edge"])
        if max(src.size) <= args["long_edge"]:
            # draft-decoded embedded JPEG may already fit; still emit
            # the copy (caller asked because the ORIGINAL is larger)
            im = src
        else:
            # integer-reduce + Lanczos on the small image, convert
            # after: no full-frame resize/convert copies
            im = jxl_fast.downscale(src, args["long_edge"])
        if orientation not in (None, 1):
            im = jxl_fast.apply_orientation(im, orientation)
        from core.color import convert_for_display, is_deep_mode
        if alpha and im.mode != "RGBA" and not is_deep_mode(im.mode):
            im = im.convert("RGBA")
        # Whole-pipeline color: wide-gamut sources become Display-P3
        # (profile embedded), >8-bit sources keep their depth; only
        # plain sRGB 8-bit copies take the JPEG path below.
        im, wide, deep = convert_for_display(im)
        if alpha or wide or deep:
            save_kw = {"format": "PNG", "compress_level": 1}
            if wide and im.info.get("icc_profile"):
                save_kw["icc_profile"] = im.info["icc_profile"]
            _save_atomic(im, args["out"] + ".png", **save_kw)
            return _result(True, ext=".png", wide=wide, deep=deep)
        if im.mode != "RGB":
            im = im.convert("RGB")
        _save_atomic(im, args["out"] + ".jpg", format="JPEG", quality=93, subsampling=0)
        return _result(True, ext=".jpg")


def _task_thumb(args):
    """args: {src, out, thumb_px} -> writes args['out'], returns ext/mime."""
    from core import optional_engines
    _v = optional_engines.vips_thumbnail(
        args["src"], args["out"],
        max(16, min(8192, int(args["thumb_px"]))))
    if _v is not None:
        return _result(True, ext=_v[0], mime=_v[1])
    from core import jxl_fast
    px = max(16, min(8192, int(args["thumb_px"])))
    opened = _open_image(args["src"], px)
    if opened is None:
        return _result(False, reason="animated")
    with opened as source:
        img = source
        try:
            orientation = img.getexif().get(0x0112)
        except Exception:
            orientation = None
        alpha = "A" in img.getbands() or "transparency" in img.info
        # draft BEFORE any load, aspect-shaped: a square box blocks
        # libjpeg scaling on the short side (see jxl_fast.draft_box)
        jxl_fast.draft_decode(img, px)
        img = jxl_fast.downscale(img, px)  # before convert: no full-frame copy
        if orientation and orientation != 1:
            img = jxl_fast.apply_orientation(img, orientation)
        if alpha:
            if img.mode != "RGBA":
                img = img.convert("RGBA")
            _save_atomic(_to_srgb(img), args["out"], format="PNG",
                         compress_level=1)
            return _result(True, ext=".png", mime="image/png")
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        _save_atomic(_to_srgb(img), args["out"], format="JPEG", quality=82)
        return _result(True, ext=".jpg", mime="image/jpeg")


def _task_normalize_png(args):
    """args: {src, out} -> codec.normalize(src) saved as PNG."""
    from core.jxl.codec import normalize
    image = normalize(args["src"])
    _validate_size(image.size)
    _save_atomic(image, args["out"], format="PNG", compress_level=1)
    return _result(True)


def _task_embed(args):
    """args: write_image_metadata kwargs (JSON-safe) -> embeds tags."""
    from core.shared import write_image_metadata
    write_image_metadata(
        args["filepath"], args["tags_list"], args["artists"], args["site"],
        args.get("characters"), args.get("copyrights"),
        args.get("metadata_tags"), args.get("outfits"), args.get("groups"),
        args.get("hair"), args.get("eyes"),
        extra_sites=args.get("extra_sites"))
    return _result(True)




def _f32_bytes_to_f16(values):
    """float32-LE bytes -> float16-LE bytes, byte-identical either way.

    numpy (optional dep) converts a 2560x1707 plane in ~15ms; the
    struct pack/unpack pair took ~440ms of pure Python per plane.
    """
    try:
        import numpy as np
    except ImportError:
        np = None
    if np is not None:
        return np.frombuffer(values, dtype="<f4").astype("<f2").tobytes()
    import struct as _struct
    count = len(values) // 4
    return _struct.pack("<%de" % count,
                        *_struct.unpack("<%df" % count, values))


def _f16_planes_write(out, channels_rgba):
    """Write G,B,R,A float16 planes (the wire format) atomically."""
    g, b, r, a = (channels_rgba[1], channels_rgba[2],
                  channels_rgba[0], channels_rgba[3])
    fd, tmp = tempfile.mkstemp(
        dir=os.path.dirname(os.path.abspath(out)),
        prefix=os.path.basename(out) + ".tmp-")
    try:
        with os.fdopen(fd, "wb") as fh:
            for plane in (g, b, r, a):
                fh.write(_f32_bytes_to_f16(plane.tobytes()))
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _plane_from_u16(raw, size, index, channels=4):
    """One channel of interleaved uint16 raw -> normalized 'F' plane."""
    from array import array
    from PIL import Image, ImageMath
    samples = array("H")
    samples.frombytes(raw)
    plane = Image.frombytes("I;16", size, samples[index::channels].tobytes())
    return ImageMath.lambda_eval(lambda a: a["x"] / 65535,
                                 x=plane.convert("F"))


def _plane_from_u8(image, index):
    from PIL import ImageMath
    plane = image.split()[index].convert("F")
    return ImageMath.lambda_eval(lambda a: a["x"] / 255, x=plane)


def _target_dims(size, long_edge):
    w, h = size
    if not long_edge or max(w, h) <= long_edge:
        return w, h
    scale = long_edge / max(w, h)
    return max(1, round(w * scale)), max(1, round(h * scale))


def _task_pixels_icc(args, long_edge):
    """Arbitrary-ICC deep/wide still: ffmpeg decodes at 16-bit,
    core.color converts primaries/TRC at float precision (the LCMS
    path through Pillow truncated RGB to 8 bits)."""
    import subprocess
    from PIL import Image, ImageOps
    from core import color
    src = args["src"]
    if os.path.getsize(src) > MAX_SRC_BYTES:
        raise ValueError("source file exceeds size cap")
    try:
        import pillow_jxl  # noqa: F401
    except Exception:
        pass
    with Image.open(src) as header:
        _validate_size(header.size)
        if getattr(header, "n_frames", 1) > 1:
            return _result(False, reason="animated")
        profile = header.info.get("icc_profile")
        natural = header.size
        try:
            orientation = header.getexif().get(0x0112)
        except Exception:
            orientation = None
    if orientation in (5, 6, 7, 8):
        natural = (natural[1], natural[0])
    if not long_edge and natural[0] * natural[1] > 64 * 1024 * 1024:
        return _result(False, reason="too_large")
    w, h = _target_dims(natural, long_edge)
    vf = f"scale={w}:{h}:flags=lanczos,format=rgba64le"
    # Tmp-file output + seekable fd input: the rgba64le payload
    # (w*h*8, up to ~512MB) streams to disk instead of a
    # capture_output RAM copy, and ffmpeg seeks the opened file
    # instead of reading a pipe. Old ffmpeg without -fd retries
    # the pipe form once (recognizable stderr only).
    fd_tmp, tmp = tempfile.mkstemp(
        dir=os.path.dirname(os.path.abspath(args["out"])),
        prefix=os.path.basename(args["out"]) + ".tmp-")
    os.close(fd_tmp)
    try:
        base_cmd = ["ffmpeg", "-nostdin", "-v", "error",
                    "-protocol_whitelist", "file,pipe", "-y"]
        tail = ["-vf", vf, "-frames:v", "1", "-f", "rawvideo", tmp]
        no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with open(src, "rb") as fh:
            if os.name == "posix":
                proc = subprocess.run(
                    [*base_cmd[:5], "file,pipe,fd", "-y", "-fd",
                     str(fh.fileno()), "-i", "fd:", *tail],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE, timeout=240, check=False,
                    pass_fds=(fh.fileno(),), creationflags=no_window)
                err = (proc.stderr or b"").lower()
                if proc.returncode != 0 and any(
                        m in err for m in (b"unrecognized option 'fd'",
                                           b"protocol 'fd'",
                                           b"pass file descriptor",
                                           b"error opening input file fd:")):
                    fh.seek(0)
                    proc = subprocess.run(
                        [*base_cmd, "-i", "pipe:0", *tail], stdin=fh,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE, timeout=240, check=False,
                        creationflags=no_window)
            else:
                proc = subprocess.run(
                    [*base_cmd, "-i", "pipe:0", *tail], stdin=fh,
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    timeout=240, check=False, creationflags=no_window)
        if proc.returncode != 0 or os.path.getsize(tmp) != w * h * 8:
            return _result(False, reason="ffmpeg_failed")
        with open(tmp, "rb") as fh:
            raw = fh.read()
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    planes = [_plane_from_u16(raw, (w, h), i) for i in range(4)]
    converted = color.channels_to_p3_encoded(
        planes[:3], profile=profile, space="srgb")
    if converted is None:
        return _result(False, reason="icc_unreadable")
    _f16_planes_write(args["out"], [*converted, planes[3]])
    return _result(True, width=w, height=h, format="p3-f16")


def _gainmap_secondary(data):
    """The gain-map JPEG appended after the primary (MPF layout):
    scan SOI markers, keep candidates Pillow can open as JPEG."""
    from PIL import Image
    import io
    candidates = []
    start = 2
    while True:
        idx = data.find(b"\xff\xd8\xff", start)
        if idx < 0:
            break
        try:
            with Image.open(io.BytesIO(data[idx:])) as im:
                if im.format == "JPEG":
                    candidates.append((idx, im.size))
        except Exception:
            pass
        start = idx + 2
    return candidates


def _task_pixels_gainmap(args, long_edge):
    """Ultra HDR: reconstruct linear HDR from base + gain map at
    float precision, convert to Display-P3 encoded float16 planes.
    Full reconstruction; display tone mapping stays downstream."""
    import io
    from PIL import Image, ImageOps
    from core import color
    src = args["src"]
    if os.path.getsize(src) > MAX_SRC_BYTES:
        raise ValueError("source file exceeds size cap")
    with open(src, "rb") as fh:
        data = fh.read()
    meta = color.parse_gainmap_metadata(data)
    if meta is None:
        return _result(False, reason="no_gainmap_metadata")
    with Image.open(io.BytesIO(data)) as base_im:
        _validate_size(base_im.size)
        profile = base_im.info.get("icc_profile")
        base = ImageOps.exif_transpose(base_im).convert("RGB")
    if not long_edge and base.width * base.height > 64 * 1024 * 1024:
        return _result(False, reason="too_large")
    candidates = _gainmap_secondary(data)
    if not candidates:
        return _result(False, reason="no_gainmap_image")
    # The gain map is the appended secondary, never larger than base.
    idx = candidates[-1][0]
    with Image.open(io.BytesIO(data[idx:])) as gain_im:
        gain = gain_im.convert("RGB")
    w, h = _target_dims(base.size, long_edge)
    if (w, h) != base.size:
        base = base.resize((w, h), Image.Resampling.LANCZOS)
    if gain.size != (w, h):
        gain = gain.resize((w, h), Image.Resampling.BILINEAR)
    base_planes = [_plane_from_u8(base, i) for i in range(3)]
    gain_planes = [_plane_from_u8(gain, i) for i in range(3)]
    if meta.get("BaseRenditionIsHDR"):
        # Primary already carries HDR linear (rare inverted layout):
        # decode its TRC only, the gain map recovers SDR instead.
        from PIL import ImageMath
        linear = tuple(
            ImageMath.lambda_eval(
                lambda a: color._decode_operand(a["x"], ("srgb",)), x=p)
            for p in base_planes)
    else:
        linear = color.reconstruct_gainmap(base_planes, gain_planes, meta)
    converted = color.channels_to_p3_encoded(
        linear, profile=profile, space="srgb",
        linear_input=True, scale=1.0)
    if converted is None:
        converted = color.channels_to_p3_encoded(
            linear, space="srgb", linear_input=True, scale=1.0)
    from PIL import Image as _Image
    alpha = _Image.new("F", (w, h), 1.0)
    _f16_planes_write(args["out"], [*converted, alpha])
    return _result(True, width=w, height=h, format="p3-f16")


def _task_pixels_codecs(args, long_edge):
    from core import optional_engines
    out = optional_engines.codecs_pixel_buffer(args["src"], long_edge)
    if out is None:
        return _result(False, reason="codecs_unavailable")
    w, h, fmt, hdr, payload = out
    if w * h > 64 * 1024 * 1024:
        return _result(False, reason="too_large")
    fd_tmp, tmp = tempfile.mkstemp(
        dir=os.path.dirname(os.path.abspath(args["out"])),
        prefix=os.path.basename(args["out"]) + ".tmp-")
    try:
        with os.fdopen(fd_tmp, "wb") as fh:
            fh.write(payload)
        os.replace(tmp, args["out"])
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
    return _result(True, width=w, height=h, format=fmt, hdr=hdr)


def _task_pixels(args):
    """args: {src, out, long_edge, kind} -> float16 planar buffer."""
    long_edge = max(0, min(8192, int(args.get("long_edge") or 0)))
    if args.get("kind") == "codecs":
        return _task_pixels_codecs(args, long_edge)
    if args.get("kind") == "gainmap":
        return _task_pixels_gainmap(args, long_edge)
    return _task_pixels_icc(args, long_edge)


_TASKS = {
    "display_copy": _task_display_copy,
    "thumb": _task_thumb,
    "normalize_png": _task_normalize_png,
    "embed": _task_embed,
    "pixels": _task_pixels,
}


def main(argv):
    if len(argv) < 3:
        print(json.dumps({"ok": False, "error": "missing task"}))
        return 2
    task = _TASKS.get(argv[2])
    if task is None:
        print(json.dumps({"ok": False, "error": f"unknown task {argv[2]!r}"}))
        return 2
    try:
        raw = sys.stdin.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("worker args too large")
        args = json.loads(raw or "{}")
        if not isinstance(args, dict):
            raise ValueError("worker args must be a JSON object")
        return task(args)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), flush=True)
        return 0
