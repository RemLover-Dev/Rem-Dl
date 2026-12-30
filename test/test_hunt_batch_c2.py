"""Regression tests: hunt batch C2 (download / data-loss hardening).

Negative limit must never become unlimited, streamed downloads are
size-capped, publish never clobbers a pre-existing file, failure
cleanup removes only our own .part, .part/.meta symlinks are not
followed, dedup decode is pixel-capped and fail-safe, stale thumb
hints regenerate, the JXL compare in-process fallback is gated, and
the folder-policy mapping is written atomically.
"""
import asyncio
import hashlib
import io
import json
import os
import struct
import zlib

import pytest
from PIL import Image

import Rems_Dl
from core import dedup_store, display_thumb, folder_policy, md5_refetch, shared
from core.shared import BaseDownloader

pytestmark = pytest.mark.usefixtures("bypass_access_guard")


# --- 1. limit / queue / net_config / unknown worker -------------------------

def test_clamp_limit_negative_is_default_not_unlimited():
    assert shared.clamp_limit(-5, 50) == 50
    assert shared.clamp_limit("-5", 20) == 20
    assert shared.clamp_limit("junk", 50) == 50
    assert shared.clamp_limit(None, 50) == 50
    assert shared.clamp_limit(True, 50) == 50
    assert shared.clamp_limit(0, 50) == 0          # explicit unlimited stays
    assert shared.clamp_limit(10 ** 12, 50) == shared.MAX_LIMIT
    assert shared.clamp_limit(7, 50) == 7


def test_normalize_job_clamps_limit_and_net_config():
    job = {"worker": "dan", "tag": "rem", "limit": -5,
           "net_config": {"anti_ban_pause": "junk", "download_retries": 10 ** 9}}
    assert Rems_Dl._normalize_job(job)
    assert job["limit"] == 50                       # dan default, not 0
    assert job["net_config"]["anti_ban_pause"] == 3.0
    assert job["net_config"]["download_retries"] == 100
    job = {"worker": "neko", "category": "cat", "limit": -1,
           "net_config": {"anti_ban_pause": -30, "download_retries": 0}}
    assert Rems_Dl._normalize_job(job)
    assert job["limit"] == 20                       # neko default
    assert job["net_config"] == {"anti_ban_pause": 0.0, "download_retries": 1}


def test_unknown_worker_rejected_at_boundary():
    assert not Rems_Dl._normalize_job({"worker": "nope", "tag": "rem"})
    res = Rems_Dl.handle_queue_add({"worker": "nope", "tag": "rem"})
    assert res["success"] is False
    assert "nope" not in Rems_Dl.DOWNLOAD_QUEUES


def test_dispatch_negative_limit_uses_default(monkeypatch):
    import workers.danbooru as dan_mod
    seen = {}
    monkeypatch.setattr(dan_mod, "worker_danbooru",
                        lambda *a: seen.setdefault("amount", a[1]))
    Rems_Dl._dispatch_worker({"worker": "dan", "tag": "", "limit": -5})
    assert seen["amount"] == 50


def test_queue_length_bounded():
    site = "dan"
    before = Rems_Dl.DOWNLOAD_QUEUES.get(site)
    Rems_Dl.DOWNLOAD_QUEUES[site] = [{"worker": site, "tag": "x"}] * \
        Rems_Dl._MAX_QUEUE_PER_SITE
    try:
        res = Rems_Dl.handle_queue_add({"worker": site, "tag": "rem"})
        assert res == {"success": False, "error": "queue full"}
        assert len(Rems_Dl.DOWNLOAD_QUEUES[site]) == Rems_Dl._MAX_QUEUE_PER_SITE
    finally:
        if before is None:
            Rems_Dl.DOWNLOAD_QUEUES.pop(site, None)
        else:
            Rems_Dl.DOWNLOAD_QUEUES[site] = before


def test_base_downloader_clamps_amount_and_net_config(tmp_path, monkeypatch):
    monkeypatch.setattr(shared, "MASTER_FOLDER", str(tmp_path))
    dl = BaseDownloader("t", "T", -5,
                        {"anti_ban_pause": "junk", "download_retries": -2})
    assert dl.amount == 50
    assert dl.anti_ban_pause == 3.0
    assert dl.dl_retries == 1
    dl = BaseDownloader("t", "T", 10 ** 12,
                        {"anti_ban_pause": 10 ** 9, "download_retries": "junk"})
    assert dl.amount == shared.MAX_LIMIT
    assert dl.anti_ban_pause == 3600.0
    assert dl.dl_retries == 3


# --- 2/3/6. shared download: cap, publish race, symlink ---------------------

class _Content:
    def __init__(self, chunks):
        self.chunks = chunks

    async def iter_chunked(self, n):
        for c in self.chunks:
            yield c


