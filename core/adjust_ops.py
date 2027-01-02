# Adapted/ported from nomacs 3.22.6 (commit 15949b7),
# ImageLounge/src/DkCore/DkManipulators.cpp, DkManipulatorsIpl.cpp and
# DkImageStorage.cpp (hueSaturation, exposure/exposureMat/gammaMat,
# autoAdjustImage/findHistPeak, normImage, grayscaleImage,
# thresholdImage, gaussianBlur, unsharpMask)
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
# Modifications: ported from C++/Qt/OpenCV to Python/Pillow, 2026-12-31.
# The OpenCV HSV/LUT math is reproduced with Pillow bands and 256-entry
# LUTs (8-bit instead of upstream's 16-bit intermediate; results match
# to within one code value). Alpha is preserved (upstream drops it in
# the OpenCV path). The contrast slider is the standard linear contrast
# formula, not nomacs code — nomacs has no contrast slider; its
# contrast tools are auto-adjust/normalize, ported below. nomacs'
# bundled third-party code (exiv2, LibRaw, libqpsd, QuaZip, Breeze)
# is not used or copied.
"""Image adjustments: the nomacs manipulator set as one chain.

An adjust spec is a plain JSON dict; every key is optional and the
defaults are the identity, so ``{}`` (or None) changes nothing:

  brightness  -100..100   HSV value += brightness/100*255   (nomacs)
  contrast    -100..100   linear contrast around mid-grey  (standard)
  hue         -180..180   HSV hue rotation, degrees        (nomacs)
  saturation  -100..100   HSV saturation *= 1+sat/100      (nomacs)
  gamma       0.05..10    out = in ** (1/gamma)            (nomacs)
  exposure    -9..9       nomacs signed-square slider value; >1 is a
                          soft-clipped gain, <1 an exp(exposure/10)
                          gain (see _exposure_lut)
  offset      -0.5..0.5   added before exposure/gamma      (nomacs)
  auto_adjust bool        per-channel histogram-peak stretch (nomacs)
  normalize   bool        global min/max stretch           (nomacs)
  grayscale   bool        luminance grey                   (nomacs*)
  invert      bool        255 - v                          (nomacs)
  flip_h/flip_v bool                                       (nomacs)
  threshold   None|0..255 binarize (threshold_color keeps channels)
  blur        0..50       gaussian sigma                   (nomacs)
  unsharp     0..50       unsharp sigma (unsharp_amount % weight)

Chain order follows nomacs' manipulator manager order: grayscale,
auto-adjust, normalize, flip, invert, blur, unsharp, threshold,
hue/saturation/brightness, contrast, exposure/offset/gamma.

* nomacs grayscale uses the CIE Lab L channel via OpenCV; Pillow's
  ITU-R 601-2 luma is used here (documented deviation, visually
  equivalent for a grey conversion).
"""
import math

from PIL import Image, ImageFilter, ImageOps

_RANGES = {
    "brightness": (-100.0, 100.0, 0.0),
    "contrast": (-100.0, 100.0, 0.0),
    "hue": (-180.0, 180.0, 0.0),
    "saturation": (-100.0, 100.0, 0.0),
    "gamma": (0.05, 10.0, 1.0),
    "exposure": (-9.0, 9.0, 0.0),
    "offset": (-0.5, 0.5, 0.0),
    "blur": (0.0, 50.0, 0.0),
    "unsharp": (0.0, 50.0, 0.0),
    "unsharp_amount": (0.0, 500.0, 15.0),
}
_FLAGS = ("auto_adjust", "normalize", "grayscale", "invert",
          "flip_h", "flip_v", "threshold_color")
_KEYS = set(_RANGES) | set(_FLAGS) | {"threshold"}


def validate_adjust(adjust):
    """Normalised adjust dict (clamped, identity defaults filled)
    or ValueError for unknown keys / non-numeric values."""
    if adjust is None:
        adjust = {}
    if not isinstance(adjust, dict):
        raise ValueError("adjust must be an object")
    unknown = set(adjust) - _KEYS
    if unknown:
        raise ValueError(f"unknown adjust keys: {sorted(unknown)}")
    out = {}
    for key, (lo, hi, default) in _RANGES.items():
        value = adjust.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value):
            raise ValueError(f"adjust.{key} must be a finite number")
        out[key] = max(lo, min(hi, float(value)))
    for key in _FLAGS:
        value = adjust.get(key, False)
        if not isinstance(value, bool):
            raise ValueError(f"adjust.{key} must be a boolean")
        out[key] = value
    thr = adjust.get("threshold")
    if thr is not None:
        if isinstance(thr, bool) or not isinstance(thr, (int, float)) \
                or not math.isfinite(thr):
            raise ValueError("adjust.threshold must be a number or null")
        thr = max(0, min(255, int(round(thr))))
    out["threshold"] = thr
    return out


