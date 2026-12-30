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
import sys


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
    if str(src).lower().endswith(".jxl"):
        try:
            import os
            if os.path.getsize(src) > 512 * 1024 * 1024:
                raise ValueError("JXL exceeds 512 MiB")
            from core import jxl_fast
            with open(src, "rb") as fh:
                return jxl_fast.decode_jxl_image(
                    fh.read(), long_edge or 2560, num_threads=1)
        except Exception:
            pass  # fall back to the plugin path below
    try:
        # pylint: disable-next=unused-import  # import itself registers the plugin
        import pillow_jxl  # noqa: F401  registers the JXL plugin
    except Exception:
        pass
    return Image.open(src)


def _task_display_copy(args):
    """args: {src, out, long_edge} -> writes out+'.png' or out+'.jpg'."""
    from PIL import ImageOps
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
        # transpose only when orientation demands it: exif_transpose
        # forces a full-frame load+copy even for unrotated images
        try:
            if src.getexif().get(0x0112) not in (None, 1):
                src = ImageOps.exif_transpose(src)
        except Exception:
            pass
        alpha = "A" in src.getbands() or "transparency" in src.info
        if max(src.size) <= args["long_edge"]:
            # draft-decoded embedded JPEG may already fit; still emit
            # the copy (caller asked because the ORIGINAL is larger)
            im = src
        else:
            # integer-reduce + Lanczos on the small image, convert
            # after: no full-frame resize/convert copies
            im = jxl_fast.downscale(src, args["long_edge"])
        if alpha and im.mode != "RGBA":
            im = im.convert("RGBA")
        if alpha:
            im.save(args["out"] + ".png", format="PNG", compress_level=3)
            return _result(True, ext=".png")
        if im.mode != "RGB":
            im = im.convert("RGB")
        im.save(args["out"] + ".jpg", format="JPEG", quality=93, subsampling=0)
        return _result(True, ext=".jpg")


def _task_thumb(args):
    """args: {src, out, thumb_px} -> writes args['out'], returns ext/mime."""
    from PIL import ImageOps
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
        # draft BEFORE any load: after exif_transpose the frame is already
        # fully decoded and draft is a no-op
        img.draft("RGB", (px * 2, px * 2))
        img = jxl_fast.downscale(img, px)  # before convert: no full-frame copy
        if orientation and orientation != 1:
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass
        if alpha:
            if img.mode != "RGBA":
                img = img.convert("RGBA")
            img.save(args["out"], format="PNG")
            return _result(True, ext=".png", mime="image/png")
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        img.save(args["out"], format="JPEG", quality=82)
        return _result(True, ext=".jpg", mime="image/jpeg")


def _task_normalize_png(args):
    """args: {src, out} -> codec.normalize(src) saved as PNG."""
    from core.jxl.codec import normalize
    image = normalize(args["src"])
    image.save(args["out"], format="PNG", compress_level=1)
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


_TASKS = {
    "display_copy": _task_display_copy,
    "thumb": _task_thumb,
    "normalize_png": _task_normalize_png,
    "embed": _task_embed,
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
