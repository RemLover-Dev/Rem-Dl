import os

from core import library_features as lf
from core.thumbhash import encode
from core import optional_engines


def test_relations_expand(tmp_path):
    lf.configure(str(tmp_path / "lf.json"))
    assert lf.set_relation("siblings", "cat_ears", ["animal ears"])
    assert lf.set_relation("parents", "animal ears", ["ears"])
    assert lf.expand_term("cat ears") == {"cat ears", "animal ears", "ears"}


def test_system_predicates():
    preds, rest = lf.parse_system_terms(
        "system:filesize>2mb, system:rating=explicit, -system:duplicate, cat")
    assert rest == "cat"
    assert ("filesize", ">", 2 * 1024 ** 2, False) in preds
    images = [{"filepath": "/a", "rating": "explicit"},
              {"filepath": "/b", "rating": "safe"}]
    out = lf.apply_system_predicates(
        images, [p for p in preds if p[0] in ("rating", "duplicate")],
        dup_paths=["/a"])
    assert out == []  # rating=explicit + -duplicate excludes both


def test_filename_template():
    name = lf.render_filename("%artist% - %character% %md5%.%ext%",
                              {"artist": "a/b", "character": "c",
                               "md5": "abc", "ext": "png"})
    assert name == "a_b - c abc.png"
    assert lf.render_filename("%unknown%", {}) == ""


def test_source_filter(tmp_path):
    lf.configure(str(tmp_path / "lf.json"))
    lf.set_source_filter("danbooru", [], ["bad_tag"])
    assert lf.filter_import_tags("danbooru", ["good", "bad tag"]) == ["good"]


def test_thumbhash_roundtrip_size():
    from PIL import Image
    im = Image.new("RGB", (64, 32), (200, 30, 30))
    h = encode(im)
    assert h and len(h) <= 28


def test_optional_engines_graceful():
    avail = optional_engines.availability()
    assert set(avail) == {"pyvips", "imagecodecs", "psd_tools", "rawpy"}
    assert optional_engines.codecs_pixel_buffer("/nonexistent.exr") is None
    assert optional_engines.vips_thumbnail("/nonexistent.png", "/tmp/x.jpg", 64) is None


def test_system_terms_spaces_and_malformed():
    # Long space runs after the operator must parse (and must not
    # backtrack): value present -> predicate, value absent -> rest.
    preds, rest = lf.parse_system_terms(
        "system:width>" + " " * 5000 + "1920, cat")
    assert preds == [("width", ">", 1920.0, False)] and rest == "cat"
    preds, rest = lf.parse_system_terms("system:width>" + " " * 5000)
    assert preds == [] and "system:width>" in rest
    preds, _ = lf.parse_system_terms(
        "system:filesize >= 2 mb, -system:height<800, "
        "system:rating = explicit")
    assert ("filesize", ">=", 2 * 1024 ** 2, False) in preds
    assert ("height", "<", 800.0, True) in preds
    assert ("rating", "=", "explicit", False) in preds
    # Malformed comparisons stay in the remainder, never predicate.
    preds, rest = lf.parse_system_terms("system:widthx>5, system:width>")
    assert preds == [] and "system:widthx>5" in rest
