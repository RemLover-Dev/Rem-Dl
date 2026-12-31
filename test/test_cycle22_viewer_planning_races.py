"""Cycle 22 part B: viewer/planning race guards (queue items 9, 10, 11,
14, 16). Source pins in the style of test_cycle21_entry_guards."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
JS = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
PLANNING = (ROOT / "web/js/planning.js").read_text(encoding="utf-8")
APPEARANCE = (ROOT / "web/js/appearance.js").read_text(encoding="utf-8")
JXL = (ROOT / "web/js/jxl.js").read_text(encoding="utf-8")
SELECTION = (ROOT / "web/js/selection.js").read_text(encoding="utf-8")


def test_delete_viewer_image_captures_identity_before_awaits():
    body = JS.split("async function deleteViewerImage()")[1].split(
        "function toggleFocusMode")[0]
    # identity captured before the confirm await, busy-guarded
    assert body.index("const singleFilename = viewerSingleFilename") \
        < body.index("await customConfirm")
    assert "_viewerDeleteBusy" in body
    # splice by id, never by the (possibly navigated-away) viewerIndex
    assert "findIndex(i => i.id === img.id)" in body
    assert "splice(viewerIndex" not in body
    # gallery mode reports failures too, not just single mode
    assert body.count('showToast("Delete failed') >= 2


def test_boundary_page_flip_retired_by_close_or_newer_nav():
    assert "let _viewerNavGen = 0;" in JS
    close = JS.split("function closeGalleryViewer()")[1][:200]
    assert "_viewerNavGen++" in close
    nav = JS.split("function viewerNav(dir, opts)")[1].split("function toggleViewerFav")[0]
    assert "const navGen = ++_viewerNavGen;" in nav
    assert nav.count("if (navGen !== _viewerNavGen) return;") == 2


def test_detached_gallery_video_is_torn_down():
    assert "function teardownGalleryVideo(wrap)" in JS
    helper = JS.split("function teardownGalleryVideo(wrap)")[1][:300]
    assert "v.pause()" in helper and "removeAttribute('src')" in helper
    # every wrap removal goes through the helper; no bare .remove() left
    assert "vw.remove()" not in JS
    assert "oldWrap.remove()" not in JS
    assert "old.remove()" not in JS.split("showViewerImage")[1].split(
        "_viewerLease")[0]
    # autoplay only while still attached
    assert "video.isConnected && video.paused" in JS


def test_autosuggest_close_cancels_pending_debounce():
    close = JS.split("function close() {")[1][:200]
    assert "clearTimeout(timer)" in close


def test_planning_toggle_load_and_modal_races():
    assert "planPendingIds" in PLANNING
    assert "planLoadEpoch" in PLANNING
    load = PLANNING.split("async function loadPlanning()")[1].split(
        "async function togglePlanDone")[0]
    assert "if (epoch !== planLoadEpoch) return;" in load
    toggle = PLANNING.split("async function togglePlanDone")[1].split(
        "async function deletePlanEntry")[0]
    assert "planPendingIds.has(id)" in toggle
    assert "entrySaving" in PLANNING
    assert "planBulkBusy" in PLANNING
    # dead helper removed (its only occurrence was the definition)
    assert "function planChip" not in PLANNING


def test_appearance_posts_sequenced_with_rollback():
    assert "_appearanceChain" in APPEARANCE
    assert "_appearanceSaved" in APPEARANCE
    assert "seq !== _appearanceSeq[key]" in APPEARANCE


def test_jxl_tab_trap_and_browse_race():
    assert "index===-1" in JXL
    assert "browseSeq" in JXL
    assert "else refresh()" not in JXL  # identical branches collapsed


def test_selection_stale_supclick_lets_keyboard_clicks_through():
    click = SELECTION.split("document.addEventListener('click'")[1]
    assert "if (e.detail === 0) return;" in click
