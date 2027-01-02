import os

from core import library_features as lf
from core.thumbhash import encode
from core import optional_engines


def test_relations_expand(tmp_path):
    lf.configure(str(tmp_path / "lf.json"))
    assert lf.set_relation("siblings", "cat_ears", ["animal ears"])
    assert lf.set_relation("parents", "animal ears", ["ears"])
    # Hydrus semantics: searching a parent finds child-tagged images;
    # searching the child does not match parent-only images.
    assert lf.expand_term("ears") == {"ears", "animal ears", "cat ears"}
    assert lf.expand_term("cat ears") == {"cat ears", "animal ears"}
    assert lf.expand_term("animal ears") == {"animal ears", "cat ears"}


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


def test_codecs_pixel_buffer_grayscale(tmp_path, monkeypatch):
    import pytest
    np = pytest.importorskip("numpy")
    from core import optional_engines as oe

    class Fake:
        arr = None
        def ultrahdr_check(self, data):
            return False
        def exr_decode(self, data):
            return self.arr
        def heif_decode(self, data):
            return self.arr

    fake = Fake()
    monkeypatch.setattr(oe, "codecs", lambda: fake)
    src = tmp_path / "gray.heic"
    src.write_bytes(b"x")
    for arr, alpha in [
            (np.full((2, 3), 128, np.uint8), 1.0),
            (np.full((2, 3, 1), 32768, np.uint16), 1.0),
            (np.dstack([np.full((2, 3), 128, np.uint8),
                        np.full((2, 3), 64, np.uint8)]), 64 / 255),
            (np.full((2, 3, 3), 2 ** 31, np.uint32), 1.0)]:
        fake.arr = arr
        out = oe.codecs_pixel_buffer(str(src))
        assert out is not None
        w, h, fmt, hdr, payload = out
        planes = np.frombuffer(payload, "<f2").reshape(4, h, w)
        assert not hdr
        assert abs(float(planes[0, 0, 0]) - float(planes[2, 0, 0])) < 0.01
        assert abs(float(planes[3, 0, 0]) - alpha) < 0.01
    for bad in [np.zeros((2, 3, 5), np.float32),
                np.zeros((0, 3, 3), np.float32),
                np.zeros((2, 3, 3), np.int16)]:
        fake.arr = bad
        assert oe.codecs_pixel_buffer(str(src)) is None


def test_relations_do_not_bleed_across_configure(tmp_path):
    lf.configure(str(tmp_path / "a.json"))
    lf.set_relation("siblings", "cat", ["animal"])
    lf.configure(str(tmp_path / "b.json"))
    assert lf.expand_term("cat") == {"cat"}
    assert lf.set_relation("siblings", "  ", ["x"]) is False


def test_malformed_relations_file_sanitized(tmp_path):
    import json
    path = tmp_path / "lf.json"
    path.write_text(json.dumps(
        {"siblings": {"cat": "animal", "dog": ["pet", 3]},
         "parents": {}, "source_filters": {"s": {"blacklist": "bad"}}}))
    lf.configure(str(path))
    assert lf.expand_term("cat") == {"cat"}
    assert lf.expand_term("dog") == {"dog", "pet"}
    assert lf.filter_import_tags("s", ["bad", "good"]) == ["bad", "good"]


def test_relation_validation_and_predicate_hardening(tmp_path):
    lf.configure(str(tmp_path / "lf.json"))
    assert lf.set_relation("siblings", "x", "cat") is False
    assert lf.set_relation("siblings", "x", 123) is False
    assert lf.set_source_filter("S", "good", []) is False
    assert lf.set_source_filter("Danbooru", [], ["bad"])
    assert lf.filter_import_tags("danbooru", ["bad", "good"]) == ["good"]
    preds, _ = lf.parse_system_terms("system:width>², system:width>5")
    assert preds == [("width", ">", 5.0, False)]
    rows = [{"filepath": "a.png", "width": "1920px"},
            {"filepath": "b.png", "width": -1},
            {"filepath": "c.png", "width": 100}]
    out = lf.apply_system_predicates(rows, [("width", "<", 800.0, False)])
    assert [r["filepath"] for r in out] == ["c.png"]
    # filesize resolves master-relative paths; unknown fails both ways
    (tmp_path / "big.bin").write_bytes(b"x" * 10)
    rows = [{"filepath": "big.bin"}, {"filepath": "gone.bin"}]
    resolve = lambda p: str(tmp_path / p)
    out = lf.apply_system_predicates(
        rows, [("filesize", ">", 5.0, False)], resolve=resolve)
    assert [r["filepath"] for r in out] == ["big.bin"]
    out = lf.apply_system_predicates(
        rows, [("filesize", ">", 5.0, True)], resolve=resolve)
    assert out == []
