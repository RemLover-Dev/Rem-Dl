"""Run the Node escape-helper harness against web/script.js.

The helpers (escapeHtml/cleanTagDisplay) are the XSS barrier for
remote-site tag text rendered into markup; pin them in CI by
running the .cjs harness whenever node is available (GH runners have it).
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_js_escape_helpers():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    r = subprocess.run(
        [node, str(ROOT / "test" / "frontend" / "js_escape_helpers.cjs")],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    assert r.returncode == 0, f"node harness failed:\n{r.stdout}\n{r.stderr}"
    assert "passed" in r.stdout


def test_web_js_syntax():
    # Glob, not a hand-kept list: appearance/viewer/gpu-lanczos were loaded
    # by index.html but missing from the old list, so a syntax error in them
    # shipped silently. New web/js files are now covered automatically.
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    js_files = sorted((ROOT / "web" / "js").glob("*.js"))
    assert js_files, "no web/js files found"
    for path in js_files:
        r = subprocess.run(
            [node, "--check", str(path)],
            capture_output=True, text=True, timeout=60, cwd=str(ROOT))
        assert r.returncode == 0, f"JS syntax check failed for {path.name}:\n{r.stderr}"


def test_index_html_local_assets_exist():
    # A renamed/moved asset breaks the UI at runtime only; fail in CI instead.
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    refs = re.findall(r'(?:src|href)="([^"#]+)"', html)
    missing = [
        ref for ref in refs
        if not ref.startswith(("http://", "https://", "//", "data:"))
        and not (ROOT / "web" / ref.split("?")[0]).exists()
    ]
    assert not missing, f"index.html references missing assets: {missing}"


def test_index_html_no_duplicate_ids_and_balanced_tags():
    # Cycle-3 audit: the X tab reused id="dlText_sankaku" (its progress
    # text never updated; Sankaku's got both) and a stray </div> after the
    # Sankaku tab pushed every later tab outside the layout container.
    from collections import Counter
    from html.parser import HTMLParser

    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    dupes = [i for i, n in Counter(re.findall(r'\bid="([^"]+)"', html)).items() if n > 1]
    assert not dupes, f"duplicate id attributes: {dupes}"
    assert 'id="dlText_x"' in html

    void = {"meta", "link", "img", "br", "hr", "input", "source", "col",
            "area", "base", "wbr", "track", "embed"}

    class Checker(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack, self.errors = [], []

        def handle_starttag(self, tag, attrs):
            if tag not in void:
                self.stack.append((tag, self.getpos()))

        def handle_endtag(self, tag):
            if tag in void:
                return
            if self.stack and self.stack[-1][0] == tag:
                self.stack.pop()
            elif any(t == tag for t, _ in self.stack):
                while self.stack[-1][0] != tag:
                    self.errors.append(f"unclosed {self.stack.pop()}")
                self.stack.pop()
            else:
                self.errors.append(f"extra </{tag}> at {self.getpos()}")

    checker = Checker()
    checker.feed(html)
    assert not checker.errors, checker.errors
    assert not checker.stack, f"unclosed at EOF: {checker.stack}"


def test_plan_confirm_settles_on_cancel():
    # planConfirm's promise only resolved on OK/Escape; Cancel and
    # overlay clicks closed the modal but left awaited callers hanging.
    src = (ROOT / "web" / "js" / "planning.js").read_text(encoding="utf-8")
    body = src.split("function planConfirm", 1)[1].split("\nfunction ", 1)[0]
    assert body.count("resolve(false)") >= 3  # Escape, Cancel, overlay
    assert "resolve(true)" in body


def test_appearance_and_ux_hardening():
    # Cycle 4: theme/surface saves failed silently (unhandled fetch
    # rejection), an unknown theme mode was persisted verbatim, the nav
    # filter destroyed the user's collapsed groups on clear, and ux.js
    # crashed if optional elements were absent.
    app = (ROOT / "web" / "js" / "appearance.js").read_text(encoding="utf-8")
    assert '["dark", "light", "system"].includes(mode)' in app
    assert "_saveAppearance" in app and app.count(".catch(") >= 1
    ux = (ROOT / "web" / "js" / "ux.js").read_text(encoding="utf-8")
    assert "preFilterCollapsed" in ux
    assert "const optionsEl" in ux
    assert "if (!banner) return;" in ux


def test_ci_matrix_covers_supported_pythons():
    yml = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert "matrix:" in yml and "'3.10'" in yml and "'3.12'" in yml
    assert "fail-fast: false" in yml
    # Rem's patch: Windows is a primary target, CI must run there too
    assert "windows-latest" in yml and "matrix.os" in yml


def test_cycle5_contextmenu_selection_viewer_entry():
    ctx = (ROOT / "web" / "js" / "contextmenu.js").read_text(encoding="utf-8")
    # favourite must use the server value, never flip locally on failure
    assert "img.favourite = !img.favourite" not in ctx
    assert ctx.count("img.favourite = d.favourite") >= 3
    assert "Favourited ${done}" in ctx
    sel = (ROOT / "web" / "js" / "selection.js").read_text(encoding="utf-8")
    assert "new Map(galleryState.images.map" in sel  # no O(cards x library) find
    viewer = (ROOT / "web" / "js" / "viewer.js").read_text(encoding="utf-8")
    assert "clearViewerFitRaster();" in viewer.split("function releaseViewerCaches")[1][:400]
    entry = (ROOT / "Rems_Dl.py").read_text(encoding="utf-8")
    assert "0 <= port <= 65535" in entry
    # bind-hold: socket bound before the token launch URL exists
    assert entry.index("_bind_listen_socket(bind_host, port)") \
        < entry.index("launch_url = access_guard.launch_url(url)")


def test_cycle6_jxl_and_gpu_lanczos():
    jxl = (ROOT / "web" / "js" / "jxl.js").read_text(encoding="utf-8")
    # results list claimed "last 100" but rendered every row
    assert ".slice(-100).reverse()" in jxl
    # compare token must not break the URL path
    assert jxl.count("encodeURIComponent(token)") == 3
    # failed polls back off instead of hammering every second forever
    assert "pollFailures" in jxl and "2 ** pollFailures" in jxl
    # non-JSON error bodies must not mask the HTTP failure
    assert "response.json().catch" in jxl
    gpu = (ROOT / "web" / "js" / "gpu-lanczos.js").read_text(encoding="utf-8")
    body = gpu.split("function ensureMid", 1)[1].split("\n    }", 1)[0]
    # size cached only after FBO completeness is proven
    assert body.index("FRAMEBUFFER_COMPLETE") < body.index("fboW = newW")


def test_cycle8_shipped_assets_match_references():
    # Cycle 8 (icons/vendor/wallpaper): defaults are referenced by name in
    # script.js, not index.html, so a renamed wallpaper/font/icon broke at
    # runtime only. Pin every shipped reference in CI.
    script = (ROOT / "web" / "js" / "script.js").read_text(encoding="utf-8")
    defaults = set(re.findall(r'"(Rem_[^"]+\.(?:jpg|png))"', script))
    assert defaults, "no wallpaper defaults found in script.js"
    missing = [n for n in sorted(defaults)
               if not (ROOT / "web" / "wallpaper" / n).exists()]
    assert not missing, f"wallpaper defaults missing on disk: {missing}"
    fonts_css = (ROOT / "web" / "vendor" / "fonts.css").read_text(encoding="utf-8")
    for ref in re.findall(r"url\('([^']+)'\)", fonts_css):
        assert (ROOT / "web" / "vendor" / ref).exists(), f"font missing: {ref}"
    for svg in (ROOT / "web" / "icons").glob("*.svg"):
        text = svg.read_text(encoding="utf-8", errors="strict")
        assert "<svg" in text and "<script" not in text.lower(), svg.name


def test_cycle9_readme_screenshots_and_icons():
    # Cycle 9 (UI_CONVENTIONS/screenshots/icon/frontend tests):
    # history.png shipped but was referenced by neither README (orphan
    # 600K asset); every screenshot must be referenced and exist, and
    # the app icons must be real PNG/ICO, not renamed/corrupt files.
    shots = {p.name for p in (ROOT / "docs" / "screenshots").glob("*.png")}
    assert shots
    for readme in ("README.md", "README_fa.md"):
        text = (ROOT / readme).read_text(encoding="utf-8")
        refs = set(re.findall(r"docs/screenshots/([\w.-]+\.png)", text))
        assert refs == shots, f"{readme}: unreferenced {shots-refs}, missing {refs-shots}"
    png = (ROOT / "icon" / "icon.png").read_bytes()
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    ico = (ROOT / "icon" / "icon.ico").read_bytes()
    assert ico[:4] == b"\x00\x00\x01\x00" and int.from_bytes(ico[4:6], "little") >= 1


def test_cycle12_deep_audit_invariants():
    # Cycle 12 deep line-by-line re-audit of script.js + CSS. Pin the
    # regressions that a skim missed so they cannot silently return.
    script = (ROOT / "web" / "js" / "script.js").read_text(encoding="utf-8")
    # wallpaper file input inside clickable box must not re-trigger pickWpBox
    assert script.count('data-stop="1" data-action="upload-wp"') == 2  # cycle 23 delegation
    # withBase idempotent (no /base/base), stripBase boundary-safe
    assert 'p.startsWith(BASE + "/")' in script
    # thumbnail retry counter is never reset by its own timer (bounded)
    # only the viewer-close revive may reset it, never the retry timer itself
    assert script.count("card.dataset.thumbRetry = 0") == 1
    # hidden dropdown items are unchecked, not just hidden
    assert script.count("if (!show) cb.checked = false;") == 2
    # rule34 tags cleared after submit like every other chip worker
    assert "workerName === 'rule34') { currentRule34Tags = []" in script
    # gallery paging ignores modified keys (Ctrl+A must not page back)
    assert "if (e.ctrlKey || e.metaKey || e.altKey) return;" in script
    css = "".join((ROOT / "web" / "css" / n).read_text(encoding="utf-8")
                  for n in ("style.css", "shell.css", "jxl.css"))
    for undefined in ("var(--secondary-text)", "var(--card-bg)", "var(--bg-color"):
        assert undefined not in css, undefined
    assert "object-fit: fill" not in css
    # stale-push protocol documented in-repo for both marathon sides
    proto = (ROOT / "docs" / "MARATHON_PROTOCOL.md").read_text(encoding="utf-8")
    for phrase in ("git fetch origin tests", "never force-push",
                   "union-merge", "rerun the full test suite"):
        assert phrase in proto, phrase


def test_cycle13_race_and_focus_invariants():
    script = (ROOT / "web" / "js" / "script.js").read_text(encoding="utf-8")
    # tag-excludes: stale load/save must not overwrite another site's chips
    assert "_tagExcludeSeq" in script and "tagExcludeSiteId() !== site" in script
    # autosuggest: seq bumped on input and close, stale catch cannot close newer
    assert script.count("input.dataset.suggestSeq = String") >= 3
    assert "if (input.dataset.suggestSeq === mySeq) close();" in script
    # viewer lease generation: reopened viewer never adopts an orphan lease
    assert "_viewerLeaseGen" in script and "gen !== _viewerLeaseGen" in script
    # hover blob revoked before grid markup is replaced; catch guard
    assert "querySelectorAll('[data-hover-src]').forEach(card => galleryHoverPreview(card, false))" in script
    assert "if (card._hoverCtl === ctl) card._hoverCtl = null;" in script
    # selectDelete: re-entry guard + bounded parallelism, not serial
    assert "_selectDeleting" in script and "Math.min(6, entries.length)" in script
    css = "".join((ROOT / "web" / "css" / n).read_text(encoding="utf-8")
                  for n in ("style.css", "shell.css", "jxl.css"))
    for sel in (".plan-item:focus-within", ".hist-item:focus-within",
                ".gallery-card:focus-within", ".gallery-viewer-meta:focus-within",
                "@media (hover:none)", "content:attr(data-short)"):
        assert sel in css, sel
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    btns = re.findall(r'<button class="tab-btn[^>]*>', html)
    assert btns and all('data-short="' in b and 'aria-label="' in b for b in btns)
    shorts = re.findall(r'data-short="([^"]+)"', html)
    assert len(shorts) == len(set(shorts)), "mobile rail abbreviations must be unique"


def test_cycle14_serialization_and_retry_invariants():
    script = (ROOT / "web" / "js" / "script.js").read_text(encoding="utf-8")
    # tag-excludes: one chain for load/save, mutators compose on latest list,
    # boot snapshot cannot clobber a save that landed first, load failure
    # keeps the known list instead of rendering empty
    assert "_queueTagExclude = _promiseChain()" in script
    assert "typeof next === \"function\" ? next(current.slice())" in script
    assert "_tagExcludeDirty" in script
    assert "transient failure keeps the known list" in script
    # autosuggest: recheck seq/value/dynamic site after the ready await in
    # both engines; subtag renders carry a token and a stale base check
    assert "excludeSiteAtFetch" in script and "siteAtFetch" in script
    assert script.count("if (stale()) return;") == 6
    assert "_nextSuggestSeq(input)" in script
    assert "do not cache a failure" in script
    # viewer lease: open/close serialized on one chain, 410 stops heartbeat
    assert "_queueViewerLease" in script and "_viewerLeaseServer" in script
    assert "r.status === 410" in script
    # selectDelete: snapshot entries, one retry pass, failures stay selected
    assert "const snapshot = [...gallerySelected.entries()]" in script
    assert "markDeleted(path)" in script and "gallerySelected.get(id)" not in script
    assert "retryQueue" in script and "stayed selected" in script


def test_cycle15_deep_web_js_invariants():
    js = {n: (ROOT / "web" / "js" / n).read_text(encoding="utf-8")
          for n in ("planning.js", "contextmenu.js", "selection.js",
                    "appearance.js", "ux.js", "gpu-lanczos.js", "jxl.js",
                    "script.js")}
    # planning queue uses the history path (per-site splitting), no fused chip
    assert "queueHistoryEntry(entry.site" in js["planning.js"]
    assert "PLAN_QUEUE_ADD" not in js["planning.js"]
    assert "filter(r => !r.deleted && planFillable(r))" in js["planning.js"]
    # context menu: scrollable, history paths decoded, scoped hijack, prune
    assert "closest('.ctx-menu'))) closeContextMenu" in js["contextmenu.js"]
    assert "decodeURIComponent" in js["contextmenu.js"]
    assert "closest('#Gallery, #History" in js["contextmenu.js"]
    assert "gallerySelected.delete(String(img.id))" in js["contextmenu.js"]
    # selection: release-outside-window guard, log text selectable, id type
    assert "!(e.buttons & 1)" in js["selection.js"]
    assert ".console-log" not in js["selection.js"].split("TAG_BOX_SEL")[1].split(";")[0]
    assert "id = String(id); // dataset ids" in js["script.js"]
    assert "gallerySelected.has(String(img.id))" in js["script.js"]
    # appearance/ux: partial POST + ok check, theme validation, dirty fields
    # cycle 22: partial POST via the shared sequenced helper
    assert "{[key]: value}" in js["appearance.js"]
    assert js["appearance.js"].count("if (!r.ok) throw") == 1
    assert "themeStr === 'light' ? 'light' : 'dark'" in js["appearance.js"]
    assert "'autoJxlEnabled','autoJxlEffort'" in js["ux.js"]
    assert "addEventListener('change', edited)" not in js["ux.js"]
    assert "io server disconnect" in js["ux.js"]
    # gpu: int-overflow cap, pixel budget, GL error never cached as success
    assert "32767" in js["gpu-lanczos.js"] and "64 * 1024 * 1024" in js["gpu-lanczos.js"]
    assert js["gpu-lanczos.js"].count("gl.isContextLost()") >= 2
    # jxl: start/cancel errors resync instead of leaving stale idle UI
    assert js["jxl.js"].count("refresh();") >= 3


def test_cycle16_queue_invariants():
    js = {n: (ROOT / "web" / "js" / n).read_text(encoding="utf-8")
          for n in ("planning.js", "script.js", "viewer.js", "selection.js",
                    "gpu-lanczos.js", "jxl.js")}
    # planning: stacked modals — only top answers Escape, no duplicate ids
    # from modal templates, bulk lookups scoped to the live modal panel
    assert "planModalStack[planModalStack.length - 1] === entry" in js["planning.js"]
    assert 'id="plan' not in js["planning.js"]
    assert "data-plan-confirm-ok" in js["planning.js"]
    assert 'getElementById("planBulk' not in js["planning.js"]
    assert "planBulkModal.panel.isConnected" in js["planning.js"]
    # enhanceAllSelects: shared close listeners + observer pruning, no
    # per-select document listeners retaining detached modal wraps
    assert "_pruneEnhancedSelects" in js["script.js"]
    assert "_selectCloseListeners" in js["script.js"]
    enhance = js["script.js"].split("function enhanceSelect", 1)[1].split(
        "\nfunction setSelectValue", 1)[0]
    assert "document.addEventListener" not in enhance
    # viewer: native extraction capped at the GPU pixel budget
    assert "sw * sh > 64 * 1024 * 1024" in js["viewer.js"]
    assert "native image too large" in js["viewer.js"]
    # marquee edge scroll: viewport-clamped edge zone, no re-apply at limit
    assert "Math.min(window.innerHeight, raw.bottom)" in js["selection.js"]
    assert "if (dy && _edgeScrollBy(dy))" in js["selection.js"]
    # gpu probe: alpha + extreme-ratio cases, tile floor keeps centerRel small
    assert "probeCase(256, 192, 192, 144, true)" in js["gpu-lanczos.js"]
    assert "probeCase(512, 64, 32, 4)" in js["gpu-lanczos.js"]
    assert "probeCase(64, 512, 4, 32)" in js["gpu-lanczos.js"]
    assert js["gpu-lanczos.js"].count("Math.max(4, Math.floor(64") == 2
    # jxl: refresh requested mid-fetch is queued, not dropped stale
    assert "refreshQueued = true" in js["jxl.js"]
    assert "if (refreshQueued) { refreshQueued = false; refresh(); }" in js["jxl.js"]


def test_blur_ratings_config_invariants():
    # User bug: blur dead on thumbnails and viewer. getBlurRatings only
    # understood a space-joined string, so an array/comma/empty saved value
    # matched no rating and blur silently did nothing while toggled on.
    js = (ROOT / "web" / "js" / "script.js").read_text(encoding="utf-8")
    css = (ROOT / "web" / "css" / "style.css").read_text(encoding="utf-8")
    assert "Array.isArray(v)" in js
    assert "split(/[\\s,]+/)" in js
    assert "if (!known.length) return ['questionable', 'explicit']" in js
    # legacy single-letter codes the server validator accepts must map
    # in JS too, not fall back to the default pair; unknown tokens add
    # the default pair back (fail closed)
    assert "g: 'safe', s: 'sensitive', q: 'questionable', e: 'explicit'" in js
    assert "hasUnknown" in js
    assert "gv !== 'false' && gv !== false" in js
    # loaded config re-applies to already-rendered gallery cards + viewer,
    # not only log cards
    sync = js.split("async function syncBlurSettings", 1)[1].split("\n}", 1)[0]
    assert "renderGallery()" in sync and "refreshViewerBlur()" in sync
    # viewer video blurs like canvas/img
    assert ".gallery-video-wrap video" in css
    # hold-frame paint path commits pending blur instead of leaking it
    assert "{ commitViewerBlur(); return; }" in js


def test_viewer_meta_panel_is_content_sized():
    # User bug: 3058x2449 in a 1920x1080 viewer looked small because the
    # expanded meta panel was a fixed 380px slab (300-520px by monitor)
    # covering the image's bottom third with empty space, and the collapsed
    # capsule inherited the expanded width. Panel must size to its tags.
    css = "".join((ROOT / "web" / "css" / n).read_text(encoding="utf-8")
                  for n in ("style.css", "shell.css"))
    for fixed in ("height: 300px", "height: 380px", "height: 450px",
                  "height: 520px", "height:300px"):
        assert fixed not in css, fixed
    assert "max-height: min(46vh, 520px)" in css
    assert "max-width: min(560px, 92vw)" in css  # collapsed capsule cap
    js = (ROOT / "web" / "js" / "script.js").read_text(encoding="utf-8")
    # width ratchet must not pin the collapsed capsule at expanded width
    assert "Math.min(prevW, 560," in js
    # fit stays uniform-scale to the full viewport (ratio letterboxes sides)
    assert "availableWidth / viewerNaturalWidth" in js
    assert "availableHeight / viewerNaturalHeight" in js
    # no 1x upscale cap: smaller images fill the viewport, not native size
    assert "Math.min(1, availableWidth" not in js
    assert "viewerFitScale = Math.min(1," not in js
    # video/animated/fallback path fills the viewport like the canvas path
    assert "max-width: 95vw" not in css and "max-height: 90vh" not in css


def test_lanczos_viewer_parity_invariants():
    gpu = (ROOT / "web" / "js" / "gpu-lanczos.js").read_text(encoding="utf-8")
    viewer = (ROOT / "web" / "js" / "viewer.js").read_text(encoding="utf-8")
    script = (ROOT / "web" / "js" / "script.js").read_text(encoding="utf-8")
    # viewport spans the frame; per-tile viewport double-transformed the
    # frame-relative quad and the probe rejected GPU at multi-tile sizes
    assert "gl.viewport(0, 0, dw, midH)" in gpu and "gl.viewport(0, 0, dw, dh)" in gpu
    assert "gl.viewport(gx" not in gpu
    # probe-validated fast mode with mediump-safe fallback chain
    assert "SRGB8_ALPHA8" in gpu and "uHwDecode" in gpu
    # float16/P3 attempt first when genuinely supported, then the
    # probe-validated 8-bit fallback chain (large/small x hw/shader)
    assert "attempts.push([true, false, true])" in gpu
    assert "[true, true, false], [true, false, false]" in gpu
    assert "[false, true, false], [false, false, false]" in gpu
    assert "probeCase(2048, 256, 512, 64)" in gpu
    # no hot-path GPU sync
    assert "gl.getError() !==" not in gpu and "gl.getError() ===" not in gpu
    # Mitchell upscale kernel, Lanczos3 downscale; exact 1:1 unfiltered
    assert "uMitchell" in gpu and "16.0 / 3.0" in gpu
    assert "webgl2-tiled-mitchell" in script
    assert "Math.round(L.dispW * dpr) === stageW" in script
    # browser-path dest snapped to device grid (no half-pixel blur at 1:1)
    assert "Math.round((L.offX - sx + rx / repScale * L.zoom) * dpr) / dpr" in script
    # CPU filter: flat taps + opaque fast path, worker-serializable
    assert "let opaque" in viewer and "offsets" in viewer
    # animated AVIF sniff
    assert "'avis'" in viewer and "png|webp|avif" in viewer


def test_viewer_animated_sniff_avif():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    harness = """
const fs = require('fs');
eval(fs.readFileSync(process.argv[1], 'utf8'));
const box = brands => { const b = new Uint8Array(8 + brands.length * 4);
  const len = b.length; b[0]=len>>>24; b[1]=len>>>16; b[2]=len>>>8; b[3]=len;
  b.set([0x66,0x74,0x79,0x70], 4);
  brands.forEach((br, i) => { for (let j=0;j<4;j++) b[8+i*4+j]=br.charCodeAt(j); });
  return b; };
