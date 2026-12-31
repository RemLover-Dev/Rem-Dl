"""Cycle 40: frost shadow-deletion + light frost, animated sniff,
viewer preload eviction, queue clamp/drop. Node executes the pure
helpers where feasible; the rest is source pinning."""
import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
VIEWER = (ROOT / "web/js/viewer.js").read_text(encoding="utf-8")


def _fn(src, name):
    start = src.index(f"function {name}(")
    depth = 0
    for i in range(src.index("{", start), len(src)):
        depth += (src[i] == "{") - (src[i] == "}")
        if depth == 0:
            return src[start:i + 1]
    raise AssertionError(name)


def _node(js):
    node = shutil.which("node")
    if not node:
        pytest.skip("node unavailable")
    r = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr + r.stdout


# ---------- CSS: shadowed blocks gone, gallery/meta/glow preserved ----------

def test_shadowed_frost_blocks_deleted():
    for dead in (
        "frost: soft, milky, strongly blurred",
        "frost tuned to reference",
        "blur(18px) saturate(145%)",
        "blur(14px) saturate(140%)",
        "scale(1.06)",
        "scale(1.03)",
        ".dd-item:hover { background: color-mix(in srgb, #ffffff 12%",
        'input[type="text"],\n:root[data-surface="frost"] input[type="email"]',
    ):
        assert dead not in SHELL, dead
    # preserved: black gallery, frost material, pink stop glow
    assert ".gallery-tab{background:#000}" in SHELL
    assert "background:var(--frost)!important" in SHELL
    assert "0 0 18px -4px color-mix(in srgb,var(--btn-stop-bg) 60%,transparent)" in SHELL  # hover-only symmetric pink glow, negative spread (no square corner arc)
    assert "#e05252" not in SHELL and "#c0392b" not in SHELL


def test_light_frost_tokens_and_wallpaper():
    assert "--frost-shadow:0 12px 36px rgba(15,23,42,.16)" in SHELL
    assert "--frost-line:rgba(15,23,42,.16)" in SHELL
    assert "box-shadow:var(--frost-hi),var(--frost-shadow)!important" in SHELL
    # light wallpaper brightness/opacity: upstream deband rule already
    # forces full brightness/opacity for frost in both themes
    assert ':root[data-surface="frost"] .wp-bg{inset:0!important;transform:translateZ(0)!important;opacity:1!important;filter:blur(18px) brightness(1) saturate(1)!important;backface-visibility:hidden}' in SHELL
    assert '[data-theme="light"]:root[data-surface="frost"] .glass-panel-content{background:color-mix(in srgb,var(--bg) 22%,transparent)}' in SHELL
    assert '[data-theme="light"]:root[data-surface="frost"] .gallery-tab{background:var(--bg)}' in SHELL
    # white-on-white details use text-color mixes (same in dark)
    assert "color-mix(in srgb, var(--text-color) 14%, transparent)" in SHELL
    assert "color-mix(in srgb,var(--text-color) 9%,transparent)" in SHELL


def test_frost_joiners_and_blur_scoping():
    for sel in (".ctx-menu", ".gallery-select-bar", ".date-wrap", ".custom-confirm-box"):
        assert f':root[data-surface="frost"] {sel}' in SHELL, sel
    confirm = SHELL.split(":root[data-surface=\"frost\"] .custom-confirm-box", 1)[1].split("}", 1)[0]
    assert "backdrop-filter:none" in confirm  # overlay already blurs
    assert '[data-surface="frost"] .custom-confirm-box{\n background:color-mix(in srgb,var(--surface) 92%' in SHELL
    # glass blur is full-effects only; invisible dropdown/clear blur gone
    assert ':root[data-surface="glass"][data-effects="full"] .tab-buttons' in SHELL
    assert "blur(24px) saturate(170%)" not in SHELL
    assert "backdrop-filter: blur(10px)" not in SHELL
    # Customize frost card scoped; console base carries no !important leak
    assert ':root[data-surface="frost"] #Customize .settings-card{' in SHELL
    assert "\n#Customize .settings-card{background:var(--frost)" not in SHELL
    console = SHELL.split(".console-wrapper {", 1)[1].split("}", 1)[0]
    assert "!important" not in console
    # frost select chevron re-declared (shorthand no longer kills it)
    assert ':root[data-surface="frost"] select{\n background-image:linear-gradient(45deg' in SHELL


