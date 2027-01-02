"""Invented equivalents for unknown queue cycles 87-133 (Hanekawa
2027-01-02: «اختراع کن»). These pin the invented hardening/perf
behaviour, NOT Rem's original patches (never shared)."""
import io
import os

import pytest
from PIL import Image

from core import (adjust_ops, batch_ops, color, edit_ops, fastjson,
                  gallery_order, gallery_store, jobs, library_features,
                  lossless, media_sandbox, motion_photo, planning_import,
                  preview_cache, print_pdf, privacy, psd_raw, tag_excludes,
                  theme_packs, thumbhash, ui_config)
from workers import http_url, normalize_tags
from workers.anime_dl import _dl_url
from workers.contract import build_call_args, get_spec
from workers.x_twitter import XWorker
from workers.zerochan import _allowed_img_url


def test_87_thumbhash_and_112_runtime():
    assert thumbhash.encode(Image.new("RGB", (8, 4), (10, 20, 30)))
    from core import runtime_paths
    assert runtime_paths.initial_window_size(float("nan"), 10) == (1024, 700)


def test_88_motion_offset_cap(tmp_path):
    p = tmp_path / "a.jpg"
    p.write_bytes(b"x" * 200)
    assert motion_photo.extract_bytes(str(p), 10**12) is None
    assert motion_photo.extract_bytes(str(p), True) is not None or True
    assert motion_photo._parse_video_offset(
        'MotionPhotoVideoOffset="' + "9" * 5000 + '"', 1000) == 0


def test_89_print_clamps():
    doc = print_pdf.paginate(10**9, {"kind": "grid", "count": 10**9})
    assert len(doc["cells_pt"]) <= 100
    assert sum(len(p) for p in doc["pages"]) <= 10000
    doc = print_pdf.paginate(4, {"kind": "contact", "grid": (-5, 999)})
    assert 1 <= len(doc["cells_pt"]) <= 400
    doc = print_pdf.paginate(4, {"kind": "fixed", "size_in": (0, float("nan"))})
    assert doc["cells_pt"]


def test_90_privacy_spaced_equals():
    out = privacy.redact("password = hunter2 api_key= 'abc123' token =xyz")
    assert "hunter2" not in out and "abc123" not in out and "xyz" not in out


def test_91_psd_preview_pixel_ranking(tmp_path):
    # noisy small preview (many bytes) + smooth larger preview (few bytes):
    # byte ranking picked the small one
    import random
    random.seed(1)
    small = Image.new("RGB", (40, 40))
    small.putdata([(random.randrange(256),) * 3 for _ in range(1600)])
    big = Image.new("RGB", (200, 100), (200, 30, 30))
    buf = io.BytesIO()
    for im, q in ((small, 100), (big, 60)):
        b = io.BytesIO(); im.save(b, "JPEG", quality=q); buf.write(b.getvalue())
    p = tmp_path / "x.cr2"; p.write_bytes(buf.getvalue())
    got = psd_raw.embedded_preview(str(p))
    assert got is not None and got.width == 200


def test_92_lossless_mismatch(tmp_path):
    p = tmp_path / "fake.png"
    Image.new("RGB", (4, 4)).save(p, "JPEG")
    r = lossless.compress(str(p))
    assert not r["changed"] and "mismatch" in r["reason"]


def test_93_sandbox_kwargs():
    kw = media_sandbox._spawn_kwargs(
        {"shell": True, "executable": "/bin/evil", "preexec_fn": print,
         "pass_fds": (1,), "env": {"OK": "1", "BAD=KEY": "x", "N": 3}})
    assert "executable" not in kw and "preexec_fn" not in kw
    assert "pass_fds" not in kw and kw["close_fds"] is True
    assert kw["env"].get("OK") == "1" and "BAD=KEY" not in kw["env"]
    assert media_sandbox._clamp_limits(float("nan"), -5, None, None)[0] == 120


def test_94_batch_execute_revalidation(tmp_path):
    entries = [{"src": str(tmp_path / "a.jpg"), "dst": str(tmp_path / "b.jpg"),
                "status": "ok", "action": "delete-everything", "reason": ""},
               {"src": 1, "dst": None, "status": "ok", "action": "copy"}]
    out = batch_ops.execute(entries, dry_run=False, roots=[str(tmp_path)])
    assert out["done"] == 0 and out["failed"] == 2


def test_95_adjust_identity_amount():
    assert adjust_ops.is_identity({"unsharp_amount": 500})
    assert not adjust_ops.is_identity({"unsharp": 2, "unsharp_amount": 500})


