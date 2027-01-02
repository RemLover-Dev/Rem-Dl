"""Perf tranche lane A pins (2027-01-02): hover warm, learned/tag
cache, rescan dirty-skip, display dedup, PNG probe, vips suffix,
f16 conversion, PNG level 1."""
import struct
import threading
from concurrent.futures import Future
from pathlib import Path

import pytest
from PIL import Image

pytestmark = pytest.mark.usefixtures("bypass_access_guard")

import Rems_Dl
from core import display_thumb, media_worker, optional_engines
from core.atomic_io import write_json, write_lines
from core.database import DatabaseManager
from core.gallery_store import GalleryStore
from core.jobs import submit_shared_info

ROOT = Path(__file__).resolve().parent.parent


def test_hover_warm_uses_open_url_inputs():
    script = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
    # card carries filename+dims; hover passes them to viewerStageUrl
    # exactly like open does, so small direct rasters warm /file/
    assert 'data-filename="${escapeHtml(img.filename' in script
    assert 'data-width="${escapeHtml(img.width' in script
    assert ("viewerStageUrl(c.dataset.full, c.dataset.filename, "
            "c.dataset.width, c.dataset.height)") in script


def test_merge_save_json_skips_unchanged(tmp_path, monkeypatch):
    path = str(tmp_path / "tag_types.json")
    saves = []
    real_save = DatabaseManager.save_json
    monkeypatch.setattr(
        DatabaseManager, "save_json",
        staticmethod(lambda p, d: (saves.append(p), real_save(p, d))[1]))
    assert DatabaseManager.merge_save_json(path, {"a": 1}) == {"a": 1}
    assert DatabaseManager.merge_save_json(path, {"a": 1}) == {"a": 1}
    assert len(saves) == 1  # second merge taught nothing: no rewrite
    assert DatabaseManager.merge_save_json(path, {"b": 2}) == {"a": 1, "b": 2}
    assert len(saves) == 2


def test_write_json_bytes_roundtrip_and_backup(tmp_path):
    path = tmp_path / "store.json"
    write_json(str(path), {"tag": "rem_レム", "n": [1, 2]})
    assert DatabaseManager.load_json(str(path)) == {"tag": "rem_レム", "n": [1, 2]}
    assert (tmp_path / "store.json.bak").read_bytes() == path.read_bytes()
    lines = tmp_path / "lines.txt"
    write_lines(str(lines), ["a\n", "レム\n"])
    assert lines.read_text(encoding="utf-8") == "a\nレム\n"


def test_learned_suggestions_limit_and_site_isolation(monkeypatch):
    import core.database as database_mod
    monkeypatch.setattr(database_mod, "_learned_cache", {
        "kona": ["fire_a", "fire_b", "fire_c"], "other": ["fire_z"]})
    assert DatabaseManager.get_learned_suggestions(
        "kona", "fire", limit=2) == ["fire_a", "fire_b"]
    assert DatabaseManager.get_learned_suggestions("nope", "fire") == []


def _store(tmp_path):
    return GalleryStore(db_path=str(tmp_path / "gallery.db"))


def _entry(**over):
    entry = {"id": "e1", "filename": "a.jpg", "filepath": "a.jpg",
             "site": "kona", "favourite": False,
             "downloaded_at": "2027-01-02T00:00:00",
             "tags": {"tag": ["rem", "blue_hair"], "artist": ["x"]}}
    entry.update(over)
    return entry


def test_gallery_store_tag_counts_and_skip_unchanged(tmp_path):
    store = _store(tmp_path)
    store.save_entries([_entry(), _entry(
        id="e2", filename="b.jpg", filepath="b.jpg", tags={"tag": []})])
    assert store.tag_counts(["e1", "e2", "missing"]) == {"e1": 3}

    statements = []
    store._connect().set_trace_callback(statements.append)
    try:
        # identical re-save (tags reordered): no row upsert, no tag rewrite
        store.save_entries([_entry(tags={
            "artist": ["x"], "tag": ["blue_hair", "rem"]}),
            _entry(id="e2", filename="b.jpg", filepath="b.jpg",
                   tags={"tag": []})])
        writes = [s for s in statements
                  if s.startswith(("INSERT INTO gallery", "DELETE FROM gallery"))]
        assert writes == []
        statements.clear()
        # a real change still writes, and only that entry's tags
        store.save_entries([_entry(favourite=True,
                                   tags={"tag": ["rem"]}),
            _entry(id="e2", filename="b.jpg", filepath="b.jpg",
                   tags={"tag": []})])
        assert any(s.startswith("INSERT INTO gallery") for s in statements)
        assert store.get_tags("e1") == {"tag": ["rem"]}
    finally:
        store._connect().set_trace_callback(None)


def test_submit_shared_info_created_flag_and_inline_publish():
    pending, lock, runs, calls = {}, threading.RLock(), [], []

    class Pool:
        def submit(self, fn):
            runs.append(fn)

    fut, created = submit_shared_info(
        Pool(), pending, lock, "k", lambda k: calls.append(k) or "pool")
    assert created
    joiner, joiner_created = submit_shared_info(
        Pool(), pending, lock, "k", lambda k: "other")
    assert joiner is fut and not joiner_created
    # creator jumps the queue inline and publishes into the shared
    # future; the queued run() then no-ops instead of decoding twice
    fut.set_result("inline")
    runs[0]()
    assert calls == []
    assert joiner.result(timeout=1) == "inline"


