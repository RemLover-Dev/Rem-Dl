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


def _open_image(src):
    from PIL import Image
    try:
        # pylint: disable-next=unused-import  # import itself registers the plugin
        import pillow_jxl  # noqa: F401  registers the JXL plugin
    except Exception:
        pass
    return Image.open(src)


def _task_display_copy(args):
    """args: {src, out, long_edge} -> writes out+'.png' or out+'.jpg'."""
    from PIL import Image, ImageOps
    with _open_image(args["src"]) as src:
        if getattr(src, "n_frames", 1) > 1:
            return _result(False, reason="animated")
        try:
            src = ImageOps.exif_transpose(src)
        except Exception:
            pass
        alpha = "A" in src.getbands() or "transparency" in src.info
        if alpha and src.mode != "RGBA":
            src = src.convert("RGBA")
        w, h = src.size
        scale = args["long_edge"] / max(w, h)
        if scale >= 1:
            return _result(False, reason="already_small")
        im = src.resize((max(1, round(w * scale)), max(1, round(h * scale))),
                        Image.Resampling.LANCZOS)
        if alpha:
            im.save(args["out"] + ".png", format="PNG", compress_level=3)
            return _result(True, ext=".png")
        if im.mode != "RGB":
            im = im.convert("RGB")
        im.save(args["out"] + ".jpg", format="JPEG", quality=93, subsampling=0)
        return _result(True, ext=".jpg")


def _task_thumb(args):
    """args: {src, out, thumb_px} -> writes args['out'], returns ext/mime."""
    from PIL import Image, ImageOps
    px = int(args["thumb_px"])
    with _open_image(args["src"]) as source:
        img = source
        try:
            orientation = img.getexif().get(0x0112)
        except Exception:
            orientation = None
        if orientation:
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass
        alpha = "A" in img.getbands() or "transparency" in img.info
        if alpha:
            if img.mode != "RGBA":
                img = img.convert("RGBA")
            img.thumbnail((px, px), Image.Resampling.LANCZOS)
            img.save(args["out"], format="PNG")
            return _result(True, ext=".png", mime="image/png")
        img.draft("RGB", (px * 2, px * 2))
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        img.thumbnail((px, px), Image.Resampling.LANCZOS)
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
        args = json.loads(sys.stdin.read() or "{}")
        return task(args)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), flush=True)
        return 0