def is_identity(adjust):
    """True when a validated adjust spec changes nothing."""
    spec = validate_adjust(adjust)
    return all(spec[k] == _RANGES[k][2] for k in _RANGES
               if k != "unsharp_amount" or spec["unsharp"]) \
        and not any(spec[k] for k in _FLAGS if k != "threshold_color") \
        and spec["threshold"] is None


def describe(adjust):
    """Short human summary of the non-identity steps, for batch logs."""
    spec = validate_adjust(adjust)
    steps = []
    for key in ("grayscale", "auto_adjust", "normalize", "flip_h",
                "flip_v", "invert"):
        if spec[key]:
            steps.append(key.replace("_", "-"))
    if spec["blur"]:
        steps.append(f"blur({spec['blur']:g})")
    if spec["unsharp"]:
        steps.append(f"unsharp({spec['unsharp']:g},"
                     f"{spec['unsharp_amount']:g}%)")
    if spec["threshold"] is not None:
        steps.append(f"threshold({spec['threshold']})")
    for key in ("hue", "saturation", "brightness", "contrast",
                "exposure", "offset"):
        if spec[key]:
            steps.append(f"{key}({spec[key]:+g})")
    if spec["gamma"] != 1.0:
        steps.append(f"gamma({spec['gamma']:g})")
    return ", ".join(steps) if steps else "no adjustment"


def _lut(fn):
    return [max(0, min(255, int(round(fn(v))))) for v in range(256)]


def _apply_lut_rgb(img, lut):
    r, g, b, a = img.split()
    return Image.merge("RGBA", (r.point(lut), g.point(lut),
                                b.point(lut), a))


def _find_hist_peak(hist, quantile=0.005):
    """nomacs findHistPeak: first bin from the top whose cumulative
    share exceeds the quantile (default in DkImageStorage.h)."""
    area = sum(hist)
    if not area:
        return 255
    seen = 0
    for idx in range(255, -1, -1):
        seen += hist[idx]
        if seen / area > quantile:
            return idx
    return 255


def _auto_adjust(img):
    """nomacs autoAdjustImage: per-channel stretch of [min, peak] to
    [0, 255]; a channel already spanning 0..255 (or flat) is retried
    against its histogram peak, then left alone if still full-range.
    (Upstream's ignore flags read maxR-minR for every channel — a bug;
    each channel uses its own range here.)"""
    bands = list(img.split())
    changed = False
    for i in range(3):
        hist = bands[i].histogram()
        lo = next((v for v, n in enumerate(hist) if n), 0)
        hi = next((v for v in range(255, -1, -1) if hist[v]), 255)
        if hi - lo == 0 or hi - lo == 255:
            hi = _find_hist_peak(hist)
        if hi - lo == 0 or hi - lo == 255:
            continue
        span = hi - lo
        bands[i] = bands[i].point(
            _lut(lambda v, lo=lo, hi=hi, span=span:
                 255 if v >= hi else 255.0 * (v - lo) / span))
        changed = True
    return Image.merge("RGBA", bands) if changed else img


def _normalize(img):
    """nomacs normImage: one global min/max stretch over RGB."""
    extrema = [img.getchannel(i).getextrema() for i in range(3)]
    lo = min(e[0] for e in extrema)
    hi = max(e[1] for e in extrema)
    if hi - lo == 0 or (lo == 0 and hi == 255):
        return img
    return _apply_lut_rgb(
        img, _lut(lambda v: 255.0 * (v - lo) / (hi - lo)))


def _hue_sat_brightness(img, hue, sat, brightness):
    """nomacs hueSaturation: HSV hue += hue (degrees), saturation
    *= 1 + sat/100, value += round(brightness/100*255), all clamped.
    Pillow HSV bands are 0..255, so hue degrees scale by 255/360."""
    if not (hue or sat or brightness):
        return img
    alpha = img.getchannel("A")
    h, s, v = img.convert("RGB").convert("HSV").split()
    if hue:
        shift = hue * 255.0 / 360.0
        h = h.point([(i + int(round(shift))) % 256 for i in range(256)])
    if sat:
        factor = 1.0 + sat / 100.0
        s = s.point(_lut(lambda x: x * factor))
    if brightness:
        add = round(brightness / 100.0 * 255.0)
        v = v.point(_lut(lambda x: x + add))
    out = Image.merge("HSV", (h, s, v)).convert("RGB").convert("RGBA")
    out.putalpha(alpha)
    return out


