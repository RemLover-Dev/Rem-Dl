"""Crop + annotation export (Lane C, T3).

Design references (own implementation, no code copied): Gwenview
(GPL-2.0-or-later) ratio-constrained crop widget — aspect preset drives
the rect, pixel spinboxes/readout stay exact; its annotate toolset
(arrows/shapes/text) as a vector-op list over the image. nomacs
(GPL-3.0-or-later) save-a-copy editing: the original is never touched
unless the user explicitly confirms overwriting it.

Ops are plain JSON dicts in ORIGINAL-image pixel coordinates:
  {"type": "arrow"|"rect"|"ellipse"|"line", "x0","y0","x1","y1",
   "color": "#rrggbb", "width": int}
  {"type": "freehand", "points": [[x, y], ...], "color", "width"}
  {"type": "text", "x","y", "text": str, "color", "size": int}
Crop is {"x","y","w","h"} in original pixels or None. Rendering draws
ops first, then crops, so annotations outside the crop are clipped —
exactly what the overlay shows.
"""
import math
import os
import re
import tempfile

from PIL import Image, ImageDraw, ImageFont

ASPECT_PRESETS = {
    "free": None, "1:1": (1, 1), "4:3": (4, 3), "3:4": (3, 4),
    "3:2": (3, 2), "2:3": (2, 3), "16:9": (16, 9), "9:16": (9, 16),
    "original": "original",
}
MAX_OPS = 500
MAX_POINTS = 2000
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_EXPORT_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG",
                   ".webp": "WEBP"}


def _num(value, lo, hi):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("coordinate must be a number")
    if not math.isfinite(value):
        raise ValueError("coordinate must be finite")
    return max(lo, min(hi, int(round(value))))


