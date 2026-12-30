"""Cycle 66: keyboard focus survives re-render/delete actions.

The viewer already had a Tab trap; this pins its widened focusable set
and overlay yield, plus the deferred context-menu restore: deleting
the focused card/row must land focus on its neighbour, not <body>.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
CTX = (ROOT / "web/js/contextmenu.js").read_text(encoding="utf-8")


def test_viewer_tab_trap_single_and_complete():
    # one trap only — a second capture handler would double-wrap
    assert SCRIPT.count("trap Tab inside the dialog") == 1
    # every focusable kind the viewer can contain is in the cycle
    for sel in ('textarea:not([disabled])', 'select:not([disabled])',
                'a[href]', 'video[controls]',
                '[tabindex]:not([tabindex="-1"])',
                'input:not([disabled]):not([type="hidden"])'):
        assert sel in SCRIPT, sel
    # active control stays in the cycle even with offsetParent null
    assert "el.offsetParent !== null || el === document.activeElement" in SCRIPT
    # overlays stacked above the viewer own Tab
    assert "_escAnyOpen('ctx', 'jxlModal')" in SCRIPT  # cycle69 layer map


def test_focus_snapshot_history_rows_and_neighbour_fallback():
    assert "'.gallery-card, .image-card-log, [data-ctx], [data-sel-tag]'" in SCRIPT
    # duplicate chips across history rows: row is the identity host
    assert "ae.closest('.image-card-log')" in SCRIPT
    # stable row identity, with the 0 placeholder never matching
    assert 'data-history-id="${Number(img.history_id) || 0}"' in SCRIPT
    assert "host.dataset.historyId !== '0'" in SCRIPT
    # neighbour fallback counts same-kind peers only (nested tag hosts
    # inside history rows must not shift the landing spot)
    assert "const peers = [...container.querySelectorAll(kind)]" in SCRIPT
    assert "peers[Math.min(Math.max(snap.index || 0, 0), peers.length - 1)]" in SCRIPT
    # image-history re-render snapshots/restores like gallery/history do
    body = SCRIPT.split("function renderImageHistory()")[1].split(
        "async function removeImageHistory")[0]
    assert "_focusSnapshot(ui)" in body and "_focusRestore(ui, _fs)" in body


def test_context_delete_captures_focus_before_removing_card():
    body = CTX.split("async function deleteImageFromMenu")[1].split(
        "function historyImageContextMenu")[0]
    # capture must precede card.remove(), restore must follow the reload
    assert body.index("_focusSnapshot(grid)") < body.index("card.remove()")
    assert body.index("await loadGallery()") < body.index("_focusRestore(grid, focusSnap)")
    # last card deleted -> empty-state reset action takes focus
    assert 'reset-gallery-filters' in body
