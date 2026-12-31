"""ImageGlass adoption lane (GPL-3.0-only, commit 14efc11 upstream):
thumbnail LRU, SaveStaging promote, codec registry decline, HDR tone
curves, folder watch, motion photo, print-to-PDF, slideshow pause,
lossless tool."""
import io
import os
import struct
import subprocess
import time
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent


def _mp4(payload=b"x" * 64):
    return struct.pack(">I", 24) + b"ftypisom" + b"\x00" * 12 + payload


# --- SaveStaging ---------------------------------------------------------

def test_promote_staged_strategies(tmp_path):
    from core import atomic_io
    dest = tmp_path / "a.png"
    dest.write_bytes(b"old")
    staged = atomic_io.stage_path(dest)
    assert staged.endswith(".png")  # real extension stays last
    Path(staged).write_bytes(b"new-content")
    ok, err = atomic_io.promote_staged(staged, dest)
    assert (ok, err) == (True, "")
    assert dest.read_bytes() == b"new-content"
    # empty staged never touches the destination
    staged = atomic_io.stage_path(dest)
    Path(staged).write_bytes(b"")
    ok, err = atomic_io.promote_staged(staged, dest)
    assert not ok and "No image data" in err
    assert dest.read_bytes() == b"new-content"
    # no-clobber: existing destination is a failure, not a replacement
    staged = atomic_io.stage_path(dest)
    Path(staged).write_bytes(b"other")
    ok, err = atomic_io.promote_staged(staged, dest, overwrite=False)
    assert not ok and "no-clobber" in err
    assert dest.read_bytes() == b"new-content"
    atomic_io._try_delete(staged)
    # scanner-held destination: replace fails twice, then succeeds
    real_replace = os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError("held by scanner")
        return real_replace(src, dst)
    staged = atomic_io.stage_path(dest)
    Path(staged).write_bytes(b"third")
    import unittest.mock as mock
    with mock.patch.object(atomic_io.os, "replace", flaky):
        ok, err = atomic_io.promote_staged(
            staged, dest, _sleep=lambda s: None)
    assert ok and dest.read_bytes() == b"third" and calls["n"] == 3


def test_sweep_stale_staging(tmp_path):
    from core import atomic_io
    fresh = tmp_path / (atomic_io.STAGING_PREFIX + "fresh.png")
    stale = tmp_path / (atomic_io.STAGING_PREFIX + "stale.png")
    fresh.write_bytes(b"x")
    stale.write_bytes(b"x")
    old = time.time() - 3600
    os.utime(stale, (old, old))
    assert atomic_io.sweep_stale_staging(tmp_path) == 1
    assert fresh.exists() and not stale.exists()


def test_batch_copy_move_staged(tmp_path):
    from core import batch_ops
    src = tmp_path / "in.png"
    Image.new("RGB", (8, 8), (255, 0, 0)).save(src)
    out = tmp_path / "out"
    entries = batch_ops.plan([str(src)], str(out), action="copy", roots=[str(tmp_path)])
    result = batch_ops.execute(entries, dry_run=False,
                               roots=[str(tmp_path)])
    assert result["done"] == 1 and (out / "in.png").exists()
    assert not list(out.glob(".rems-save-*"))  # no staging leftovers
    entries = batch_ops.plan([str(src)], str(out), action="move", roots=[str(tmp_path)])
    result = batch_ops.execute(entries, dry_run=False,
                               roots=[str(tmp_path)])
    assert result["skipped"] == 1 and src.exists()  # no-clobber


# --- Thumbnail LRU -------------------------------------------------------