def clamp_crop(crop, width, height, aspect=None):
    """Pixel-exact crop rect clamped to the image; aspect preset (key of
    ASPECT_PRESETS or (aw, ah)) shrinks the rect to fit, never grows it
    past the image. Returns {"x","y","w","h"} with w,h >= 1."""
    if not isinstance(crop, dict):
        raise ValueError("crop must be an object")
    x = _num(crop.get("x", 0), 0, max(0, width - 1))
    y = _num(crop.get("y", 0), 0, max(0, height - 1))
    w = _num(crop.get("w", width), 1, width - x)
    h = _num(crop.get("h", height), 1, height - y)
    ratio = ASPECT_PRESETS.get(aspect, aspect) if aspect else None
    if ratio == "original":
        ratio = (width, height)
    if ratio:
        aw, ah = ratio
        if w * ah > h * aw:      # too wide for the height: shrink width
            w = max(1, (h * aw) // ah)
        else:                     # too tall: shrink height
            h = max(1, (w * ah) // aw)
    return {"x": x, "y": y, "w": w, "h": h}


def _color(op):
    color = op.get("color", "#ff3355")
    if not isinstance(color, str) or not _COLOR_RE.match(color):
        raise ValueError("color must be #rrggbb")
    return color.lower()


def validate_ops(ops, width, height):
    """Normalised op list (coords clamped to the image) or ValueError."""
    if ops is None:
        return []
    if not isinstance(ops, list) or len(ops) > MAX_OPS:
        raise ValueError(f"ops must be a list of at most {MAX_OPS}")
    out = []
    for op in ops:
        if not isinstance(op, dict):
            raise ValueError("each op must be an object")
        kind = op.get("type")
        color = _color(op)
        width_px = _num(op.get("width", 4), 1, 64)
        if kind in ("arrow", "rect", "ellipse", "line"):
            out.append({"type": kind, "color": color, "width": width_px,
                        "x0": _num(op.get("x0"), 0, width - 1),
                        "y0": _num(op.get("y0"), 0, height - 1),
                        "x1": _num(op.get("x1"), 0, width - 1),
                        "y1": _num(op.get("y1"), 0, height - 1)})
        elif kind == "freehand":
            pts = op.get("points")
            if not isinstance(pts, list) or not 2 <= len(pts) <= MAX_POINTS:
                raise ValueError("freehand needs 2..2000 points")
            points = []
            for pt in pts:
                if not isinstance(pt, (list, tuple)) or len(pt) != 2:
                    raise ValueError("freehand point must be [x, y]")
                points.append([_num(pt[0], 0, width - 1),
                               _num(pt[1], 0, height - 1)])
            out.append({"type": kind, "color": color, "width": width_px,
                        "points": points})
        elif kind == "text":
            text = op.get("text")
            if not isinstance(text, str) or not text.strip() \
                    or len(text) > 200:
                raise ValueError("text op needs 1..200 characters")
            out.append({"type": kind, "color": color,
                        "size": _num(op.get("size", 32), 8, 256),
                        "x": _num(op.get("x"), 0, width - 1),
                        "y": _num(op.get("y"), 0, height - 1),
                        "text": text})
        else:
            raise ValueError(f"unknown op type: {kind!r}")
    return out


def _font(size):
    for name in ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow
        return ImageFont.load_default()


def _draw_arrow(draw, op):
    x0, y0, x1, y1 = op["x0"], op["y0"], op["x1"], op["y1"]
    draw.line([x0, y0, x1, y1], fill=op["color"], width=op["width"])
    angle = math.atan2(y1 - y0, x1 - x0)
    head = max(10, op["width"] * 4)
    for spread in (2.65, -2.65):  # ~152 degrees back from the shaft
        draw.line([x1, y1,
                   x1 + head * math.cos(angle + spread),
                   y1 + head * math.sin(angle + spread)],
                  fill=op["color"], width=op["width"])


def render(image, crop=None, ops=(), aspect=None):
    """Flattened RGBA copy: ops drawn, then crop applied. Input image
    is not mutated."""
    img = image.convert("RGBA")
    ops = validate_ops(list(ops), img.width, img.height)
    if ops:
        draw = ImageDraw.Draw(img)
        for op in ops:
            kind = op["type"]
            if kind == "arrow":
                _draw_arrow(draw, op)
            elif kind == "rect":
                draw.rectangle([op["x0"], op["y0"], op["x1"], op["y1"]],
                               outline=op["color"], width=op["width"])
            elif kind == "ellipse":
                draw.ellipse([op["x0"], op["y0"], op["x1"], op["y1"]],
                             outline=op["color"], width=op["width"])
            elif kind == "line":
                draw.line([op["x0"], op["y0"], op["x1"], op["y1"]],
                           fill=op["color"], width=op["width"])
            elif kind == "freehand":
                draw.line([tuple(p) for p in op["points"]],
                          fill=op["color"], width=op["width"], joint="curve")
            elif kind == "text":
                draw.text((op["x"], op["y"]), op["text"], fill=op["color"],
                          font=_font(op["size"]))
    if crop:
        rect = clamp_crop(crop, img.width, img.height, aspect)
        img = img.crop((rect["x"], rect["y"],
                        rect["x"] + rect["w"], rect["y"] + rect["h"]))
    return img


def unique_path(path):
    """path, or path with _1/_2/... before the extension if taken."""
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    for n in range(1, 10000):
        cand = f"{stem}_{n}{ext}"
        if not os.path.exists(cand):
            return cand
    raise FileExistsError(path)


def export_edit(src, dst, crop=None, ops=(), aspect=None,
                confirm_overwrite=False, overwrite_original=False,
                opener=None):
    """Render src with crop/ops and write dst atomically.

    Non-destructive by default: dst == src needs overwrite_original
    (the explicit user confirm), an existing other dst needs
    confirm_overwrite. ``opener(path) -> PIL.Image`` lets PSD/RAW
    sources reuse their decoder. Returns dst.
    """
    src_real, dst_real = os.path.realpath(src), os.path.realpath(dst)
    if src_real == dst_real and not overwrite_original:
        raise PermissionError(
            "refusing to overwrite the original without explicit confirm")
    if os.path.exists(dst_real) and src_real != dst_real \
            and not confirm_overwrite:
        raise FileExistsError(dst)
    ext = os.path.splitext(dst_real)[1].lower()
    if ext not in _EXPORT_FORMATS:
        raise ValueError(f"export format must be one of {sorted(_EXPORT_FORMATS)}")
    if opener is not None:
        image = opener(src)
        if image is None:
            raise ValueError("source could not be decoded")
    else:
        with Image.open(src) as opened:
            opened.load()
            image = opened.copy()
    flat = render(image, crop=crop, ops=ops, aspect=aspect)
    if _EXPORT_FORMATS[ext] == "JPEG":
        bg = Image.new("RGB", flat.size, (255, 255, 255))
        bg.paste(flat, mask=flat.split()[3])
        flat = bg
    os.makedirs(os.path.dirname(dst_real) or ".", exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dst_real) or ".",
                               prefix=".edit-", suffix=ext)
    try:
        with os.fdopen(fd, "wb") as fh:
            flat.save(fh, _EXPORT_FORMATS[ext],
                      quality=92 if _EXPORT_FORMATS[ext] in ("JPEG", "WEBP")
                      else None)
        os.replace(tmp, dst_real)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return dst_real
