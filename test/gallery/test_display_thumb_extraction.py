"""Regression tests for the display/thumbnail cluster extraction.

The cluster used to live inline in Rems_Dl.py; it now lives in
core/display_thumb.py and is imported back under the same names.
These pin the behaviors the extraction must not change: identity of
the imported functions, the fit-to-screen skip, the trust guard, and
an actual oversized display copy.
"""
import os

import pytest
from PIL import Image

import Rems_Dl
from core import display_thumb


def test_remm_names_are_the_extracted_functions():
    assert Rems_Dl._make_display_copy is display_thumb._make_display_copy
    assert Rems_Dl._generate_thumb_bytes is display_thumb._generate_thumb_bytes
    assert Rems_Dl._decode_gate is display_thumb._decode_gate


def test_small_image_skips_display_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(tmp_path))
    src = tmp_path / "small.png"
    Image.new("RGB", (100, 80), (1, 2, 3)).save(src)
    assert display_thumb._make_display_copy(str(src)) is None


def test_oversized_image_gets_fit_display_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr(Rems_Dl, "DISPLAY_CACHE_DIR", str(tmp_path / "dcache"))
    src = tmp_path / "big.png"
    Image.new("RGB", (3000, 2000), (9, 9, 9)).save(src)
    out = display_thumb._make_display_copy(str(src))
    assert out and os.path.isfile(out)
    with Image.open(out) as im:
        assert max(im.size) <= display_thumb.VIEWER_DISPLAY_LONG_EDGE


def test_scan_excludes_trash_dirs(tmp_path, monkeypatch):
    """Files deleted into .trash/.dedup-trash (brief move-to-trash era)
    must not resurrect as gallery entries on rescan."""
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(tmp_path))
    Image.new("RGB", (8, 8)).save(tmp_path / "zztrashprobe.jpg")
    trash = tmp_path / ".trash"
    trash.mkdir()
    Image.new("RGB", (8, 8)).save(trash / "zztrashprobe.jpg")
    gallery, _added, _fixed, _checked = Rems_Dl._scan_and_merge_gallery()
    hits = [i for i in gallery["images"] if i.get("filename") == "zztrashprobe.jpg"]
    assert len(hits) == 1
    assert ".trash" not in (hits[0].get("filepath") or "")


def test_thumbnail_trust_guard_still_applies(tmp_path, monkeypatch):
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(tmp_path))
    with pytest.raises(RuntimeError):
        display_thumb._generate_thumb_bytes("/etc/passwd")
    with pytest.raises(OSError):
        with display_thumb._decode_gate("/etc/passwd"):
            pass


def test_to_srgb_converts_embedded_profile_preserving_alpha():
    """Display copies are saved profile-less; a non-sRGB source must be
    converted, not reinterpreted (desaturated until the original swaps)."""
    import base64

    from core.media_worker import _to_srgb

    im = Image.new("RGBA", (4, 4), (200, 30, 30, 128))
    assert _to_srgb(im) is im  # no profile: untouched
    # AdobeRGB (A98) profile: wide-gamut red must move when converted
    im.info["icc_profile"] = base64.b64decode(
        "AAACNAAAAAACEAAAbW50clJHQiBYWVogAAAAAAAAAAAAAAAAYWNzcEFQUEwAAAAAAAAAAAAAAAAA"
        "AAAAAAAAAAAAAAAAAPbWAAEAAAAA0y0AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        "AAAAAAAAAAAAAAAAAAAAAAAKZGVzYwAAAPwAAAB8Y3BydAAAAXgAAAAod3RwdAAAAaAAAAAUYmtw"
        "dAAAAbQAAAAUclRSQwAAAcgAAAAOZ1RSQwAAAdgAAAAOYlRSQwAAAegAAAAOclhZWgAAAfgAAAAU"
        "Z1hZWgAAAgwAAAAUYlhZWgAAAiAAAAAUZGVzYwAAAAAAAAAiQXJ0aWZleCBTb2Z0d2FyZSBBOTgg"
        "SUNDIFByb2ZpbGUgAAAAAAAAAAAAAAAiQXJ0aWZleCBTb2Z0d2FyZSBBOTggSUNDIFByb2ZpbGUg"
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAHRleHQAAAAAQ29weXJpZ2h0IEFydGlm"
        "ZXggU29mdHdhcmUgMjAxOABYWVogAAAAAAAA81EAAQAAAAEWzFhZWiAAAAAAAAAAAAAAAAAAAAAA"
        "Y3VydgAAAAAAAAABAjMAAGN1cnYAAAAAAAAAAQIzAABjdXJ2AAAAAAAAAAECMwAAWFlaIAAAAAAA"
        "AJwYAABPpQAABPxYWVogAAAAAAAANI0AAKAsAAAPlVhZWiAAAAAAAAAmMQAAEC8AAL6c")
    out = _to_srgb(im)
    assert out.mode == "RGBA"
    assert out.getpixel((0, 0))[3] == 128
    assert out.getpixel((0, 0))[:3] != (200, 30, 30)
    bad = Image.new("RGB", (2, 2), (1, 2, 3))
    bad.info["icc_profile"] = b"not a profile"
    assert _to_srgb(bad).getpixel((0, 0)) == (1, 2, 3)  # failure keeps pixels
