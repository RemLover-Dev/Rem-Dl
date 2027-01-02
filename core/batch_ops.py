# Batch profile model adapted/ported from nomacs 3.22.6
# (commit 15949b7), ImageLounge/src/DkGui/DkBatch.cpp and
# ImageLounge/src/DkCore/DkBatchInfo.cpp: a named profile is an
# ordered manipulator chain + output format/dir + dry-run preview
# list with per-file old->new and per-module log.
# https://github.com/nomacs/nomacs
# Copyright (C) 2011-2016 Markus Diem <markus@nomacs.org>
# Copyright (C) 2011-2016 Stefan Fiel <stefan@nomacs.org>
# Copyright (C) 2011-2016 Florian Kleber <florian@nomacs.org>
# Copyright (C) 2026 Hanekawa and Lord AM (RemLover-Dev) (modifications)
#
# This file is free software under the GNU General Public License
# v3.0 or (at your option) any later version. See LICENSE /
# THIRD_PARTY_NOTICES.md.
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Modifications: ported from C++/Qt to Python/Pillow, 2026-12-31.
# Deliberate scope limits vs upstream: convert + copy/move ONLY —
# no rename pattern (the stem always survives; convert changes only
# the extension), no resize manipulator, and overwrite never happens
# (upstream makes it opt-in; here destinations are skipped instead).
"""Batch convert / copy / move with manipulator-chain profiles.

plan() is pure/dry-run; execute() re-checks no-clobber at write time
so a file that appeared after the preview is skipped, not replaced.
A profile (or an explicit ``adjust`` spec) adds a manipulator chain
(core/adjust_ops.py) that runs inside convert, before encoding; the
dry-run log names the chain per file so preview == executed work.
Copy/move never adjust (bytes stay identical) — an adjust spec with
copy/move is rejected instead of silently ignored.

Containment is enforced here, not trusted to the caller: plan() and
execute() both take the library ``roots`` and refuse any source or
destination outside them (execute re-checks at write time, so a
symlink swapped in after the preview cannot redirect a write).
"""
import os
import shutil
import tempfile

from PIL import Image
from werkzeug.security import safe_join

from core import adjust_ops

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
    # manipulator-chain profiles (nomacs batch model)
    "jpeg-auto": {"action": "convert", "format": "jpg", "quality": 90,
                  "adjust": {"auto_adjust": True}},
    "jpeg-normalize": {"action": "convert", "format": "jpg",
                       "quality": 90, "adjust": {"normalize": True}},
    "png-grayscale": {"action": "convert", "format": "png",
                      "adjust": {"grayscale": True}},
    "webp-sharpen": {"action": "convert", "format": "webp",
                     "quality": 88,
                     "adjust": {"unsharp": 2, "unsharp_amount": 60}},
}
MAX_SOURCES = 2000