const cases = [
  [box(['avis','avif']), true],
  [box(['avif','mif1','miaf']), false],
  [box(['mif1','avis']), true],
];
for (const [bytes, want] of cases) {
  const got = viewerBytesAnimated(bytes);
  if (got !== want) { console.error('mismatch', want, got); process.exit(1); }
}
console.log('passed');
"""
    r = subprocess.run(
        [node, "-e", harness, str(ROOT / "web" / "js" / "viewer.js")],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    assert r.returncode == 0, f"node harness failed:\n{r.stdout}\n{r.stderr}"
    assert "passed" in r.stdout


def test_viewer_animated_sniff_jxl():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    # Header bytes from real libjxl encodes (ffmpeg libjxl/libjxl_anim):
    # naked codestream, small-size and U32-size header paths.
    harness = """
const fs = require('fs');
eval(fs.readFileSync(process.argv[1], 'utf8'));
const animSmall = new Uint8Array([255,10,203,4,37,0,32,39,0,18,8,40,0,5,7,5]);
const stillSmall = new Uint8Array([255,10,203,6,0,18,136,2,0,5,7,5,148,28,0,0]);
const animBig = new Uint8Array([255,10,218,21,232,124,8,74,0,64,78,12,69,2,9,2]);
const stillBig = new Uint8Array([255,10,218,21,232,124,12,12,69,2,9,2,0,104,2,0]);
const box = (type, payload) => { const b = new Uint8Array(8 + payload.length);
  const len = b.length; b[0]=len>>>24; b[1]=len>>>16; b[2]=len>>>8; b[3]=len;
  for (let j=0;j<4;j++) b[4+j]=type.charCodeAt(j);
  b.set(payload, 8); return b; };