def test_queue_chip_list_narrow_css():
    assert ".queue-chip{max-width:min(100%,420px)}" in SHELL
    assert ".queue-chip>span{min-width:0;overflow:hidden;text-overflow:ellipsis}" in SHELL
    assert ".queue-list{max-height:min(260px,60dvh)}" in SHELL
    assert ".queue-item{flex-wrap:wrap}" in SHELL


# ---------- JS: animated sniff ----------

def test_animated_bytes_sniff_node():
    js = _fn(VIEWER, "viewerBytesAnimated") + """
const assert = require('assert');
const png = (chunks) => { const out=[0x89,0x50,0x4e,0x47,0x0d,0x0a,0x1a,0x0a];
  for (const [type,len] of chunks) { out.push(0,0,0,len,...[...type].map(c=>c.charCodeAt(0)),...Array(len+4).fill(0)); }
  return new Uint8Array(out); };
assert.strictEqual(viewerBytesAnimated(png([['IHDR',13],['acTL',8],['IDAT',4]])), true);
assert.strictEqual(viewerBytesAnimated(png([['IHDR',13],['IDAT',4],['acTL',8]])), false);
assert.strictEqual(viewerBytesAnimated(png([['IHDR',13],['tEXt',3],['IDAT',4]])), false);
const webp = (chunks) => { const out=[...'RIFF'].map(c=>c.charCodeAt(0)); out.push(0,0,0,0,...[...'WEBP'].map(c=>c.charCodeAt(0)));
  for (const [type,data] of chunks) { out.push(...[...type].map(c=>c.charCodeAt(0)),data.length,0,0,0,...data); if (data.length%2) out.push(0); }
  return new Uint8Array(out); };
assert.strictEqual(viewerBytesAnimated(webp([['VP8X',[0x02,0,0,0,0,0,0,0,0,0]]])), true);
assert.strictEqual(viewerBytesAnimated(webp([['VP8X',[0x10,0,0,0,0,0,0,0,0,0]],['VP8 ',[1,2,3,4]]])), false);
assert.strictEqual(viewerBytesAnimated(webp([['ANIM',[0,0,0,0,0,0]]])), true);
assert.strictEqual(viewerBytesAnimated(new Uint8Array([1,2,3])), false);
assert.strictEqual(viewerBytesAnimated(null), false);
"""
    _node(js)


def test_animated_sniff_wiring():
    assert "Range: 'bytes=0-' + (VIEWER_ANIM_SNIFF_CAP - 1)" in VIEWER
    assert "resp.body.getReader" in VIEWER and "reader.cancel()" in VIEWER
    assert "_viewerAnimatedCache" in VIEWER
    assert r"!/\.(png|webp|avif|jxl)$/.test(urlPath)" in VIEWER  # png/webp/avif/jxl, filename+URL
    # before reveal, generation-guarded, stage 2 skipped, ext fallback
    load = SCRIPT.split("function loadViewerRaster(url, filename, width, height)")[1].split("\nfunction openViewerSingle")[0]
    assert load.index("sniffViewerAnimated") < load.index("stage 1: direct original")
    assert "if (animated) {" in load and "viewerDisplayPinned = false" in load
    assert "viewerAnimatedByExt(url, filename)" in load


# ---------- JS: preload eviction ----------