def _contained(path, roots):
    """`path` rebuilt inside one of `roots`, or None.

    The resolved path must sit under a root (bare startswith, the
    containment barrier), and the returned path is constructed by
    safe_join from that root + the relative components — never the
    caller's raw string — then normpath'd to native separators
    (safe_join joins with "/" even on Windows). Symlink escapes fail
    the resolved-path equality re-check."""
    real = os.path.realpath(str(path))
    for root in roots:
        root_real = os.path.realpath(str(root))
        if real == root_real:
            return root_real
        if real.startswith(root_real + os.sep):
            rel = os.path.relpath(real, root_real)
            joined = safe_join(root_real, *rel.split(os.sep))
            if joined is not None \
                    and os.path.realpath(joined) == real:
                return os.path.normpath(joined)
    return None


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
         filters=None, profile=None, adjust=None, *, roots):
    """Dry-run entries: {src, dst, action, status, reason}.

    status: ok | skip-exists | skip-duplicate | skip-filter | error.
    Never touches the filesystem except stat/exists probes.
    Sources and the destination must sit inside `roots` (the library
    roots); anything outside is an error entry / ValueError, never
    planned as writable.
    """
    if profile:
        if profile not in PROFILES:
            raise ValueError(f"unknown profile: {profile!r}")
        spec = PROFILES[profile]
        action = spec["action"]
        fmt = spec.get("format", fmt)
        quality = spec.get("quality", quality)
        if adjust is None:
            adjust = spec.get("adjust")
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {ACTIONS}")
    if action == "convert" and str(fmt).lower() not in _FORMATS:
        raise ValueError(f"format must be one of {sorted(_FORMATS)}")
    adjust = adjust_ops.validate_adjust(adjust)
    if action != "convert" and not adjust_ops.is_identity(adjust):
        raise ValueError("adjustments need a convert action; "
                         "copy/move keep bytes identical")
    try:
        quality = max(1, min(100, int(quality)))
    except (TypeError, ValueError):
        quality = 90
    sources = list(sources or [])
    if len(sources) > MAX_SOURCES:
        raise ValueError(f"at most {MAX_SOURCES} sources per batch")
    dest_dir = _contained(dest_dir, roots)
    if dest_dir is None:
        raise ValueError("destination must be inside the library")
    entries, claimed = [], set()
    for raw_src in sources:
        src = _contained(raw_src, roots)
        if src is None:
            entries.append({
                "src": os.path.realpath(str(raw_src)), "dst": "",
                "action": action,
                "format": str(fmt).lower() if action == "convert" else None,
                "quality": quality, "adjust": adjust,
                "status": "error",
                "reason": "source outside the library roots"})
            continue
        stem = os.path.splitext(os.path.basename(src))[0]
        if action == "convert":
            dst_name = stem + _FORMATS[str(fmt).lower()][1]
        else:
            dst_name = os.path.basename(src)
        # dst is constructed from the contained dest_dir + a bare
        # filename (stem/basename of a contained source, no separators).
        joined = safe_join(dest_dir, dst_name)
        if joined is None:
            entries.append({
                "src": src, "dst": "", "action": action,
                "format": str(fmt).lower() if action == "convert" else None,
                "quality": quality, "adjust": adjust,
                "status": "error", "reason": "invalid destination name"})
            continue
        dst = os.path.normpath(joined)
        entry = {"src": src, "dst": dst, "action": action,
                 "format": str(fmt).lower() if action == "convert" else None,
                 "quality": quality, "adjust": adjust,
                 "status": "ok", "reason": ""}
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


def _convert(src, dst, fmt, quality, opener, adjust=None):
    # Rebuild both paths from parent + bare name at the sink: the
    # values used below are constructed here, never raw caller text.
    src = safe_join(os.path.dirname(src), os.path.basename(src))
    dst = safe_join(os.path.dirname(dst), os.path.basename(dst))
    if src is None or dst is None:
        raise ValueError("invalid batch path")
    src, dst = os.path.normpath(src), os.path.normpath(dst)
    pil_format, _ext = _FORMATS[fmt]
    if opener is not None:
        image = opener(src)
        if image is None:
            raise ValueError("source could not be decoded")
    else:
        with Image.open(src) as opened:
            opened.load()
            image = opened.copy()
    if adjust and not adjust_ops.is_identity(adjust):
        image = adjust_ops.apply_adjust(image, adjust)
    if pil_format in ("JPEG", "BMP") and image.mode not in ("RGB", "L"):
        bg = Image.new("RGB", image.size, (255, 255, 255))
        rgba = image.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[3])
        image = bg
    # ImageGlass SaveStaging: encode to a sibling staging file, then
    # promote no-clobber — a destination that appeared during the
    # conversion is kept, and a scanner-held name is retried.
    from core import atomic_io
    tmp = atomic_io.stage_path(dst)
    try:
        with open(tmp, "wb") as fh:
            image.save(fh, pil_format,
                       quality=quality if pil_format in ("JPEG", "WEBP")
                       else None)
        ok, error = atomic_io.promote_staged(tmp, dst, overwrite=False)
        if not ok:
            if os.path.exists(dst):
                raise FileExistsError("destination exists")
            raise OSError(error)
    except BaseException:
        atomic_io._try_delete(tmp)  # no-clobber: staged copy has no keeper
        raise