def test_generate_display_full_dedupes_inline(monkeypatch):
    calls, runs = [], []

    class Pool:
        def submit(self, fn):
            runs.append(fn)

    monkeypatch.setattr(Rems_Dl, "_display_pool", Pool())
    monkeypatch.setattr(Rems_Dl, "_display_inflight", {})
    monkeypatch.setattr(Rems_Dl, "_display_backlogged", lambda full: True)
    monkeypatch.setattr(
        Rems_Dl, "_make_display_copy",
        lambda full: calls.append(full) or "/cache/x.jpg")
    assert Rems_Dl._generate_display_full("/lib/x.jpg") == "/cache/x.jpg"
    assert calls == ["/lib/x.jpg"]
    runs[0]()  # queued copy must not decode a second time
    assert calls == ["/lib/x.jpg"]

    # a joiner on an existing job never runs its own inline decode
    existing = Future()
    existing.set_result("/cache/y.jpg")
    monkeypatch.setattr(Rems_Dl, "_display_inflight", {"/lib/y.jpg": existing})
    assert Rems_Dl._generate_display_full("/lib/y.jpg") == "/cache/y.jpg"
    assert calls == ["/lib/x.jpg"]


def _chunk(ctype, payload):
    return struct.pack(">I", len(payload)) + ctype + payload + b"\0\0\0\0"


def _png_bytes(extra_chunks=(), size=(64, 32), mode="RGB"):
    import io
    buf = io.BytesIO()
    Image.new(mode, size, (10, 20, 30) if mode == "RGB" else 1000).save(
        buf, format="PNG")
    data = buf.getvalue()
    # insert extra chunks right after IHDR (8 sig + 25 IHDR chunk)
    return data[:33] + b"".join(extra_chunks) + data[33:]


def test_png_probe_cicp_clli_and_chrm_fallback(tmp_path):
    hdr = tmp_path / "hdr.png"
    hdr.write_bytes(_png_bytes([
        _chunk(b"cICP", bytes([9, 16, 0, 1])),
        _chunk(b"cLLI", struct.pack(">II", 10000000, 4000000)),
        _chunk(b"mDCv", b"\0" * 16 + struct.pack(">I", 10000000) + b"\0" * 4),
    ]))
    probe, meta = display_thumb._png_probe(str(hdr))
    assert probe == ((64, 32), "rgb24", "smpte2084", "bt2020", "gbr", "pc")
    assert meta == {"max_cll_nits": 1000, "max_fall_nits": 400,
                    "mastering_peak_nits": 1000}

    plain = tmp_path / "plain.png"
    plain.write_bytes(_png_bytes())
    probe, meta = display_thumb._png_probe(str(plain))
    assert probe[0] == (64, 32) and probe[1] == "rgb24" and meta == {}

    chrm = tmp_path / "chrm.png"
    chrm.write_bytes(_png_bytes([_chunk(b"cHRM", b"\0" * 32)]))
    assert display_thumb._png_probe(str(chrm)) is None  # ffprobe names it
    assert display_thumb._png_probe(str(chrm), allow_chrm=True) is not None


def test_pixel_classify_png_never_ffprobes(tmp_path, monkeypatch):
    path = tmp_path / "deep.png"
    path.write_bytes(_png_bytes(mode="I;16"))
    monkeypatch.setattr(display_thumb, "_contained_path", lambda p: p)
    monkeypatch.setitem(display_thumb._cfg, "ext_video", set())
    monkeypatch.setitem(display_thumb._cfg, "ext_image", {".png"})
    monkeypatch.setattr(
        display_thumb, "_probe_stream",
        lambda p: (_ for _ in ()).throw(AssertionError("ffprobe spawned")))
    info = display_thumb._pixel_classify(str(path))
    assert info is not None and info["deep"]
    assert info["pix_fmt"] == "gray16be" and info["dims"] == (64, 32)


def test_vips_thumbnail_suffixless_out(tmp_path, monkeypatch):
    # fake pyvips: write_to_buffer must get an explicit suffix, since
    # the caller's out path is a .tmp file write_to_file can't infer
    seen = {}

    class FakeImage:
        interpretation = "srgb"
        bands = 3

        def hasalpha(self):
            return False

        def write_to_buffer(self, suffix, **kw):
            seen["suffix"] = suffix
            seen["kw"] = kw
            return b"jpeg-bytes"

    class FakeVips:
        class Image:
            @staticmethod
            def thumbnail(src, px, height=None, size=None):
                return FakeImage()

    monkeypatch.setattr(optional_engines, "vips", lambda: FakeVips)
    out = tmp_path / ".thumb-abc.tmp"
    assert optional_engines.vips_thumbnail("src.png", str(out), 256) == (
        ".jpg", "image/jpeg")
    assert seen["suffix"] == ".jpg"
    assert out.read_bytes() == b"jpeg-bytes"


def test_f16_conversion_byte_identical():
    values = [0.0, -0.0, 0.5, 1.0, 2.5, -1.25, 65504.0, 1e-4,
              float("inf"), float("-inf")]
    raw = struct.pack("<%df" % len(values), *values)
    expected = struct.pack("<%de" % len(values), *values)
    assert media_worker._f32_bytes_to_f16(raw) == expected


def test_display_png_encode_level_1():
    for rel in ("core/media_worker.py", "core/display_thumb.py",
                "core/optional_engines.py"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert '"compress_level": 3' not in text
        assert "compression=3" not in text
        assert "compression=6" not in text