def _contrast(img, contrast):
    if not contrast:
        return img
    c = contrast / 100.0 * 255.0
    factor = (259.0 * (c + 255.0)) / (255.0 * (259.0 - c))
    return _apply_lut_rgb(img, _lut(lambda v: factor * (v - 128) + 128))


def _exposure_lut(exposure, offset, gamma):
    """nomacs exposure(): offset is added in 16-bit space first, then
    exposureMat's soft-clip gain, then gammaMat's pow curve. Ported
    at 8-bit with the same normalized formulas."""
    max_val = 255.0
    if exposure > 1.0:
        # exposureMat coefficients (smooth = 0.5), maxVal scaled to 255
        smooth = 0.5
        c_stops = math.log(exposure) / math.log(2.0)
        lin_range = 2.0 ** (c_stops * 2.0)
        x1 = (max_val + 1.0) / lin_range - 1.0
        y1 = x1 * exposure
        y2 = max_val * (1.0 + (1.0 - smooth) * (exposure - 1.0))
        sq3x = (x1 * x1 * max_val) ** (1.0 / 3.0)
        coef_b = (y2 - y1 + exposure * (3.0 * x1 - 3.0 * sq3x)) \
            / (max_val + 2.0 * x1 - 3.0 * sq3x)
        coef_a = (exposure - coef_b) * 3.0 * (x1 * x1) ** (1.0 / 3.0)
        coef_c = y2 - coef_a * max_val ** (1.0 / 3.0) - coef_b * max_val

    def apply(v):
        val = v + offset * max_val
        if exposure == 0.0:
            out = val
        elif exposure < 1.0:
            out = val * math.exp(exposure / 10.0)
        elif val < x1:
            out = val * exposure
        else:
            out = coef_a * max(val, 0.0) ** (1.0 / 3.0) \
                + coef_b * val + coef_c
        out = max(0.0, min(max_val, out))
        if gamma != 1.0:
            out = (out / max_val) ** (1.0 / gamma) * max_val
        return out

    return _lut(apply)


def apply_adjust(image, adjust):
    """RGBA copy with the adjust chain applied; input not mutated.
    Identity specs return a plain RGBA copy."""
    spec = validate_adjust(adjust)
    img = image.convert("RGBA")
    if is_identity(spec):
        return img
    if spec["grayscale"]:
        alpha = img.getchannel("A")
        img = ImageOps.grayscale(img).convert("RGBA")
        img.putalpha(alpha)
    if spec["auto_adjust"]:
        img = _auto_adjust(img)
    if spec["normalize"]:
        img = _normalize(img)
    if spec["flip_h"]:
        img = img.transpose(Image.FLIP_LEFT_RIGHT)
    if spec["flip_v"]:
        img = img.transpose(Image.FLIP_TOP_BOTTOM)
    if spec["invert"]:
        alpha = img.getchannel("A")
        img = ImageOps.invert(img.convert("RGB")).convert("RGBA")
        img.putalpha(alpha)
    if spec["blur"]:
        alpha = img.getchannel("A")
        img = img.convert("RGB").filter(
            ImageFilter.GaussianBlur(spec["blur"])).convert("RGBA")
        img.putalpha(alpha)
    if spec["unsharp"]:
        # nomacs: addWeighted(img, 1+amount/100, blurred, -amount/100)
        # == img + amount/100 * (img - blurred) == Pillow percent.
        alpha = img.getchannel("A")
        img = img.convert("RGB").filter(ImageFilter.UnsharpMask(
            radius=spec["unsharp"],
            percent=int(round(spec["unsharp_amount"])),
            threshold=0)).convert("RGBA")
        img.putalpha(alpha)
    if spec["threshold"] is not None:
        thr = spec["threshold"]
        lut = [255 if v > thr else 0 for v in range(256)]
        if spec["threshold_color"]:
            img = _apply_lut_rgb(img, lut)
        else:
            alpha = img.getchannel("A")
            img = ImageOps.grayscale(img).point(lut).convert("RGBA")
            img.putalpha(alpha)
    img = _hue_sat_brightness(img, spec["hue"], spec["saturation"],
                              spec["brightness"])
    img = _contrast(img, spec["contrast"])
    if spec["exposure"] or spec["offset"] or spec["gamma"] != 1.0:
        img = _apply_lut_rgb(img, _exposure_lut(
            spec["exposure"], spec["offset"], spec["gamma"]))
    return img
