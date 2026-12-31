"""Lane G (Gwenview adoption): dead zoom-persistence + slideshow fixed,
thumbnail size buckets + generation coalescing, neighbor-preload
priority/cancellation, save-all attempt-all policy.

JS behavior is exercised for real under node by extracting the exact
function blocks from the shipped files (no copy that can drift).
"""
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest
from PIL import Image

import Rems_Dl
from core import display_thumb

ROOT = Path(__file__).resolve().parents[1]


def _run_node(tmp_path, code):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    harness = tmp_path / "harness.cjs"
    harness.write_text(code, encoding="utf-8")
    r = subprocess.run([node, str(harness)], capture_output=True,
                       text=True, timeout=60, cwd=str(ROOT))
    assert r.returncode == 0, f"node harness failed:\n{r.stdout}\n{r.stderr}"
    assert "passed" in r.stdout


def test_zoom_persistence_math(tmp_path):
    script = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
    block = script[script.index("let _viewerZoomKey"):
                   script.index("// The pill shows")]
    _run_node(tmp_path, """
let uiConfig = {zoom_persistence: 'keep'};
const _zoomMemory = new Map();
let viewerNaturalWidth = 4000, viewerNaturalHeight = 2000;
let viewerFitScale = 0.25, viewerZoom = 4, viewerPanX = -1000, viewerPanY = 0;
const document = {getElementById: id => id === 'galleryViewerVideo' ? null
    : {clientWidth: 1000, clientHeight: 800}};
const window = {innerWidth: 1000, innerHeight: 800};
function updateViewerZoomPct() {}
""" + block + """
const assert = require('assert');
// KeepSame: capture at abs zoom 1.0, centre fraction x=0.75
_viewerZoomKey = 'a.jpg';
captureViewerZoom();
assert.strictEqual(_zoomKeepState.absZoom, 1);
assert.ok(Math.abs(_zoomKeepState.cx - 0.75) < 1e-9, _zoomKeepState.cx);
// New image 1000x1000, fit 0.8: same magnification, same centre point
viewerNaturalWidth = viewerNaturalHeight = 1000;
viewerFitScale = 0.8; _viewerZoomKey = 'b.jpg';
applyViewerZoomPersistence();
assert.ok(Math.abs(viewerZoom - 1.25) < 1e-9, viewerZoom);
assert.ok(Math.abs(viewerPanX - -250) < 1e-9, viewerPanX);
// Individual: unknown image autofits, known image restores
uiConfig.zoom_persistence = 'per-image';
_viewerZoomKey = 'c.jpg'; applyViewerZoomPersistence();
assert.strictEqual(viewerZoom, 1);
viewerNaturalWidth = 4000; viewerNaturalHeight = 2000; viewerFitScale = 0.25;
_viewerZoomKey = 'a.jpg'; applyViewerZoomPersistence();
assert.ok(Math.abs(viewerZoom - 4) < 1e-9, viewerZoom);
// Autofit always resets
uiConfig.zoom_persistence = 'autofit';
applyViewerZoomPersistence();
assert.strictEqual(viewerZoom, 1);
assert.strictEqual(viewerPanX, 0);
// Video on stage must not clobber the kept state
uiConfig.zoom_persistence = 'keep';
document.getElementById = id => id === 'galleryViewerVideo' ? {} : {clientWidth: 1000, clientHeight: 800};
viewerZoom = 1;
captureViewerZoom();
assert.strictEqual(_zoomKeepState.absZoom, 1);
console.log('passed');
""")


def test_slideshow_policy(tmp_path):
    tools = (ROOT / "web/js/viewer-tools.js").read_text(encoding="utf-8")
    block = tools[tools.index("let _slideshowMs"):
                  tools.index("function toggleViewerFullscreen")]
    _run_node(tmp_path, """
let _slideshowTimer = 0;
let pending = null;
const setTimeout = (fn, ms) => { pending = {fn, ms}; return 1; };
const clearTimeout = () => { pending = null; };
let video = null;
const document = {hidden: false, addEventListener: () => {},
    getElementById: id => id === 'galleryViewerVideo' ? video
        : {style: {display: 'flex'}}};
let moves = [true, false], nextCalls = 0;
const window = {viewerNext: () => { nextCalls++; return moves.shift(); }};
""" + block + """
const assert = require('assert');
assert.strictEqual(toggleSlideshow(4), true);
assert.strictEqual(pending.ms, 4000);
pending.fn();                       // advances, reschedules
assert.strictEqual(nextCalls, 1);
assert.strictEqual(pending.ms, 4000);
pending.fn();                       // end of list: stops, no spin
assert.strictEqual(nextCalls, 2);
assert.strictEqual(_slideshowTimer, 0);
// Video holds the show (WaitForEndOfUrl)
video = {ended: false, paused: false};
toggleSlideshow(2);
pending.fn();
assert.strictEqual(nextCalls, 2);
assert.strictEqual(pending.ms, 500);
// Manual nav restarts a full interval
video = null;
slideshowRestart();
assert.strictEqual(pending.ms, 2000);
stopSlideshow();
assert.strictEqual(_slideshowTimer, 0);
// Interval clamps
toggleSlideshow(99999);
assert.strictEqual(pending.ms, 3600000);
stopSlideshow();
console.log('passed');
""")


