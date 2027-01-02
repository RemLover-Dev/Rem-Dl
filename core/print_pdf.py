# Print layout engine adapted/ported from ImageGlass (commit
# 14efc11), source/ImageGlass.Lib/Common/Printing/
# PrintLayoutEngine.cs + PrintLayouts.cs + PdfPrintWriter.cs.
# https://github.com/d2phap/ImageGlass
# Copyright (C) 2010-2027 DUONG DIEU PHAP
# Copyright (C) 2026 Hanekawa and Lord AM (RemLover-Dev) (modifications)
#
# This file is free software under the GNU General Public License
# v3.0 only. See LICENSE / THIRD_PARTY_NOTICES.md.
# SPDX-License-Identifier: GPL-3.0-only
#
# Modifications: ported from C#/Skia to Python/Pillow, 2026-12-31.
# Pagination is pure/deterministic (preview == output, as upstream);
# rendering rasterizes each page with Pillow and writes a multi-page
# PDF instead of Skia's vector writer. Wallet/passport fixed sizes
# and hardware printer margins are dropped (no printer here — the
# PDF is the deliverable); grid/fixed/contact/full-page kept.
"""Print-to-PDF: paginate images onto paper, render with Pillow."""
import io
import math
import os

GUTTER_PT = 9          # 1/8 in between prints
CONTACT_GUTTER_PT = 6  # contact-sheet spacing
CAPTION_BAND_PT = 13   # caption band under a print

PAPERS = {  # points, portrait
    "a4": (595.28, 841.89),
    "a5": (419.53, 595.28),
    "letter": (612.0, 792.0),
    "legal": (612.0, 1008.0),
}
MARGINS = {"none": 0.0, "narrow": 18.0, "normal": 36.0, "wide": 72.0}


def _inset(page, margin):
    return (margin, margin, max(margin, page[0] - margin),
            max(margin, page[1] - margin))


def _grid(content, cols, rows, gutter, limit=None):
    x0, y0, x1, y1 = content
    cell_w = (x1 - x0 - (cols - 1) * gutter) / cols
    cell_h = (y1 - y0 - (rows - 1) * gutter) / rows
    cells = []
    for row in range(rows):
        for col in range(cols):
            if limit is not None and len(cells) >= limit:
                return cells
            cx = x0 + col * (cell_w + gutter)
            cy = y0 + row * (cell_h + gutter)
            cells.append((cx, cy, cx + cell_w, cy + cell_h))
    return cells


def _fitted_area(cells, aspect):
    if not cells or aspect <= 0:
        return 0.0
    total = 0.0
    for x0, y0, x1, y1 in cells:
        w, h = x1 - x0, y1 - y0
        scale = min(w / aspect, h)
        total += aspect * scale * scale
    return total


def _pick_grid_shape(count, content, aspect):
    best, best_area = (1, count), -1.0
    for rows in range(1, count + 1):
        if count % rows:
            continue
        cols = count // rows
        area = _fitted_area(_grid(content, cols, rows, GUTTER_PT, 1), aspect)
        if area > best_area:
            best, best_area = (rows, cols), area
    return best


