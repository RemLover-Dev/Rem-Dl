from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENTRY = (ROOT / "Rems_Dl.py").read_text(encoding="utf-8")
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
CTX = (ROOT / "web/js/contextmenu.js").read_text(encoding="utf-8")


def test_no_whole_object_ui_config_posts():
    assert "JSON.stringify(uiConfig)" not in SCRIPT
    assert "saveUiConfigPatch" in SCRIPT
    for patch in ("{viewer_zoom_pct:", "{fullscreen_key:", "{colors:", "{wallpapers:", "gallery_blur_nsfw:"):
        assert patch in SCRIPT


def test_favorites_serialized_and_epoch_guarded():
    assert "_queueFavoriteSave" in SCRIPT
    assert "favSeqAtIssue === _favoriteSeq" in SCRIPT
    assert "_favoriteSeq++" in CTX  # bulk invalidates pending toggle


def test_gallery_failure_rolls_back_and_toasts():
    assert "currentGalleryPage = prevPage" in SCRIPT
    assert SCRIPT.count('showToast("Gallery failed to load"') == 2


def test_entry_races_fixed():
    # auto-JXL hold precedes enqueue
    hook = ENTRY.split("def _auto_jxl_hook")[1].split("def ")[0]
    assert hook.index("mark_download_held") < hook.index("_auto_jxl_queue.put")
    # session pool loser/evicted closed
    assert "lost the build race" in ENTRY and "old.close()" in ENTRY
    # refresh claims locked, reset on start failure
    assert "_nekosapi_refresh_lock" in ENTRY and "_fp_refresh_lock" in ENTRY
    # SIGTERM never swallowed; shutdown claimed before closing
    assert "never swallow SIGTERM" in ENTRY and "_shutdown_claimed = True" in ENTRY
    # viewer lease expiry + display timeout
    assert "expired heartbeat must not resurrect" in ENTRY
    assert "fut.result(timeout=30)" in ENTRY
