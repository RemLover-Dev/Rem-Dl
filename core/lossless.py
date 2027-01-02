# Lossless compression tool adapted/ported from ImageGlass
# (commit 14efc11), source/ImageGlass.Lib/Tools/Builtins/
# LosslessCompression/LosslessCompressionTool.cs +
# Common/Photoing/Codecs/MagickCodecs/MagickCodec.cs
# (IsLosslessCompressSupported/LosslessCompress: Magick.NET
# ImageOptimizer, OptimalCompression; "if the new file size is not
# smaller, the file won't be overwritten").
# https://github.com/d2phap/ImageGlass
# Copyright (C) 2010-2027 DUONG DIEU PHAP
# Copyright (C) 2026 Hanekawa and Lord AM (RemLover-Dev) (modifications)
#
# This file is free software under the GNU General Public License
# v3.0 only. See LICENSE / THIRD_PARTY_NOTICES.md.
# SPDX-License-Identifier: GPL-3.0-only
#
# Modifications: ported from C#/Magick.NET to Python/Pillow,
# 2026-12-31. Magick's optimizer is not available here, so PNG/WebP
# re-encode at maximum effort with pixel-identity verification
# before the staged promote; JPEG declines honestly (lossless JPEG
# recompression needs jpegtran/libjpeg-turbo arithmetic coding,
# which Pillow cannot do — re-encoding would be lossy, the exact
# thing this tool must never do silently).
"""Lossless in-place compression: replace only when strictly
smaller AND pixel-identical, via the staged promote."""
import os

SUPPORTED = (".png", ".webp")


def is_supported(path):
    return os.path.splitext(str(path))[1].lower() in SUPPORTED


def compress(path):
    """{path, supported, changed, before, after, reason}. Never
    overwrites with a larger or pixel-different file; animated
    images decline (frame timing/disposal would not survive)."""
    path = os.fspath(path)
    result = {"path": path, "supported": is_supported(path),
              "changed": False, "before": 0, "after": 0, "reason": ""}
    if not result["supported"]:
        result["reason"] = "unsupported format (PNG/WebP only; JPEG " \
                           "lossless recompression needs jpegtran)"
        return result
    try:
        result["before"] = result["after"] = os.path.getsize(path)
    except OSError as e:
        result["reason"] = f"{type(e).__name__}: {e}"
        return result
    from PIL import Image
    from core import atomic_io
    staged = atomic_io.stage_path(path)
    try:
        with Image.open(path) as image:
            want = "PNG" if os.path.splitext(path)[1].lower() == ".png" \
                else "WEBP"
            if image.format != want:
                result["reason"] = \
                    f"format/extension mismatch ({image.format} in " \
                    f"{os.path.splitext(path)[1]}); declined"
                return result
            if image.width * image.height > 160_000_000:
                result["reason"] = "image exceeds pixel cap; declined"
                return result
            image.load()
            if getattr(image, "is_animated", False) or \
                    getattr(image, "n_frames", 1) > 1:
                result["reason"] = "animated image: declined"
                return result
            original = image.copy()
            ext = os.path.splitext(path)[1].lower()
            if ext == ".png":
                kw = {"format": "PNG", "optimize": True,
                      "compress_level": 9}
                if image.info.get("icc_profile"):
                    kw["icc_profile"] = image.info["icc_profile"]
                if image.info.get("exif"):
                    kw["exif"] = image.info["exif"]
                if image.info.get("transparency") is not None:
                    kw["transparency"] = image.info["transparency"]
                image.save(staged, **kw)
            else:  # .webp lossless
                kw = {"format": "WEBP", "lossless": True, "quality": 100,
                      "method": 6}
                if image.info.get("icc_profile"):
                    kw["icc_profile"] = image.info["icc_profile"]
                if image.info.get("exif"):
                    kw["exif"] = image.info["exif"]
                image.save(staged, **kw)
        # Verify: same mode/size and byte-identical pixels.
        with Image.open(staged) as check:
            check.load()
            if check.size != original.size or check.mode != original.mode \
                    or check.tobytes() != original.tobytes():
                result["reason"] = "pixel verification failed; kept original"
                return result
        after = os.path.getsize(staged)
        result["after"] = after
        if after >= result["before"]:
            result["reason"] = "already optimal (not smaller)"
            result["after"] = result["before"]
            return result
        ok, error = atomic_io.promote_staged(staged, path, overwrite=True)
        if not ok:
            result["reason"] = error
            result["after"] = result["before"]
            return result
        staged = None  # promoted; nothing to clean
        result["changed"] = True
        return result
    except Exception as e:
        result["reason"] = f"{type(e).__name__}: {e}"
        result["after"] = result["before"]
        return result
    finally:
        if staged:
            from core import atomic_io
            atomic_io._try_delete(staged)


def compress_many(paths):
    results = [compress(p) for p in list(paths or [])[:2000]]
    return {"results": results,
            "changed": sum(1 for r in results if r["changed"]),
            "saved_bytes": sum(r["before"] - r["after"] for r in results
                               if r["changed"])}
