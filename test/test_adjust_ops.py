"""Lane N: nomacs manipulator port (adjust chain), PaintPlugin ops
(fill-rect / blur region / filled arrowhead), batch profile chains."""
import os

import pytest
from PIL import Image

from core import adjust_ops, batch_ops, edit_ops


def _img(color=(100, 150, 200), size=(40, 30)):
    return Image.new("RGB", size, color)


def test_identity_and_validation():
    out = adjust_ops.apply_adjust(_img(), None)
    assert out.mode == "RGBA"
    assert out.getpixel((0, 0)) == (100, 150, 200, 255)
    assert adjust_ops.is_identity({})
    assert adjust_ops.is_identity({"gamma": 1, "brightness": 0})
    assert not adjust_ops.is_identity({"brightness": 1})
    # out-of-range values clamp to the nomacs slider ranges
    spec = adjust_ops.validate_adjust({"brightness": 999, "hue": -999,
                                       "gamma": 0})
    assert spec["brightness"] == 100
    assert spec["hue"] == -180
    assert spec["gamma"] == 0.05
    with pytest.raises(ValueError):
        adjust_ops.validate_adjust({"resize": 2})  # not a manipulator
    with pytest.raises(ValueError):
        adjust_ops.validate_adjust({"brightness": "lots"})
    with pytest.raises(ValueError):
        adjust_ops.validate_adjust({"invert": 1})


def test_hue_saturation_brightness_formulas():
    # brightness +50: HSV value += round(50/100*255) = 128, clamped
    px = adjust_ops.apply_adjust(_img(), {"brightness": 50}).getpixel((0, 0))
    assert px[2] == 255 and px[0] > 100
    # saturation -100 collapses to the value channel (nomacs satN = 0)
    px = adjust_ops.apply_adjust(_img(), {"saturation": -100}).getpixel((0, 0))
    assert px[0] == px[1] == px[2] == 200
    # hue +120 rotates channels (blue-dominant becomes red-dominant)
    px = adjust_ops.apply_adjust(_img(), {"hue": 120}).getpixel((0, 0))
    assert px[0] > px[1] and px[0] > px[2]
    # hue 180 twice returns (wrap), alpha preserved
    img = Image.new("RGBA", (4, 4), (100, 150, 200, 77))
    out = adjust_ops.apply_adjust(
        adjust_ops.apply_adjust(img, {"hue": 180}), {"hue": 180})
    assert out.getpixel((0, 0))[3] == 77
    for got, want in zip(out.getpixel((0, 0))[:3], (100, 150, 200)):
        assert abs(got - want) <= 5  # HSV band quantization


def test_contrast_gamma_exposure_offset():
    # contrast pivots around mid-grey: dark gets darker, bright brighter
    dark = adjust_ops.apply_adjust(_img((60, 60, 60)),
                                   {"contrast": 50}).getpixel((0, 0))
    bright = adjust_ops.apply_adjust(_img((200, 200, 200)),
                                     {"contrast": 50}).getpixel((0, 0))
    assert dark[0] < 60 and bright[0] > 200
    # gamma 2.2 brightens mids: (100/255)**(1/2.2)*255 ~= 167
    px = adjust_ops.apply_adjust(_img(), {"gamma": 2.2}).getpixel((0, 0))
    assert abs(px[0] - 167) <= 1
    # gamma < 1 darkens
    px = adjust_ops.apply_adjust(_img(), {"gamma": 0.5}).getpixel((0, 0))
    assert px[0] < 100
    # offset adds before gamma: +0.2 -> +51 code values
    px = adjust_ops.apply_adjust(_img(), {"offset": 0.2}).getpixel((0, 0))
    assert px == (151, 201, 251, 255)
    # exposure < 1 is exp(exposure/10) gain (nomacs exposureMat)
    px = adjust_ops.apply_adjust(_img(), {"exposure": -4}).getpixel((0, 0))
    assert abs(px[0] - round(100 * 0.6703)) <= 1
    # exposure > 1 soft-clips: monotone, never wraps past 255
    lut = adjust_ops._exposure_lut(4.0, 0.0, 1.0)
    assert lut == sorted(lut) and lut[255] == 255 and lut[10] > 10


def test_auto_adjust_normalize_grayscale_invert_threshold():
    img = Image.new("RGB", (2, 1))
    img.putdata([(50, 60, 70), (150, 160, 170)])
    out = adjust_ops.apply_adjust(img, {"normalize": True})
    assert out.getpixel((0, 0))[:3] == (0, 21, 42)
    assert out.getpixel((1, 0))[:3] == (212, 234, 255)
    # already full-range: normalize is a no-op (nomacs returns false)
    full = Image.new("RGB", (2, 1))
    full.putdata([(0, 0, 0), (255, 255, 255)])
    assert adjust_ops.apply_adjust(full, {"normalize": True}) \
        .getpixel((1, 0))[:3] == (255, 255, 255)
    # auto-adjust stretches each channel to its histogram peak
    out = adjust_ops.apply_adjust(img, {"auto_adjust": True})
    assert out.getpixel((0, 0))[:3] == (0, 0, 0)
    assert out.getpixel((1, 0))[:3] == (255, 255, 255)
    px = adjust_ops.apply_adjust(_img(), {"grayscale": True}).getpixel((0, 0))
    assert px[0] == px[1] == px[2]
    px = adjust_ops.apply_adjust(_img(), {"invert": True}).getpixel((0, 0))
    assert px == (155, 105, 55, 255)
    px = adjust_ops.apply_adjust(_img(), {"threshold": 128}).getpixel((0, 0))
    assert px[:3] in ((0, 0, 0), (255, 255, 255))
    px = adjust_ops.apply_adjust(
        _img(), {"threshold": 128, "threshold_color": True}).getpixel((0, 0))
    assert px == (0, 255, 255, 255)