def test_thumb_cache_lru_by_access(tmp_path):
    from core import display_thumb
    cache = tmp_path / "thumbs"
    cache.mkdir()
    old_viewed = cache / "aaaa.jpg"
    new_unviewed = cache / "bbbb.jpg"
    old_viewed.write_bytes(b"x" * 100)
    new_unviewed.write_bytes(b"x" * 100)
    now = time.time()
    os.utime(old_viewed, (now - 100, now - 10000))   # old, viewed recently
    os.utime(new_unviewed, (now - 5000, now - 5000))  # newer, never viewed
    removed = display_thumb._prune_cache_dir(str(cache), 150)
    assert removed == 1
    assert old_viewed.exists() and not new_unviewed.exists()
    # serving touches
    before = old_viewed.stat().st_mtime
    display_thumb._touch_cache(str(old_viewed))
    assert old_viewed.stat().st_mtime >= before


# --- Codec registry ------------------------------------------------------

def test_codec_registry_decline_semantics():
    from core.optional_engines import CodecDeclined, CodecRegistry
    reg = CodecRegistry()

    def decline(data):
        raise CodecDeclined("not mine")

    def broken(data):
        raise ValueError("corrupt")
    reg.register("first", (".jpg",), decline, priority=10)
    reg.register("second", (".jpg",), lambda d: ("ok", d), priority=5)
    reg.register("tie", (".jpg",), decline, priority=5)
    assert reg.select(".jpg") == ["first", "second", "tie"]
    assert reg.decode(".jpg", b"z") == ("ok", b"z")
    reg.unregister("second")
    with pytest.raises(CodecDeclined):
        reg.decode(".jpg", b"z")
    reg.register("broken", (".exr",), broken, priority=10)
    with pytest.raises(ValueError):  # genuine failure propagates
        reg.decode(".exr", b"z")
    with pytest.raises(CodecDeclined):  # nothing claims it
        reg.decode(".png", b"z")
    assert reg.info()[0]["id"] == "first"


# --- Motion photo --------------------------------------------------------

def _motion_jpeg(tmp_path, xmp_offset=True):
    video = _mp4()
    xmp = (b'<x:xmpmeta><rdf:Description GCamera:MotionPhoto="1" '
           b'GCamera:MotionPhotoVideoOffset="' +
           str(len(video)).encode() + b'"/></x:xmpmeta>')
    still = b"\xff\xd8\xff\xe1" + xmp + b"\xff\xd9" + b"p" * 200
    path = tmp_path / "motion.jpg"
    path.write_bytes(still + video)
    return path, video


def test_motion_photo_xmp_and_extract(tmp_path):
    from core import motion_photo
    path, video = _motion_jpeg(tmp_path)
    found, offset = motion_photo.detect(str(path))
    assert found and offset == len(video)
    assert motion_photo.extract_bytes(str(path), offset) == video
    plain = tmp_path / "plain.jpg"
    plain.write_bytes(b"\xff\xd8" + b"p" * 500 + b"\xff\xd9")
    assert motion_photo.detect(str(plain)) == (False, 0)


def test_motion_photo_samsung_and_bad_offset(tmp_path):
    from core import motion_photo
    video = _mp4()
    path = tmp_path / "samsung.jpg"
    path.write_bytes(b"\xff\xd8" + b"p" * 300 + b"MotionPhoto_Data" + video)
    found, offset = motion_photo.detect(str(path))
    assert found and motion_photo.extract_bytes(str(path), offset) == video
    # XMP offset pointing at non-ftyp falls through, finds nothing
    bad = tmp_path / "bad.jpg"
    bad.write_bytes(b'GCamera:MotionPhoto="1" '
                    b'GCamera:MotionPhotoVideoOffset="10"' + b"p" * 400)
    assert motion_photo.detect(str(bad)) == (False, 0)


# --- Folder watch --------------------------------------------------------