def test_preload_eviction_node():
    harness = """
let viewerStageImage = null, viewerDisplayPinned = true;
let viewerResource = { url: '/api/gallery/file/cur.png' };
const displayImageUrl = u => u && u.includes('/file/') ? u.replace('/file/','/display/') : '';
const lightweightUI = () => true;
const viewerDetailCache = new Map();
const _viewerPreloadCache = new Map(), _viewerPreloadRecords = new Map();
const img = (w,h) => ({ naturalWidth:w, naturalHeight:h, src:'x', onload:null, onerror:null });
const add = (url, image, pending=false) => {
  const rec = { image, pending, cancelled:false,
    cancel(){ this.cancelled = true; } };
  _viewerPreloadRecords.set(url, rec); _viewerPreloadCache.set(url, Promise.resolve(image)); return rec; };
"""
    js = harness + _fn(VIEWER, "viewerRasterBytes") + _fn(VIEWER, "viewerReusableBytes") \
        + _fn(VIEWER, "trimViewerCaches") + """
const assert = require('assert');
// lite keeps 4: display + original + both neighbors; 5th evicts oldest neighbor
add('/api/gallery/display/cur.png', img(10,10));
add('/api/gallery/file/cur.png', img(10,10));
add('/api/gallery/display/n1.png', img(10,10));
add('/api/gallery/display/n2.png', img(10,10));
trimViewerCaches();
assert.strictEqual(_viewerPreloadCache.size, 4);
add('/api/gallery/display/n3.png', img(10,10));
trimViewerCaches('/api/gallery/display/n3.png');  // just-inserted protected
assert.ok(_viewerPreloadCache.has('/api/gallery/display/n3.png'));
assert.ok(!_viewerPreloadCache.has('/api/gallery/display/n1.png'));
// unified drop: detail + preload + display copy go together
const big = img(4000,4000);
viewerDetailCache.set('/api/gallery/file/old.png', { img: big, third:null, sixth:null });
add('/api/gallery/file/old.png', big);
add('/api/gallery/display/old.png', img(2000,2000));
trimViewerCaches();
assert.ok(!viewerDetailCache.has('/api/gallery/file/old.png'));
assert.ok(!_viewerPreloadCache.has('/api/gallery/file/old.png'));
assert.ok(!_viewerPreloadCache.has('/api/gallery/display/old.png'));
// pinned current over budget must not evict neighbors (reusable-only budget)
_viewerPreloadCache.clear(); _viewerPreloadRecords.clear(); viewerDetailCache.clear();
viewerStageImage = img(8000,8000);
add('/api/gallery/file/cur.png', viewerStageImage);
add('/api/gallery/display/n1.png', img(100,100));
trimViewerCaches();
assert.ok(_viewerPreloadCache.has('/api/gallery/display/n1.png'));
// after stage 2 the display copy unpins and becomes evictable
viewerDisplayPinned = false; viewerStageImage = img(10,10);
add('/api/gallery/display/cur.png', img(4000,4000));
trimViewerCaches();
assert.ok(!_viewerPreloadCache.has('/api/gallery/display/cur.png'));
"""
    _node(js)


def test_preload_cancelled_flag_and_unpin_wiring():
    assert "cancelled: false" in SCRIPT
    assert "record.cancelled = true; resolve(null)" in SCRIPT
    assert "if (record.cancelled) return null;" in SCRIPT
    assert "trimViewerCaches(url); // never evict the just-inserted pending entry" in SCRIPT
    assert SCRIPT.count("viewerDisplayPinned = false") >= 3
    assert "maxPreloads = lite ? 4 : 5" in VIEWER
    assert "viewerReusableBytes(pinned) > budget" in VIEWER


# ---------- JS: queue clamp / drop ----------

def test_queue_helpers_node():
    js = _fn(SCRIPT, "queueClampTarget") + _fn(SCRIPT, "queueDropTarget") + """
const assert = require('assert');
assert.strictEqual(queueClampTarget('3', 5), 2);
assert.strictEqual(queueClampTarget('2.9', 5), 2);   // round, not parseInt-truncate
assert.strictEqual(queueClampTarget('1e2', 5), 4);   // Number, clamped
assert.strictEqual(queueClampTarget('0', 5), 0);
assert.strictEqual(queueClampTarget('-4', 5), 0);
assert.strictEqual(queueClampTarget('999', 5), 4);
assert.strictEqual(queueClampTarget('', 5), null);   // cleared field: no move
assert.strictEqual(queueClampTarget('abc', 5), null);
assert.strictEqual(queueClampTarget('3', 0), null);
assert.strictEqual(queueDropTarget(0, 2, true, 5), 2);
assert.strictEqual(queueDropTarget(0, 2, false, 5), 1);
assert.strictEqual(queueDropTarget(3, 1, true, 5), 2);
assert.strictEqual(queueDropTarget(3, 1, false, 5), 1);
assert.strictEqual(queueDropTarget(1, 0, true, 5), null);  // no-op
assert.strictEqual(queueDropTarget(0, 1, false, 5), null); // no-op
assert.strictEqual(queueDropTarget(9, 1, true, 5), null);  // stale drag
assert.strictEqual(queueDropTarget(0, 9, true, 5), null);
"""
    _node(js)


def test_queue_commit_focus_wiring():
    assert "const to = queueClampTarget(pos.value, items.length);" in SCRIPT
    assert "if (to === null || to === n)" in SCRIPT  # clamped no-op emits nothing
    assert "pos.value = String(to + 1); // display the clamped target" in SCRIPT
    assert 'pos.dataset.committed = "1"' in SCRIPT
    assert "ae.dataset.committed ? \"chip\"" in SCRIPT
    assert "queueDropTarget(d.from, n, below, items.length)" in SCRIPT
