"""Cycle 57: hook arity, hex normalization, claim re-claim, pixiv
exclusion-only, JPEG COM replace, MP4 size-0 mdat."""
import os

from core import shared
from core.dedup_store import DedupStore, normalize_source_md5


def test_hook_typeerror_not_double_invoked(monkeypatch):
    calls = []

    def hook(path, stat):
        calls.append(path)
        raise TypeError("inside hook")

    monkeypatch.setattr(shared, "dedup_replaced_hook", hook)
    shared.cleanup_replaced("/x.jpg", object())
    assert calls == ["/x.jpg"]


def test_normalize_rejects_sign_and_underscore():
    assert normalize_source_md5("+" + "a" * 31) is None
    assert normalize_source_md5("-" + "a" * 31) is None
    assert normalize_source_md5("a_" + "b" * 30) is None
    assert normalize_source_md5("A" * 32) == "a" * 32


def test_reclaim_frees_prior_digest(tmp_path):
    store = DedupStore(str(tmp_path / "d.db"))
    fp = str(tmp_path / "a.jpg")
    assert store.claim_source_md5("a" * 32, fp)[0]
    assert store.claim_source_md5("b" * 32, fp)[0]
    store.release_source_md5(fp)
    # first digest must be claimable by another filepath now
    assert store.claim_source_md5("a" * 32, str(tmp_path / "b.jpg"))[0]
    store.close()


def test_pixiv_exclusion_only_value_empty(tmp_path, monkeypatch):
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    from workers.pixiv import PixivWorker
    w = PixivWorker("search:-tears", 0, "", [], {})
    assert w.value == ""
    assert w.exclude_tags == ["tears"]


def _jpeg(tmp_path):
    from PIL import Image
    p = tmp_path / "a.jpg"
    Image.new("RGB", (8, 8)).save(p, format="JPEG")
    return p


def test_jpeg_rewrite_replaces_com(tmp_path):
    p = _jpeg(tmp_path)
    data = p.read_bytes()
    shared._embed_jpeg(str(p), data, "tags: one")
    shared._embed_jpeg(str(p), p.read_bytes(), "tags: two")
    out = p.read_bytes()
    assert out.count(b"Rems_Dl\n") == 1
    assert b"tags: two" in out and b"tags: one" not in out


def test_jpeg_oversize_strips_stale(tmp_path):
    p = _jpeg(tmp_path)
    shared._embed_jpeg(str(p), p.read_bytes(), "tags: old")
    try:
        shared._embed_jpeg(str(p), p.read_bytes(), "x" * 70000)
    except ValueError:
        pass
    assert b"tags: old" not in p.read_bytes()


def test_mp4_size0_mdat_skips_embed(tmp_path):
    p = tmp_path / "a.mp4"
    ftyp = (16).to_bytes(4, "big") + b"ftyp" + b"isom" + b"\x00" * 4
    mdat = (0).to_bytes(4, "big") + b"mdat" + b"\x11" * 32
    p.write_bytes(ftyp + mdat)
    assert shared._write_mp4_metadata_streaming(str(p), b"payload") is False
    assert p.read_bytes() == ftyp + mdat
    assert not os.path.exists(str(p) + ".meta")