def _fixed_cells(size_pt, content, gutter):
    """Fixed print size (e.g. 4x6 in): as many as fit, centered block;
    scaled down (is_shrunk) when one print exceeds the page."""
    x0, y0, x1, y1 = content
    avail_w, avail_h = x1 - x0, y1 - y0
    w, h = size_pt
    shrunk = False
    if w > avail_w or h > avail_h:
        scale = min(avail_w / w, avail_h / h)
        w, h, shrunk = w * scale, h * scale, True
    cols = max(1, int((avail_w + gutter) // (w + gutter)))
    rows = max(1, int((avail_h + gutter) // (h + gutter)))
    block_w = cols * w + (cols - 1) * gutter
    block_h = rows * h + (rows - 1) * gutter
    ox, oy = x0 + (avail_w - block_w) / 2, y0 + (avail_h - block_h) / 2
    cells = [(ox + c * (w + gutter), oy + r * (h + gutter),
              ox + c * (w + gutter) + w, oy + r * (h + gutter) + h)
             for r in range(rows) for c in range(cols)]
    return cells, shrunk


def _cells(layout, content, aspect):
    kind = layout.get("kind", "full")
    if content[2] - content[0] <= 0 or content[3] - content[1] <= 0:
        return [], False
    if kind == "grid":
        try:
            count = int(layout.get("count", 4))
        except (TypeError, ValueError):
            count = 4
        count = max(1, min(100, count))
        rows, cols = _pick_grid_shape(count, content, aspect)
        return _grid(content, cols, rows, GUTTER_PT, count), False
    if kind == "contact":
        try:
            cols, rows = layout.get("grid", (4, 5))
            cols, rows = int(cols), int(rows)
        except (TypeError, ValueError):
            cols, rows = 4, 5
        cols, rows = max(1, min(20, cols)), max(1, min(20, rows))
        if content[2] - content[0] > content[3] - content[1]:
            cols, rows = max(cols, rows), min(cols, rows)
        else:
            cols, rows = min(cols, rows), max(cols, rows)
        return _grid(content, cols, rows, CONTACT_GUTTER_PT), False
    if kind == "fixed":
        try:
            w_in, h_in = layout.get("size_in", (4, 6))
            w_in, h_in = float(w_in), float(h_in)
        except (TypeError, ValueError):
            w_in, h_in = 4.0, 6.0
        if not (math.isfinite(w_in) and math.isfinite(h_in)):
            w_in, h_in = 4.0, 6.0
        w_in = max(0.1, min(100.0, w_in))
        h_in = max(0.1, min(100.0, h_in))
        return _fixed_cells((w_in * 72, h_in * 72),
                             content, GUTTER_PT)
    return [content], False  # full page


def paginate(item_count, layout=None, paper="a4", orientation="auto",
             margins="normal", first_aspect=1.0, captions=False,
             prints_per_item=1):
    """Pure layout: {page_pt, landscape, content_pt, pages, cells_pt,
    shrunk}. Each page is a list of cells {rect, image_rect,
    caption_rect|None, item}. A contact sheet always captions."""
    layout = layout or {"kind": "full"}
    page = PAPERS.get(str(paper).lower(), PAPERS["a4"])
    margin = MARGINS.get(str(margins).lower(), MARGINS["normal"])
    aspect = first_aspect if isinstance(first_aspect, (int, float)) \
        and math.isfinite(first_aspect) and 0.01 < first_aspect < 100 else 1.0

    def rects(landscape):
        size = (max(page), min(page)) if landscape else (min(page), max(page))
        return size, _inset(size, margin)

    if orientation == "landscape":
        landscape = True
    elif orientation == "portrait":
        landscape = False
    elif layout.get("kind", "full") == "full":
        landscape = aspect > 1  # a full page follows the print
    else:
        # More prints per page wins, then more paper per print, then
        # more prints needing no turn (upstream ResolveLandscape).
        _, pc = rects(False)
        _, lc = rects(True)
        p_cells, _ = _cells(layout, pc, aspect)
        l_cells, _ = _cells(layout, lc, aspect)
        if len(p_cells) != len(l_cells):
            landscape = len(l_cells) > len(p_cells)
        else:
            p_area, l_area = _fitted_area(p_cells, aspect), \
                _fitted_area(l_cells, aspect)
            if abs(l_area - p_area) > max(l_area, p_area) * 0.01:
                landscape = l_area > p_area
            else:
                upright = lambda cells: sum(  # noqa: E731
                    1 for c in cells
                    if (c[2] - c[0] > c[3] - c[1]) == (aspect > 1))
                landscape = upright(l_cells) > upright(p_cells)
    page_size, content = rects(landscape)
    cells, shrunk = _cells(layout, content, aspect)
    show_captions = captions or layout.get("kind") == "contact"
    try:
        total = max(0, int(item_count)) * max(1, min(100, int(prints_per_item)))
    except (TypeError, ValueError):
        total = 0
    total = min(total, 10000)  # a print run, not an allocation attack
    pages = []
    if cells:
        for start in range(0, total, len(cells)):
            page_cells = []
            for slot, rect in enumerate(cells):
                n = start + slot
                if n >= total:
                    break
                image_rect, caption_rect = rect, None
                if show_captions and rect[3] - rect[1] > CAPTION_BAND_PT:
                    image_rect = (rect[0], rect[1], rect[2],
                                  rect[3] - CAPTION_BAND_PT)
                    caption_rect = (rect[0], rect[3] - CAPTION_BAND_PT,
                                    rect[2], rect[3])
                page_cells.append({
                    "rect": rect, "image_rect": image_rect,
                    "caption_rect": caption_rect,
                    "item": n // max(1, int(prints_per_item))})
            pages.append(page_cells)
    return {"page_pt": page_size, "landscape": landscape,
            "content_pt": content, "pages": pages, "cells_pt": cells,
            "shrunk": shrunk}


def place_image(cell, image_size, fit="fit", auto_rotate=True, dpi=72):
    """(dest_rect_pt, rotate90): fit/fill/actual-size placement,
    centered; a landscape print in a portrait cell (or reverse)
    turns 90 degrees when auto_rotate (upstream PlaceImage)."""
    w, h = image_size
    if w <= 0 or h <= 0 or cell[2] <= cell[0] or cell[3] <= cell[1]:
        return (0, 0, 0, 0), False
    cell_w, cell_h = cell[2] - cell[0], cell[3] - cell[1]
    rotate = bool(auto_rotate and w != h and cell_w != cell_h
                  and (w > h) != (cell_w > cell_h))
    size = (h, w) if rotate else (w, h)
    if fit == "fill":
        scale = max(cell_w / size[0], cell_h / size[1])
    elif fit == "actual":
        scale = 72.0 / max(1, dpi)
    else:
        scale = min(cell_w / size[0], cell_h / size[1])
    dw, dh = size[0] * scale, size[1] * scale
    cx, cy = (cell[0] + cell[2]) / 2, (cell[1] + cell[3]) / 2
    return (cx - dw / 2, cy - dh / 2, cx + dw / 2, cy + dh / 2), rotate


def render_pdf(paths, layout=None, paper="a4", orientation="auto",
               margins="normal", captions=False, fit="fit", dpi=200,
               opener=None):
    """PDF bytes for `paths` (one print each), or None when empty.
    Pages rasterize at `dpi`; captions are basenames. `opener(path)`
    may supply a PIL image (PSD/RAW); default Pillow open."""
    from PIL import Image, ImageDraw
    paths = list(paths)[:2000]
    try:
        dpi = max(36, min(600, int(dpi)))
    except (TypeError, ValueError):
        dpi = 200
    if not paths:
        return None
    images = []
    for path in paths:
        try:
            if opener is not None:
                image = opener(path)
            else:
                with Image.open(path) as opened:
                    opened.load()
                    image = opened.copy()
        except Exception:
            image = None
        images.append(image)
    first = next((im for im in images if im), None)
    aspect = first.width / first.height if first else 1.0
    doc = paginate(len(paths), layout, paper, orientation, margins,
                   aspect, captions)
    if not doc["pages"]:
        return None
    scale = dpi / 72.0
    page_px = (max(1, round(doc["page_pt"][0] * scale)),
               max(1, round(doc["page_pt"][1] * scale)))
    pages = []
    for page_cells in doc["pages"]:
        canvas = Image.new("RGB", page_px, (255, 255, 255))
        draw = ImageDraw.Draw(canvas)
        for cell in page_cells:
            image = images[cell["item"]]
            rect = cell["image_rect"]
            if image is not None:
                dest, rotate = place_image(rect, image.size, fit)
                # clip fill overflow to the cell
                clip = (max(dest[0], rect[0]), max(dest[1], rect[1]),
                        min(dest[2], rect[2]), min(dest[3], rect[3]))
                if clip[2] > clip[0] and clip[3] > clip[1]:
                    src = image.rotate(-90, expand=True) if rotate else image
                    if src.mode not in ("RGB", "RGBA"):
                        src = src.convert("RGBA" if "A" in src.getbands()
                                          else "RGB")
                    # source crop matching the clipped dest fraction
                    fx0 = (clip[0] - dest[0]) / (dest[2] - dest[0])
                    fy0 = (clip[1] - dest[1]) / (dest[3] - dest[1])
                    fx1 = (clip[2] - dest[0]) / (dest[2] - dest[0])
                    fy1 = (clip[3] - dest[1]) / (dest[3] - dest[1])
                    crop = src.crop((round(fx0 * src.width),
                                     round(fy0 * src.height),
                                     max(round(fx0 * src.width) + 1,
                                         round(fx1 * src.width)),
                                     max(round(fy0 * src.height) + 1,
                                         round(fy1 * src.height))))
                    target = (max(1, round((clip[2] - clip[0]) * scale)),
                              max(1, round((clip[3] - clip[1]) * scale)))
                    crop = crop.resize(target, Image.LANCZOS)
                    at = (round(clip[0] * scale), round(clip[1] * scale))
                    if crop.mode == "RGBA":
                        canvas.paste(crop, at, mask=crop.split()[3])
                    else:
                        canvas.paste(crop, at)
            if cell["caption_rect"]:
                cr = cell["caption_rect"]
                label = os.path.basename(paths[cell["item"]])
                draw.text((cr[0] * scale + 2, cr[1] * scale + 2),
                          label[:60], fill=(0, 0, 0))
        pages.append(canvas)
    buf = io.BytesIO()
    pages[0].save(buf, "PDF", save_all=True, append_images=pages[1:],
                  resolution=float(dpi))
    return buf.getvalue()
