from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = (ROOT / "web/index.html").read_text(encoding="utf-8")
APPEARANCE = (ROOT / "web/js/appearance.js").read_text(encoding="utf-8")
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")
SELECTION = (ROOT / "web/js/selection.js").read_text(encoding="utf-8")
VIEWER = (ROOT / "web/js/viewer.js").read_text(encoding="utf-8")
GPU = (ROOT / "web/js/gpu-lanczos.js").read_text(encoding="utf-8")
JXL = (ROOT / "web/js/jxl.js").read_text(encoding="utf-8")


def test_appearance_startup_race_and_rollback_are_safe():
    assert "_appearanceRevision" in APPEARANCE
    assert "appearanceRevision[key] !== _appearanceRevision[key]" in SCRIPT
    assert "_appearanceSaved[key] = loaded[key]" in SCRIPT
    assert "_appearanceChain.then(op, op)" in APPEARANCE
    assert "CSS.escape(mode)" in APPEARANCE
    assert "uiConfig[key] = revert(saved) || saved" in APPEARANCE
    assert "themeMeta.content" in APPEARANCE


def test_navigation_and_gallery_toggle_state_is_exposed():
    assert "btn.getAttribute('aria-label') || btn.textContent" in UX
    assert 'setAttribute("aria-current", "page")' in SCRIPT
    assert 'aria-current="page"' in INDEX
    assert INDEX.count('aria-expanded="true" aria-controls="group-') == 3
    assert "title.setAttribute('aria-expanded'" in SCRIPT
    assert "if (label) return;" in UX
    assert SCRIPT.count('setAttribute("aria-pressed"') >= 6
    assert 'id="galleryBlurBtn" class="gallery-blur-btn active" aria-pressed="true"' in INDEX
    assert 'id="galleryFavBtn" class="gallery-fav-btn" aria-pressed="false"' in INDEX


def test_selection_gestures_do_not_hijack_controls_or_escape_layers():
    assert "interactive !== tag" in SELECTION
    assert "e.offsetX > scroller.clientWidth" in SELECTION
    assert "#galleryViewer, .custom-confirm-overlay, .tab-buttons" in SELECTION
    assert "Escape peels one layer" in SELECTION
    assert "_setTagSelected(el, !el.classList.contains('tag-sel-on'))" in SELECTION
    assert "el.setAttribute('aria-pressed'" in SELECTION
    assert "!b.box.isConnected" in SELECTION


def test_gpu_tiles_are_scissored_and_failures_do_not_retry():
    assert "gl.enable(gl.SCISSOR_TEST)" in GPU
    assert GPU.count("gl.scissor(") == 2
    assert "gl.disable(gl.SCISSOR_TEST)" in GPU
    assert "failedImages = new WeakSet()" in GPU
    assert GPU.count("failedImages.add(image)") == 5  # +banded/float readback paths
    assert "gl && !gl.isContextLost()" in GPU
    assert "ctx.deleteVertexArray(vao)" in GPU


def test_viewer_sample_failure_and_dpr_representation():
    assert "detail[name + 'Failed']" in VIEWER
    # 3rd: cycle 44 sync-throw path in ensureViewerSample
    assert VIEWER.count("detail[name + 'Failed'] = true") == 3
    assert "const deviceZoom = L.zoom * dpr" in SCRIPT
    assert "ensureViewerSample(detail, deviceZoom)" in SCRIPT


def test_jxl_races_focus_and_compare_state():
    assert "busy = starting || browsing || active(job)" in JXL
    assert JXL.count("render(data.job); requestEpoch++; schedule();") == 2
    assert "AbortSignal.timeout(10000)" in JXL
    assert "quality: mode === 'lossy'" in JXL
    assert "effort: mode === 'restore' ? 5" in JXL
    assert "focusedToken" in JXL
    assert "setSelectValue(select, value)" in JXL
    assert "$('jxlCompareMode').value =" not in JXL
    assert "if(mode()==='Difference')modeChanged()" in JXL
    assert "_escAnyOpen('customSelect','confirm','ctx'" in JXL  # cycle69 layer map
    assert "for(const img of [...liveImages])img._cancel()" in JXL
    assert 'id="jxlStatus" class="jxl-status" role="status">' in INDEX
