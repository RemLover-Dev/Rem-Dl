"""Batch convert / copy / move (Lane C, T4).

Design reference (own implementation): nomacs (GPL-3.0-or-later) batch
processing — filter a subset, preview old -> new names, every action
logged, overwrite is opt-in there and never happens here. Scope is
deliberately convert + copy/move ONLY: no rename (the stem always
survives; convert changes only the extension) and no resize.

plan() is pure/dry-run; execute() re-checks no-clobber at write time
so a file that appeared after the preview is skipped, not replaced.
"""
import os
import shutil
import tempfile

from PIL import Image

ACTIONS = ("convert", "copy", "move")
_FORMATS = {"jpg": ("JPEG", ".jpg"), "jpeg": ("JPEG", ".jpg"),
            "png": ("PNG", ".png"), "webp": ("WEBP", ".webp"),
            "bmp": ("BMP", ".bmp"), "tiff": ("TIFF", ".tiff")}
PROFILES = {
    "copy": {"action": "copy"},
    "move": {"action": "move"},
    "jpeg-web": {"action": "convert", "format": "jpg", "quality": 85},
    "jpeg-high": {"action": "convert", "format": "jpg", "quality": 95},
    "png-lossless": {"action": "convert", "format": "png"},
    "webp": {"action": "convert", "format": "webp", "quality": 88},
}
MAX_SOURCES = 2000


def _filtered(src, filters):
    """Reason string when filters exclude src, else None."""
    if not filters:
        return None
    exts = filters.get("extensions")
    if exts:
        want = {"." + str(e).lower().lstrip(".") for e in exts}
        if os.path.splitext(src)[1].lower() not in want:
            return "extension filter"
    needle = filters.get("name_contains")
    if needle and str(needle).lower() not in os.path.basename(src).lower():
        return "name filter"
    try:
        size = os.path.getsize(src)
    except OSError:
        return "missing"
    if filters.get("min_bytes") is not None \
            and size < int(filters["min_bytes"]):
        return "below min size"
    if filters.get("max_bytes") is not None \
            and size > int(filters["max_bytes"]):
        return "above max size"
    return None


def plan(sources, dest_dir, action="convert", fmt="jpg", quality=90,
         filters=None, profile=None):
    """Dry-run entries: {src, dst, action, status, reason}.

    status: ok | skip-exists | skip-duplicate | skip-filter | error.
    Never touches the filesystem except stat/exists probes.
    """
    if profile:
        if profile not in PROFILES:
            raise ValueError(f"unknown profile: {profile!r}")
        spec = PROFILES[profile]
        action = spec["action"]
        fmt = spec.get("format", fmt)
        quality = spec.get("quality", quality)
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {ACTIONS}")
    if action == "convert" and str(fmt).lower() not in _FORMATS:
        raise ValueError(f"format must be one of {sorted(_FORMATS)}")
    sources = list(sources or [])
    if len(sources) > MAX_SOURCES:
        raise ValueError(f"at most {MAX_SOURCES} sources per batch")
    dest_dir = os.path.realpath(dest_dir)
    entries, claimed = [], set()
    for src in sources:
        src = os.path.realpath(str(src))
        stem = os.path.splitext(os.path.basename(src))[0]
        if action == "convert":
            dst = os.path.join(dest_dir, stem + _FORMATS[str(fmt).lower()][1])
        else:
            dst = os.path.join(dest_dir, os.path.basename(src))
        entry = {"src": src, "dst": dst, "action": action,
                 "format": str(fmt).lower() if action == "convert" else None,
                 "quality": quality, "status": "ok", "reason": ""}
        reason = _filtered(src, filters)
        if reason:
            entry.update(status="skip-filter", reason=reason)
        elif not os.path.isfile(src):
            entry.update(status="error", reason="source missing")
        elif dst == src:
            entry.update(status="skip-exists",
                         reason="destination is the source itself")
        elif dst in claimed:
            entry.update(status="skip-duplicate",
                         reason="another source maps to this destination")
        elif os.path.exists(dst):
            entry.update(status="skip-exists",
                         reason="destination exists (no-clobber)")
        else:
            claimed.add(dst)
        entries.append(entry)
    return entries


def _convert(src, dst, fmt, quality, opener):
    pil_format, _ext = _FORMATS[fmt]
    if opener is not None:
        image = opener(src)
        if image is None:
            raise ValueError("source could not be decoded")
    else:
        with Image.open(src) as opened:
            opened.load()
            image = opened.copy()
    if pil_format in ("JPEG", "BMP") and image.mode not in ("RGB", "L"):
        bg = Image.new("RGB", image.size, (255, 255, 255))
        rgba = image.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[3])
        image = bg
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dst) or ".",
                               prefix=".batch-", suffix=_ext)
    try:
        with os.fdopen(fd, "wb") as fh:
            image.save(fh, pil_format,
                       quality=quality if pil_format in ("JPEG", "WEBP")
                       else None)
        if os.path.exists(dst):  # appeared during conversion: no-clobber
            raise FileExistsError(dst)
        os.replace(tmp, dst)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def execute(entries, dry_run=True, opener=None):
    """Run a plan (or just log it when dry_run). Returns
    {dry_run, done, skipped, failed, log:[str]}. Per-file failures are
    logged and counted, never abort the batch."""
    log, done, skipped, failed = [], 0, 0, 0
    for entry in entries:
        label = f"{os.path.basename(entry['src'])} -> {entry['dst']}"
        if entry["status"] != "ok":
            skipped += 1
            log.append(f"SKIP {label} ({entry['reason']})")
            continue
        if dry_run:
            done += 1
            log.append(f"WOULD {entry['action'].upper()} {label}")
            continue
        try:
            os.makedirs(os.path.dirname(entry["dst"]) or ".", exist_ok=True)
            if os.path.exists(entry["dst"]):
                skipped += 1
                log.append(f"SKIP {label} (destination appeared, no-clobber)")
                continue
            if entry["action"] == "convert":
                _convert(entry["src"], entry["dst"], entry["format"],
                         entry["quality"], opener)
            elif entry["action"] == "copy":
                shutil.copy2(entry["src"], entry["dst"])
            else:  # move
                shutil.move(entry["src"], entry["dst"])
            done += 1
            log.append(f"OK {entry['action'].upper()} {label}")
        except Exception as e:  # one bad file must not kill the batch
            failed += 1
            log.append(f"FAIL {label} ({type(e).__name__}: {e})")
    return {"dry_run": bool(dry_run), "done": done, "skipped": skipped,
            "failed": failed, "log": log}