def test_dead_features_are_wired():
    script = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
    tools = (ROOT / "web/js/viewer-tools.js").read_text(encoding="utf-8")
    # zoom_persistence consumed + select initialized from config
    assert "applyViewerZoomPersistence()" in script
    assert 'zpSel.value' in script
    # slideshow advance target exists and stops at the end
    assert "window.viewerNext = () => viewerNav(1, { slideshow: true })" in script
    assert "stopSlideshow()" in script  # close stops the timer
    assert "slideshowRestart()" in script  # manual nav restarts interval
    # neighbor preload: direction-first + stale pending cancellation
    assert "_viewerNavDir, -_viewerNavDir" in script
    assert "_neighborPreloadUrls" in script
    # save-all attempts every section and names failures
    assert "failures.push(name" in script
    # exact 1:1 floor for tiny images
    assert "Math.min(0.01, 1 / viewerFitScale)" in script
    assert "_zoomMemory" in tools


def test_thumb_bucket_snapping():
    assert display_thumb._thumb_bucket(None) == 256
    assert display_thumb._thumb_bucket("junk") == 256
    assert display_thumb._thumb_bucket(56) == 128
    assert display_thumb._thumb_bucket(128) == 128
    assert display_thumb._thumb_bucket(129) == 256
    assert display_thumb._thumb_bucket(320) == 512
    assert display_thumb._thumb_bucket(99999) == 512


def test_thumb_bucket_cache_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(Rems_Dl, "THUMB_CACHE", str(tmp_path))
    full = "/x/photo.jpg"
    assert display_thumb._thumb_cache_path(full, ".jpg").endswith("t256.jpg")
    assert display_thumb._thumb_cache_path(full, ".jpg", 128).endswith("t128.jpg")
    # kind hint is shared across buckets, historical name kept
    assert display_thumb._thumb_cache_path(full, ".json", 128).endswith("t256.json")


def test_thumb_generation_coalesces_and_buckets(tmp_path, monkeypatch):
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(tmp_path))
    cache = tmp_path / "thumbs"
    cache.mkdir()
    monkeypatch.setattr(Rems_Dl, "THUMB_CACHE", str(cache))
    src = tmp_path / "photo.png"
    Image.effect_noise((800, 600), 60).convert("RGB").save(src)

    real_generate = display_thumb._generate_thumb_bytes
    calls = []
    lock = threading.Lock()

    def counting(full, px=display_thumb.THUMB_PX):
        with lock:
            calls.append(px)
        time.sleep(0.05)  # widen the race window
        return real_generate(full, px)

    monkeypatch.setattr(display_thumb, "_generate_thumb_bytes", counting)
    results = []
    threads = [threading.Thread(
        target=lambda: results.append(display_thumb._cached_thumb(str(src), 128)))
        for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert len(results) == 8
    assert calls == [128], f"duplicate generation not coalesced: {calls}"
    path, _mime = results[0]
    assert "t128" in os.path.basename(path)
    with Image.open(path) as im:
        assert max(im.size) <= 128
    # default bucket is a separate cache entry, generated once more
    path256, _ = display_thumb._cached_thumb(str(src))
    assert "t256" in os.path.basename(path256)
    assert calls == [128, 256]


def test_contained_path_native_separators(tmp_path, monkeypatch):
    """safe_join joins with "/" even on Windows; the contained path
    must come back with native separators or the
    startswith(root + os.sep) barrier rejects every thumbnail
    (the Windows CI failure this regresses)."""
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(tmp_path))
    src = tmp_path / "photo.png"
    src.write_bytes(b"x")
    contained = display_thumb._contained_path(str(src))
    assert contained is not None
    assert contained.startswith(str(tmp_path) + os.sep)
    assert display_thumb._allowed_base(contained) is not None
    # Simulate werkzeug's mixed-separator join directly.
    monkeypatch.setattr(
        display_thumb, "safe_join",
        lambda base, *parts: base + "/" + "/".join(parts))
    contained = display_thumb._contained_path(str(src))
    assert contained == os.path.normpath(str(src))
    assert display_thumb._allowed_base(
        str(tmp_path) + "/photo.png") is not None