def test_folder_watch_diff_and_rename(tmp_path):
    from core.folder_watch import FolderWatcher, diff, snapshot
    (tmp_path / "a.jpg").write_bytes(b"1234")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.png").write_bytes(b"5678")
    (tmp_path / "note.txt").write_bytes(b"ignored")
    events = []
    watcher = FolderWatcher(
        tmp_path, lambda e, root: events.append(e),
        extensions={".jpg", ".png"})
    assert watcher.poll_once() is None  # baseline fires nothing
    os.rename(tmp_path / "a.jpg", tmp_path / "renamed.jpg")
    (tmp_path / "c.jpg").write_bytes(b"new!")
    (tmp_path / "sub" / "b.png").write_bytes(b"changed-size")
    got = watcher.poll_once()
    assert got["renamed"] == [("a.jpg", "renamed.jpg")]
    assert got["added"] == ["c.jpg"]
    assert got["changed"] == [os.path.join("sub", "b.png")]
    assert got["removed"] == []
    assert events == [got]
    # excluded subtree never reported
    snap = snapshot(tmp_path, {".jpg"},
                    excluded=lambda rel: rel.startswith("sub"))
    assert all(not p.startswith("sub") for p in snap)
    assert diff({}, {}) == {"added": [], "removed": [], "changed": [],
                            "renamed": [], "stats": {}}


def test_folder_watch_diff_ambiguous_inode_no_crash():
    """Cycle 85 (Lord AM/Rem): one removed file + two added hardlinks
    sharing its inode must not pair (ambiguous) nor crash diff()."""
    from core.folder_watch import diff
    old = {"a.jpg": (4, 100, 7)}
    new = {"b.jpg": (4, 100, 7), "c.jpg": (4, 100, 7)}
    got = diff(old, new)
    assert got["renamed"] == []
    assert got["removed"] == ["a.jpg"]
    assert got["added"] == ["b.jpg", "c.jpg"]
    # Mirror image: two removed hardlinks, one added same inode.
    got = diff(new, old)
    assert got["renamed"] == []
    assert got["added"] == ["a.jpg"]
    assert got["removed"] == ["b.jpg", "c.jpg"]


def test_folder_watcher_restart_after_stop(tmp_path):
    """Cycle 85 test pin (Lord AM/Rem): a stopped watcher restarts."""
    from core.folder_watch import FolderWatcher
    watcher = FolderWatcher(tmp_path, lambda e, root: None, interval=0.05)
    watcher.start()
    watcher.stop()
    watcher.start()
    try:
        assert watcher._thread is not None
        assert watcher._thread.is_alive()
    finally:
        watcher.stop()


# --- Print PDF -----------------------------------------------------------

def test_print_layout_and_pdf(tmp_path):
    from core import print_pdf
    doc = print_pdf.paginate(7, {"kind": "grid", "count": 4},
                             first_aspect=1.5)
    assert len(doc["cells_pt"]) == 4 and len(doc["pages"]) == 2
    assert sum(len(p) for p in doc["pages"]) == 7
    contact = print_pdf.paginate(3, {"kind": "contact", "grid": (4, 5)})
    assert all(c["caption_rect"] for p in contact["pages"] for c in p)
    full = print_pdf.paginate(1, {"kind": "full"}, first_aspect=2.0)
    assert full["landscape"] is True  # full page follows the print
    dest, rotate = print_pdf.place_image(
        (0, 0, 100, 200), (400, 200), "fit")
    assert rotate is True  # landscape print in portrait cell turns
    paths = []
    for i in range(3):
        p = tmp_path / f"p{i}.png"
        Image.new("RGB", (120, 80), (i * 60, 100, 150)).save(p)
        paths.append(str(p))
    payload = print_pdf.render_pdf(paths, {"kind": "grid", "count": 2},
                                   captions=True)
    assert payload.startswith(b"%PDF")
    assert print_pdf.render_pdf([]) is None


# --- Lossless ------------------------------------------------------------