const cat = (...parts) => { const b = new Uint8Array(parts.reduce((n,p)=>n+p.length,0));
  let o=0; for (const p of parts) { b.set(p,o); o+=p.length; } return b; };
const ftyp = box('ftyp', new Uint8Array([0x6a,0x78,0x6c,0x20,0,0,0,0,0x6a,0x78,0x6c,0x20]));
const cases = [
  [animSmall, true], [stillSmall, false], [animBig, true], [stillBig, false],
  [cat(ftyp, box('jxlc', animSmall)), true],
  [cat(ftyp, box('jxlc', stillSmall)), false],
  [cat(ftyp, box('jxlc', animSmall.subarray(2))), true],
  [cat(ftyp, box('jxlc', stillSmall.subarray(2))), false],
  [cat(ftyp, box('jxlp', cat(new Uint8Array([0,0,0,1]), animSmall))), true],
  [new Uint8Array([255,10,203]), false],
  [new Uint8Array([255,10]), false],
];
for (const [bytes, want] of cases) {
  const got = viewerBytesAnimated(bytes);
  if (got !== want) { console.error('mismatch', want, got, [...bytes]); process.exit(1); }
}
console.log('passed');
"""
    r = subprocess.run(
        [node, "-e", harness, str(ROOT / "web" / "js" / "viewer.js")],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    assert r.returncode == 0, f"node harness failed:\n{r.stdout}\n{r.stderr}"
    assert "passed" in r.stdout


def test_viewer_unsharp_and_gwenview_tranche_wiring():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    harness = """
const fs = require('fs');
eval(fs.readFileSync(process.argv[1], 'utf8'));
// flat field: unsharp is identity
const flat = new Uint8ClampedArray(5*5*4).fill(128);
for (let i=3;i<flat.length;i+=4) flat[i]=255;
const flatBefore = [...flat];
viewerApplyUnsharp(flat, 5, 5);
if (JSON.stringify([...flat]) !== JSON.stringify(flatBefore)) { console.error('flat changed'); process.exit(1); }
// step edge: contrast increases at the boundary, alpha untouched
const step = new Uint8ClampedArray(6*6*4);
for (let y=0;y<6;y++) for (let x=0;x<6;x++) { const i=(y*6+x)*4;
  step[i]=step[i+1]=step[i+2]= x<3?80:176; step[i+3]=255; }
