from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CTX = (ROOT / "web/js/contextmenu.js").read_text(encoding="utf-8")
PLANNING = (ROOT / "web/js/planning.js").read_text(encoding="utf-8")
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")
INDEX = (ROOT / "web/index.html").read_text(encoding="utf-8")


def test_contextmenu_keyboard_and_touch():
    # ARIA menu semantics + focusable rows
    assert "setAttribute('role', 'menu')" in CTX
    assert "setAttribute('role', 'menuitem')" in CTX
    assert "aria-haspopup" in CTX and "aria-expanded" in CTX
    assert "row.tabIndex = -1" in CTX
    # arrow/Home/End/Enter navigation, Escape peels one level
    for key in ("ArrowDown", "ArrowUp", "ArrowRight", "ArrowLeft", "Home", "End", "Enter"):
        assert f"e.key === '{key}'" in CTX
    assert "Escape peels one submenu level" in CTX
    # touch: click toggles submenus (hover never fires on touch)
    assert "touch" in CTX and "_ctxOpenSub(row, false)" in CTX
    # keyboard invocation at 0,0 anchors to the invoking element
    assert "keyboard invocation (Menu key / Shift+F10)" in CTX
    # focus restored to invoker on close; pointer-leave does not close
    # a keyboard-driven menu
    assert "_ctxInvoker" in CTX
    assert "if (!_ctxMenus.length || _ctxKeyboard) return" in CTX


def test_planning_modal_focus_management():
    assert 'setAttribute("role", "dialog")' in PLANNING
    assert 'setAttribute("aria-modal", "true")' in PLANNING
    assert "aria-labelledby" in PLANNING
    # Tab trap in top modal only + focus restore + initial focus
    assert 'e.key === "Tab"' in PLANNING
    assert "previousFocus" in PLANNING
    assert "initial focus" in PLANNING


def test_video_seek_keyboard():
    assert 'role="slider"' in SCRIPT and 'aria-label="Seek"' in SCRIPT
    assert "aria-valuenow" in SCRIPT and "aria-valuetext" in SCRIPT
    assert "keyboard seek: arrows step 5s" in SCRIPT
    # j/l seek, arrows stay prev/next except on seek/volume controls
    assert "j/l seek" in SCRIPT
    assert "closest('.gv-progress-wrap, .gv-vol-slider')" in SCRIPT
    # control bar stays while keyboard focus is inside it
    assert "ctrls.contains(document.activeElement)" in SCRIPT
    assert ".gallery-video-ctrls:focus-within" in SHELL
    assert ".ctx-item:focus" in SHELL


def test_contextmenu_touch_and_parent_row():
    # touch tap must not open-then-close via synthesized mouseenter
    assert "pointerenter" in CTX and "e.pointerType !== 'mouse'" in CTX
    assert "addEventListener('mouseenter'" not in CTX
    # Escape/ArrowLeft refocus the actual parent row
    assert "_parentRow" in CTX
    # long-press invocation for touch/iOS
    assert "long-press = right-click" in UX


def test_viewer_dialog_focus():
    assert 'id="galleryViewer" class="gallery-viewer u-hidden" role="dialog"' in INDEX
    assert "_viewerFocusIn" in SCRIPT and "_viewerInvoker" in SCRIPT
    assert "trap Tab inside the dialog" in SCRIPT
    # menu / JXL compare own keys while open over the viewer
    assert "document.querySelector('.ctx-menu, #jxlCompareModal:not([hidden])')" in SCRIPT
    # single/history video gets the id Space/J-L look up
    assert SCRIPT.count("video.id = 'galleryViewerVideo'") == 2