def test_lossless_png_and_declines(tmp_path):
    from core import lossless
    path = tmp_path / "big.png"
    # noisy image saved uncompressed: recompression must shrink it
    image = Image.new("RGB", (200, 200))
    image.putdata([((x * 255) // 200, (y * 255) // 200, 128)
                   for y in range(200) for x in range(200)])
    image.save(path, compress_level=0)
    before = path.stat().st_size
    result = lossless.compress(str(path))
    assert result["changed"] and result["after"] < before, result
    with Image.open(path) as check:
        assert check.tobytes() == image.tobytes()  # pixel-identical
    again = lossless.compress(str(path))
    assert not again["changed"]  # already optimal: untouched
    jpg = tmp_path / "x.jpg"
    Image.new("RGB", (10, 10)).save(jpg)
    declined = lossless.compress(str(jpg))
    assert not declined["supported"] and "jpegtran" in declined["reason"]


# --- HDR curves + slideshow (node) ---------------------------------------

def _run_node(tmp_path, code):
    script = tmp_path / "check.js"
    script.write_text(code, encoding="utf-8")
    proc = subprocess.run(["node", str(script)], capture_output=True,
                          text=True, timeout=30)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "passed" in proc.stdout


def test_hdr_tone_curves(tmp_path):
    viewer = (ROOT / "web/js/viewer.js").read_text(encoding="utf-8")
    block = viewer[viewer.index("function hdrToneCurveWhiteLevel"):
                   viewer.index("let _viewerLinearEncodeLut")]
    _run_node(tmp_path, """
function viewerHalfToFloat(bits) { return bits; }
""" + block + """
const assert = require('assert');
// white level: declared peak, fallback, clamp, compression headroom
assert.strictEqual(hdrToneCurveWhiteLevel(1218, 0), 6);
assert.strictEqual(hdrToneCurveWhiteLevel(0, 0), 6);
assert.strictEqual(hdrToneCurveWhiteLevel(100, 0), 1);
assert.strictEqual(hdrToneCurveWhiteLevel(10000, 0), 24);
assert.strictEqual(hdrToneCurveWhiteLevel(1218, 1), 24);
// BT.2408: reference white compresses, white level lands on SDR white,
// monotonic, never clips below the white level
const ref = hdrToneMapValue('bt2408', 1, 6, 0);
assert.ok(ref > 0.5 && ref < 0.52, ref);
assert.strictEqual(hdrToneMapValue('bt2408', 6, 6, 0), 1);
assert.ok(hdrToneMapValue('bt2408', 3, 6, 0) <
          hdrToneMapValue('bt2408', 4, 6, 0));
assert.strictEqual(hdrToneMapValue('bt2408', 0, 6, 0), 0);
assert.strictEqual(hdrToneMapValue('bt2408', -2, 6, 0), 0);
// Reinhard/ACES knees pass through below, roll off above
assert.strictEqual(hdrToneMapValue('reinhard', 0.5, 6, 0), 0.5);
assert.ok(hdrToneMapValue('reinhard', 10, 6, 0) < 1);
assert.strictEqual(hdrToneMapValue('aces', 0.4, 6, 0), 0.4);
assert.ok(hdrToneMapValue('aces', 10, 6, 0) <= 1);
console.log('passed');
""")


def test_slideshow_pause_remaining(tmp_path):
    tools = (ROOT / "web/js/viewer-tools.js").read_text(encoding="utf-8")
    block = tools[tools.index("let _slideshowMs"):
                  tools.index("function toggleViewerFullscreen")]
    _run_node(tmp_path, """
let _slideshowTimer = 0;
let pending = null;
const setTimeout = (fn, ms) => { pending = {fn, ms}; return 1; };
const clearTimeout = () => { pending = null; };
const document = {hidden: false, addEventListener: () => {},
    getElementById: () => ({style: {display: 'flex'}})};
const window = {viewerNext: () => true};
""" + block + """
const assert = require('assert');
toggleSlideshow(4);
assert.strictEqual(pending.ms, 4000);
assert.ok(slideshowCountdownSeconds() > 3.9);
assert.strictEqual(pauseSlideshow(), true);
assert.strictEqual(pending, null);           // timer frozen
assert.ok(slideshowCountdownSeconds() > 3.9); // remaining kept
assert.strictEqual(toggleSlideshow(4), true); // toggle resumes
assert.ok(pending.ms > 3900 && pending.ms <= 4000); // not a full reset
stopSlideshow();
assert.strictEqual(slideshowCountdownSeconds(), 0);
console.log('passed');
""")