def test_flip_blur_unsharp_and_describe():
    img = Image.new("RGB", (2, 1))
    img.putdata([(255, 0, 0), (0, 0, 255)])
    out = adjust_ops.apply_adjust(img, {"flip_h": True})
    assert out.getpixel((0, 0))[:3] == (0, 0, 255)
    noisy = Image.new("RGB", (20, 20), (0, 0, 0))
    noisy.putpixel((10, 10), (255, 255, 255))
    blurred = adjust_ops.apply_adjust(noisy, {"blur": 3})
    assert 0 < blurred.getpixel((10, 10))[0] < 255
    sharp = adjust_ops.apply_adjust(noisy, {"unsharp": 2,
                                            "unsharp_amount": 100})
    assert sharp.getpixel((10, 10))[0] == 255
    assert adjust_ops.describe({"auto_adjust": True, "gamma": 2}) \
        == "auto-adjust, gamma(2)"
    assert adjust_ops.describe({}) == "no adjustment"


def test_paint_ops_fill_blur_arrow():
    img = Image.new("RGB", (100, 80), (10, 20, 30))
    for x in range(30, 70):  # stripes the blur must smear
        for y in range(10, 40):
            img.putpixel((x, y), (255, 255, 255) if x % 2 else (0, 0, 0))
    ops = [
        {"type": "fill-rect", "x0": 5, "y0": 5, "x1": 20, "y1": 20,
         "color": "#ff0000"},
        {"type": "blur", "x0": 30, "y0": 10, "x1": 69, "y1": 39,
         "width": 6},
        {"type": "arrow", "x0": 5, "y0": 70, "x1": 90, "y1": 70,
         "color": "#00ff00", "width": 3},
    ]
    out = edit_ops.render(img, ops=ops)
    assert out.getpixel((12, 12))[:3] == (255, 0, 0)      # filled
    mid = out.getpixel((50, 25))[0]
    assert 40 < mid < 215                                   # smeared
    assert out.getpixel((88, 70))[:3] == (0, 255, 0)       # arrow tip
    assert out.getpixel((70, 66))[:3] == (0, 255, 0)       # filled head
    with pytest.raises(ValueError):
        edit_ops.validate_ops([{"type": "spray-can"}], 100, 80)


def test_edit_export_with_adjust(tmp_path):
    src = tmp_path / "a.png"
    _img().save(src)
    dst = tmp_path / "a_edited.png"
    edit_ops.export_edit(str(src), str(dst), adjust={"invert": True})
    assert Image.open(dst).getpixel((0, 0))[:3] == (155, 105, 55)
    # original untouched (non-destructive save-as)
    assert Image.open(src).getpixel((0, 0))[:3] == (100, 150, 200)


def test_batch_profile_chain(tmp_path):
    src = tmp_path / "a.png"
    _img((200, 100, 50)).save(src)
    dest = tmp_path / "out"
    entries = batch_ops.plan([str(src)], str(dest),
                             profile="png-grayscale",
                             roots=[str(tmp_path)])
    dry = batch_ops.execute(entries, dry_run=True, roots=[str(tmp_path)])
    assert "[grayscale]" in dry["log"][0] and not dest.exists()
    done = batch_ops.execute(entries, dry_run=False, roots=[str(tmp_path)])
    assert "[grayscale]" in done["log"][0]
    px = Image.open(dest / "a.png").getpixel((0, 0))
    assert px[0] == px[1] == px[2]
    # explicit adjust overrides the profile chain
    entries = batch_ops.plan([str(src)], str(tmp_path / "out2"),
                             profile="jpeg-web",
                             adjust={"invert": True},
                             roots=[str(tmp_path)])
    assert entries[0]["adjust"]["invert"] is True
    # copy/move refuse adjustments instead of ignoring them
    with pytest.raises(ValueError):
        batch_ops.plan([str(src)], str(dest), action="copy",
                       adjust={"invert": True}, roots=[str(tmp_path)])
    with pytest.raises(ValueError):
        batch_ops.plan([str(src)], str(dest), adjust={"bogus": 1},
                       roots=[str(tmp_path)])
    # every shipped profile is valid and rename/resize-free
    for name, spec in batch_ops.PROFILES.items():
        assert "rename" not in spec and "resize" not in spec, name
        batch_ops.plan([str(src)], str(tmp_path / "probe"), profile=name,
                       roots=[str(tmp_path)])
    assert os.path.exists(src)