class _Resp:
    def __init__(self, chunks):
        self.status = 200
        self.headers = {"Content-Length": str(sum(len(c) for c in chunks))}
        self.content = _Content(chunks)

    def raise_for_status(self):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        pass


class _Session:
    def __init__(self, chunks):
        self.headers = {}
        self.chunks = chunks
        self.calls = 0

    def get(self, url, headers=None, timeout=None, **kw):
        self.calls += 1
        return _Resp(self.chunks)


def _downloader(tmp_path, monkeypatch, chunks, retries=3):
    monkeypatch.setattr(shared, "MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr(shared, "check_duplicate", lambda *a, **k: None)
    dl = BaseDownloader("t", "T", 10,
                        {"anti_ban_pause": 0, "download_retries": retries})
    dl.log = lambda m: None
    dl.session = _Session(chunks)
    dl.enqueued_count = 1
    return dl


def _run_dl(dl, filepath, filename="img.jpg"):
    async def _finish(*a, **k):
        return True
    dl._finish_download = _finish
    return asyncio.run(dl._async_download_file(
        "http://example.com/img.jpg", filepath, filename, ["rem"], []))


def test_aiohttp_download_over_cap_aborts_and_keeps_existing(tmp_path, monkeypatch):
    monkeypatch.setattr(shared, "MAX_DOWNLOAD_BYTES", 1000)
    dl = _downloader(tmp_path, monkeypatch, [b"x" * 2000])
    fp = os.path.join(dl.site_root, "img.jpg")
    with open(fp, "wb") as f:
        f.write(b"sentinel")
    assert _run_dl(dl, fp) is False
    assert dl.session.calls == 1                    # over-cap never retries
    assert open(fp, "rb").read() == b"sentinel"     # pre-existing untouched
    assert not os.path.exists(fp + ".part")         # own .part cleaned


def test_publish_race_never_clobbers_existing(tmp_path, monkeypatch):
    dl = _downloader(tmp_path, monkeypatch, [b"y" * 500])
    fp = os.path.join(dl.site_root, "img.jpg")
    with open(fp, "wb") as f:
        f.write(b"sentinel")
    assert _run_dl(dl, fp) is False
    assert dl.skipped_count == 1
    assert open(fp, "rb").read() == b"sentinel"
    assert not os.path.exists(fp + ".part")


def test_part_symlink_not_followed(tmp_path, monkeypatch):
    dl = _downloader(tmp_path, monkeypatch, [b"z" * 500])
    fp = os.path.join(dl.site_root, "img.jpg")
    target = tmp_path / "target.bin"
    target.write_bytes(b"sentinel")
    try:
        os.symlink(target, fp + ".part")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    assert _run_dl(dl, fp) is True
    assert target.read_bytes() == b"sentinel"
    assert open(fp, "rb").read() == b"z" * 500


def test_curl_segment_over_cap_aborts(tmp_path, monkeypatch):
    monkeypatch.setattr(shared, "MAX_DOWNLOAD_BYTES", 1000)
    dl = _downloader(tmp_path, monkeypatch, [])
    part = str(tmp_path / "img.jpg.part")

    class CurlResp:
        status_code = 200
        headers = {"Content-Length": "1200"}

        def iter_content(self, n):
            yield b"a" * 600
            yield b"b" * 600

        def close(self):
            pass

    monkeypatch.setattr(shared, "get_following_validated_redirects",
                        lambda fn, url, **kw: CurlResp())
    with pytest.raises(RuntimeError, match="download exceeds"):
        dl._curl_download_segment("http://example.com/i.jpg", part, {},
                                  hashlib.md5(), hashlib.sha1(),
                                  hashlib.sha256())
    assert os.path.getsize(part) == 600             # capped chunk not written


def test_publish_no_clobber_unit(tmp_path):
    part = tmp_path / "a.jpg.part"
    dest = tmp_path / "a.jpg"
    part.write_bytes(b"new")
    dest.write_bytes(b"old")
    assert shared.publish_no_clobber(str(part), str(dest)) is False
    assert dest.read_bytes() == b"old"
    dest.unlink()
    assert shared.publish_no_clobber(str(part), str(dest)) is True
    assert dest.read_bytes() == b"new"
    assert not part.exists()


def test_meta_symlink_not_followed(tmp_path):
    fp = tmp_path / "img.png"
    Image.new("RGB", (4, 4), (255, 0, 0)).save(fp)
    target = tmp_path / "target.bin"
    target.write_bytes(b"sentinel")
    try:
        os.symlink(target, str(fp) + ".meta")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    shared.write_image_metadata(str(fp), ["rem"], [], "dan")
    assert target.read_bytes() == b"sentinel"
    assert shared.read_image_metadata(str(fp)) is not None


# --- 2/3. anime_dl + zerochan ------------------------------------------------

def _curl_resp(payload):
    class Resp:
        status_code = 200
        headers = {"Content-Length": str(len(payload))}

        def iter_content(self, n=None):
            yield payload

        def close(self):
            pass
    return Resp()


def test_anime_over_cap_and_publish_race(tmp_path, monkeypatch):
    import workers.anime_dl as anime_mod
    monkeypatch.setattr(shared, "MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr(anime_mod, "MAX_DOWNLOAD_BYTES", 1000)
    w = anime_mod.AnimeDlWorker("rem", 10,
                                {"anti_ban_pause": 0, "download_retries": 3})
    w.log = lambda m: None
    w.enqueued_count = 1
    payload = b"x" * 2000
    w.curl_session = type("CS", (), {
        "get": lambda self, *a, **k: _curl_resp(payload)})()
    fp = os.path.join(w.tag_dir, "img.jpg")
    os.makedirs(w.tag_dir, exist_ok=True)
    with open(fp, "wb") as f:
        f.write(b"sentinel")
    ok = asyncio.run(w._async_download_file(
        "http://example.com/img.jpg", fp, "img.jpg", [], []))
    assert ok is False and w.failed_count == 1
    assert open(fp, "rb").read() == b"sentinel"
    assert not os.path.exists(fp + ".part")


def test_zerochan_over_cap_and_publish_race(tmp_path, monkeypatch):
    import workers.zerochan as zero_mod
    monkeypatch.setattr(shared, "MASTER_FOLDER", str(tmp_path))
    w = zero_mod.ZerochanWorker("rem", 10,
                                {"anti_ban_pause": 0, "download_retries": 1})
    w.log = lambda m: None
    w.enqueued_count = 1
    payload = b"x" * 2000
    monkeypatch.setattr(zero_mod, "get_following_validated_redirects",
                        lambda fn, url, **kw: _curl_resp(payload))
    w._ensure_curl_session = lambda: type(
        "CS", (), {"get": lambda self, *a, **k: None})()
    fp = os.path.join(w.site_root, "img.jpg")
    with open(fp, "wb") as f:
        f.write(b"sentinel")
    # publish race: verified download, existing file wins
    ok = asyncio.run(w._async_download_file(
        "http://example.com/img.jpg", fp, "img.jpg", [], []))
    assert ok is False and w.skipped_count == 1
    assert open(fp, "rb").read() == b"sentinel"
    assert not os.path.exists(fp + ".part")
    # over cap: aborts, existing file still untouched
    monkeypatch.setattr(zero_mod, "MAX_DOWNLOAD_BYTES", 1000)
    w.enqueued_count = 1
    ok = asyncio.run(w._async_download_file(
        "http://example.com/img.jpg", fp, "img.jpg", [], []))
    assert ok is False and w.failed_count == 1
    assert open(fp, "rb").read() == b"sentinel"
    assert not os.path.exists(fp + ".part")


# --- 2. md5_refetch cap clamp + streaming ------------------------------------

def test_md5_get_streams_to_sink_with_clamped_cap(monkeypatch):
    import curl_cffi.requests as cc_requests
    monkeypatch.setattr(md5_refetch, "_MAX_CONTENT_BYTES", 1000)
    monkeypatch.delenv("USE_PROXY", raising=False)
    md5_refetch._dead_hosts.discard("cdn.donmai.us")

    class Resp:
        status_code = 200

        def iter_content(self, n):
            yield b"a" * 600
            yield b"b" * 600

    monkeypatch.setattr(cc_requests, "get", lambda url, **kw: Resp())
    sink = io.BytesIO()
    with pytest.raises(md5_refetch.HostDead):
        md5_refetch._get("https://cdn.donmai.us/x.jpg", {},
                         parse="content", max_bytes=10 ** 12, sink=sink)
    assert len(sink.getvalue()) == 600              # clamped, not 1e12
    md5_refetch._dead_hosts.discard("cdn.donmai.us")

    class SmallResp:
        status_code = 200

        def iter_content(self, n):
            yield b"a" * 400
            yield b"b" * 400

    monkeypatch.setattr(cc_requests, "get", lambda url, **kw: SmallResp())
    sink = io.BytesIO()
    total = md5_refetch._get("https://cdn.donmai.us/x.jpg", {},
                             parse="content", max_bytes=10 ** 12, sink=sink)
    assert total == 800 and sink.getvalue() == b"a" * 400 + b"b" * 400


def test_md5_upgrade_clamps_api_file_size(tmp_path, monkeypatch):
    monkeypatch.setattr(shared, "MASTER_FOLDER", str(tmp_path))
    path = tmp_path / "123.jpg"
    path.write_bytes(b"re-encoded")
    fresh = b"original bytes"
    seen = {}

    def fake_get(url, params, bearer=None, parse="json", timeout=20, **kw):
        seen["cap"] = kw.get("max_bytes")
        kw["sink"].write(fresh)
        return len(fresh)

    monkeypatch.setattr(md5_refetch, "_get", fake_get)
    post = {"file_url": "https://cdn.donmai.us/x.jpg", "file_ext": "jpg",
            "file_size": 10 ** 15, "md5": hashlib.md5(fresh).hexdigest()}
    assert md5_refetch._upgrade(str(path), post) is True
    assert seen["cap"] == md5_refetch._MAX_CONTENT_BYTES
    assert path.read_bytes() == fresh


# --- 4. dedup pixel cap + is_animated fail-safe + JXL gate -------------------

def _huge_png(path, w=20000, h=20000):
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
                     + chunk(b"IEND", b""))


def test_dedup_pixel_cap_rejects_before_load(tmp_path):
    fp = tmp_path / "huge.png"
    _huge_png(fp)                                   # 400 MP header
    with pytest.raises(ValueError, match="pixel cap"):
        dedup_store.compute_signature(str(fp))
    assert dedup_store.image_quality(str(fp))[0] == 0


def test_is_animated_exception_fails_safe(tmp_path):
    junk = tmp_path / "junk.gif"
    junk.write_bytes(b"not an image at all")
    assert dedup_store.is_animated(str(junk)) is True
    still = tmp_path / "still.png"
    Image.new("RGB", (4, 4)).save(still)
    assert dedup_store.is_animated(str(still)) is False


def test_jxl_compare_inprocess_fallback_gated(tmp_path, monkeypatch):
    from core.jxl.routes import browser_png
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    Image.new("RGB", (8, 8), (255, 0, 0)).save(a)
    Image.new("RGB", (8, 8), (0, 0, 255)).save(b)
    from core.jxl import resources
    monkeypatch.setattr(resources, "memory_budget", lambda: 10 ** 12)
    monkeypatch.setattr(resources, "estimate_memory", lambda *a: 1)
    monkeypatch.delenv("REM_DL_ALLOW_INPROCESS_DECODE", raising=False)
    with pytest.raises(ValueError, match="in-process"):
        browser_png(str(a), str(tmp_path / "cache"), difference_with=str(b))
    monkeypatch.setenv("REM_DL_ALLOW_INPROCESS_DECODE", "1")
    out = browser_png(str(a), str(tmp_path / "cache"), difference_with=str(b))
    assert os.path.isfile(out)


# --- 5. thumb stale hint ------------------------------------------------------

def test_thumb_fast_path_hint_mismatch_regenerates(tmp_path, monkeypatch):
    monkeypatch.setattr(display_thumb, "_thumb_cache_path",
                        lambda full, ext=".jpg": str(tmp_path / f"thumb{ext}"))
    monkeypatch.setattr(display_thumb, "_thumb_source_version",
                        lambda full: [1, 2, 3])
    monkeypatch.setitem(display_thumb._cfg, "ext_video", (".mp4",))
    (tmp_path / "thumb.png").write_bytes(b"stale")
    (tmp_path / "thumb.jpg").write_bytes(b"stale")
    (tmp_path / "thumb.json").write_text(json.dumps(
        {"version": [9, 9, 9], "suffix": ".png"}))
    # edited source: neither the PNG nor the video guess may fast-serve
    assert display_thumb._thumb_want_fast("/x/movie.mp4") is None
    assert display_thumb._thumb_want_fast("/x/pic.png") is None
    # matching hint still fast-serves
    (tmp_path / "thumb.json").write_text(json.dumps(
        {"version": [1, 2, 3], "suffix": ".png"}))
    hit = display_thumb._thumb_want_fast("/x/pic.png")
    assert hit is not None and hit[0].endswith("thumb.png")
    # legacy no-hint video guess unchanged
    (tmp_path / "thumb.json").unlink()
    hit = display_thumb._thumb_want_fast("/x/movie.mp4")
    assert hit is not None and hit[0].endswith("thumb.jpg")


# --- 7. folder_policy mapping atomic ------------------------------------------

def test_folder_policy_mapping_written_atomically(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    mapping = tmp_path / "db" / "folder_rename_map.json"
    monkeypatch.setattr(folder_policy, "DATABASE_DIR", str(tmp_path / "db"))
    monkeypatch.setattr(folder_policy, "MAPPING_FILE", str(mapping))
    folder_policy._rename_tree(str(root), lambda s: s)
    assert json.loads(mapping.read_text(encoding="utf-8")) == {}
    leftovers = [n for n in os.listdir(tmp_path / "db")
                 if n != mapping.name]
    assert leftovers == []                          # no torn temp/backup