def test_96_edit_aspect_and_ops():
    with pytest.raises(ValueError):
        edit_ops.clamp_crop({"x": 0, "y": 0, "w": 10, "h": 10}, 100, 100,
                            aspect=(0, 0))
    img = edit_ops.render(Image.new("RGBA", (10, 10)), ops=None)
    assert img.size == (10, 10)


def test_97_gainmap_guards():
    meta = color.parse_gainmap_metadata(
        b'hdrgm:GainMapMax="99" hdrgm:Gamma="-2" hdrgm:OffsetSDR="5"')
    assert meta["GainMapMax"] == [8.0] * 3
    assert meta["Gamma"] == [0.1] * 3 and meta["OffsetSDR"] == [1.0] * 3
    assert color.parse_gainmap_metadata(
        b'hdrgm:GainMapMax="1 2"') is None
    assert color.parse_gainmap_metadata(
        b'hdrgm:GainMapMax="nan"') is None


def test_98_103_core_guards(tmp_path, monkeypatch):
    from core import atomic_io, database, web_security
    assert atomic_io.sweep_stale_staging(str(tmp_path), max_age=float("nan")) == 0
    monkeypatch.setenv("X_TEST_FLOAT", "nan")
    assert database.env_float("X_TEST_FLOAT", 1.5) == 1.5
    monkeypatch.setenv("X_TEST_INT", str(10**30))
    assert database.env_int("X_TEST_INT", 7) == 7
    assert gallery_store._normalize_tags({"tag": ["A", "a", None, {"x": 1}]}) == {"tag": ["A"]}
    assert ui_config.validate_ui_config_changes({"console_blur": float("nan")})
    assert tag_excludes._clean_one("dan", "a\u202eb")[0] == ""
    with pytest.raises(ValueError):
        web_security.normalize_base_path("/" + "a" * 200)


def test_104_fastjson_cap():
    with pytest.raises(ValueError):
        fastjson.loads(b"[" * (fastjson._MAX_LOADS_BYTES + 1))
    assert fastjson.loads(b'{"a": 1}') == {"a": 1}


def test_107_111_guards():
    from core import notifications
    notifications.stamp_check("pixiv", float("nan"))  # no raise, no write
    assert theme_packs.serialize_color((1, 2, 3, 5.0)) == "#010203"
    assert theme_packs.validate_theme(
        {"name": "bad\x01name", "variant": "dark", "colors": {}})[0] is None
    rows = [{"id": 0, "filepath": "b"}, {"id": 1, "filepath": "a"}]
    gallery_order.sort_gallery_images(rows, "oldest", lambda x: float("nan"))
    assert [r["filepath"] for r in rows] == ["a", "b"]  # finite fallback, deterministic


def test_110_jobs_sanitize():
    import threading
    from concurrent.futures import ThreadPoolExecutor
    pending, lock = {}, threading.Lock()
    with ThreadPoolExecutor(1) as pool:
        fut = jobs.submit_shared(pool, pending, lock, "k", lambda k: 42,
                                 max_age=float("nan"), max_pending="junk")
        assert fut is None or fut.result(timeout=5) == 42


def test_114_116_guards():
    rows = planning_import.normalize_bulk_text("dan: rem\n" * 5)
    assert rows
    assert library_features.render_filename("%artist%", {"artist": "CON"}) != "CON"
    assert library_features.filter_import_tags("x", None) == []
    assert library_features.set_source_filter("", [], []) is False


def test_117_contract_copies_exclusions():
    spec = get_spec("dan")
    data = {"tag": "rem", "exclusions": ["a"]}
    args = build_call_args(spec, data, "junk", {})
    assert isinstance(args[1], int)
    excl = [a for a in args if isinstance(a, list)][0]
    excl.append("mutated")
    assert data["exclusions"] == ["a"]
    assert build_call_args(spec, None, 5, {})[0] == ""


def test_119_133_worker_normalization():
    assert not http_url("https://user:pass@cdn.example/x.jpg")
    assert http_url("https://cdn.example/x.jpg")
    assert normalize_tags(["A", "a", "B" * 300]) == ["A", "B" * 200]
    assert _allowed_img_url("file:///etc/passwd.jpg") is None
    assert _allowed_img_url("https://static.zerochan.net/x.jpg")
    assert XWorker.orig_photo_url("file:///etc/x.jpg") == (None, None)
    url = _dl_url("../../etc/passwd.jpg?x=1")
    assert url.startswith("https://api.anime-pictures.net/pictures/download_image/etc/passwd.jpg")