viewerApplyUnsharp(step, 6, 6);
const dark = step[(3*6+2)*4], bright = step[(3*6+3)*4];
if (!(dark < 80 && bright > 176)) { console.error('no sharpen', dark, bright); process.exit(1); }
// transparent neighbour: pixel skipped (no colour halo at alpha edges)
const edge = new Uint8ClampedArray(6*6*4);
for (let y=0;y<6;y++) for (let x=0;x<6;x++) { const i=(y*6+x)*4;
  edge[i]=edge[i+1]=edge[i+2]= x<3?80:176; edge[i+3]= x<3?255:0; }
viewerApplyUnsharp(edge, 6, 6);
if (edge[(3*6+2)*4] !== 80) { console.error('alpha edge sharpened'); process.exit(1); }
console.log('passed');
"""
    r = subprocess.run(
        [node, "-e", harness, str(ROOT / "web" / "js" / "viewer.js")],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    assert r.returncode == 0, f"node harness failed:\n{r.stdout}\n{r.stderr}"
    viewer = (ROOT / "web/js/viewer.js").read_text(encoding="utf-8")
    gpu = (ROOT / "web/js/gpu-lanczos.js").read_text(encoding="utf-8")
    script = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
    html = (ROOT / "web/index.html").read_text(encoding="utf-8")
    # animated JXL sniffed by extension too
    assert "png|webp|avif|jxl" in viewer
    # alpha checkerboard both paint paths
    assert "viewerCheckerFill" in viewer and "viewerCheckerFill(ctx" in script
    assert "viewer-alpha-checker" in script
    # deep-zoom crop + >64MP banded GPU, sharpen pass
    assert "webgl2-crop-mitchell" in script and "opts.crop" in gpu or "{crop, sharpen}" in script
    assert "banded" in gpu and "32 * 1024 * 1024" in gpu
    assert "runSharpen" in gpu and "FS_S_SRC" in gpu
    # post-sharpening: Settings toggle, off by default, downscale only
    assert 'id="viewerPostSharpen"' in html and "saveViewerPostSharpen" in script
    assert "uiConfig.viewer_post_sharpen === true" in script
    assert "const sharpen = !mitchell" in script
    assert "checked" not in html.split('id="viewerPostSharpen"')[1].split(">")[0]