def execute(entries, dry_run=True, opener=None, *, roots):
    """Run a plan (or just log it when dry_run). Returns
    {dry_run, done, skipped, failed, log:[str]}. Per-file failures are
    logged and counted, never abort the batch. Every entry is
    re-validated against `roots` here, at write time — a plan entry
    is never trusted as-is."""
    log, done, skipped, failed = [], 0, 0, 0
    if not isinstance(entries, (list, tuple)) or len(entries) > MAX_SOURCES:
        raise ValueError(f"at most {MAX_SOURCES} entries per batch")
    for entry in entries:
        if not isinstance(entry, dict) or not all(
                isinstance(entry.get(k), str)
                for k in ("src", "dst", "status", "action")):
            failed += 1
            log.append("FAIL malformed entry (re-validation)")
            continue
        # a forged/stale plan must not smuggle an unknown action (which
        # fell through to OK), a junk format/quality, or an adjust spec
        # describe() would raise on outside the per-file try
        try:
            entry = dict(entry)
            entry["adjust"] = adjust_ops.validate_adjust(entry.get("adjust"))
            q = entry.get("quality", 90)
            entry["quality"] = max(1, min(100, int(q))) \
                if not isinstance(q, bool) else 90
        except (TypeError, ValueError):
            failed += 1
            log.append("FAIL malformed entry (re-validation)")
            continue
        if entry["action"] not in ACTIONS or (
                entry["action"] == "convert"
                and str(entry.get("format", "")).lower() not in _FORMATS) \
                or (entry["action"] != "convert"
                    and not adjust_ops.is_identity(entry["adjust"])):
            failed += 1
            log.append("FAIL malformed entry (re-validation)")
            continue
        if entry["action"] == "convert":
            entry["format"] = str(entry["format"]).lower()
        label = f"{os.path.basename(entry['src'])} -> {entry['dst']}"
        if entry["status"] != "ok":
            skipped += 1
            log.append(f"SKIP {label} ({entry['reason']})")
            continue
        src = _contained(entry["src"], roots)
        dst = _contained(entry["dst"], roots)
        if src is None or dst is None:
            failed += 1
            log.append(f"FAIL {label} (outside the library roots)")
            continue
        chain = adjust_ops.describe(entry.get("adjust"))
        suffix = f" [{chain}]" if chain != "no adjustment" else ""
        if dry_run:
            done += 1
            log.append(f"WOULD {entry['action'].upper()} {label}{suffix}")
            continue
        try:
            os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
            if os.path.exists(dst):
                skipped += 1
                log.append(f"SKIP {label} (destination appeared, no-clobber)")
                continue
            if entry["action"] == "convert":
                _convert(src, dst, entry["format"],
                         entry["quality"], opener, entry.get("adjust"))
            elif entry["action"] in ("copy", "move"):
                # Staged copy + no-clobber promote (ImageGlass
                # SaveStaging): the destination never exists partial,
                # a crash mid-copy leaves only a sweepable staging
                # file, and move unlinks the source only after the
                # destination is complete. src/dst are the contained
                # paths validated above, never raw entry text.
                from core import atomic_io
                atomic_io.sweep_stale_staging(dst)
                staged = atomic_io.stage_path(dst)
                try:
                    shutil.copy2(src, staged)
                    ok, error = atomic_io.promote_staged(
                        staged, dst, overwrite=False)
                    if not ok:
                        raise OSError(error)
                except BaseException:
                    atomic_io._try_delete(staged)
                    raise
                if entry["action"] == "move":
                    os.unlink(src)
            done += 1
            log.append(f"OK {entry['action'].upper()} {label}{suffix}")
        except Exception as e:  # one bad file must not kill the batch
            failed += 1
            # Exception type only: str(e) can carry paths/upstream
            # detail and this log is returned to the client.
            log.append(f"FAIL {label} ({type(e).__name__})")
    return {"dry_run": bool(dry_run), "done": done, "skipped": skipped,
            "failed": failed, "log": log}
