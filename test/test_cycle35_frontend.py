from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")
PLANNING = (ROOT / "web/js/planning.js").read_text(encoding="utf-8")
CTX = (ROOT / "web/js/contextmenu.js").read_text(encoding="utf-8")
STYLE = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")


def test_single_keyboard_activation_handler():
    # cycle35 A: two Enter/Space handlers both click()ed — nekosapi rows
    # toggled back to zero and the history picker opened+closed instantly
    assert "a second click() here double-toggled" in UX
    assert UX.count("event.preventDefault(); el.click();") == 1
    assert "'chip-remove', 'nekosapi-toggle'" not in UX


def test_ime_enter_never_acts():
    # cycle35 B: IME candidate-confirm Enter must not add chips, search,
    # install, or start a worker
    assert UX.count("event.keyCode === 229") == 2
    assert "event.keyCode !== 229" in UX  # nav filter
    assert 'e.key !== "Enter" || e.isComposing || e.keyCode === 229' in SCRIPT


def test_planning_bulk_stale_preview_blocked():
    # cycle35 C: rows carry their source text; edited text hides Import
    # and the import guard refuses a stale preview
    assert "let planBulkSourceText = null" in PLANNING
    assert "source: planBulkSourceText" in PLANNING
    assert "Text changed since Normalize" in PLANNING
    assert "stale preview must never import" in PLANNING
    # draft removed after close() so onClose save cannot resurrect it
    assert PLANNING.index("planBulkModal.close()") < PLANNING.index(
        'localStorage.removeItem("planBulkDraft")'
    )


def test_planning_deleted_row_stays_deleted_and_source_focus():
    assert 'if (row.deleted) return "";' in PLANNING
    assert "focusedCb" in PLANNING
    assert "item.tabIndex = 0; item.focus();" in PLANNING


def test_queue_focus_distinguishes_bump_from_cancel():
    # cycle35 D: both were .queue-x, restore picked bump (first match)
    assert '"queue-x queue-cancel"' in SCRIPT
    assert '"queue-x queue-bump"' in SCRIPT
    assert 'focusKey.kind === "bump" ? ".queue-bump" : ".queue-cancel"' in SCRIPT


def test_context_menu_escape_peels_only():
    # cycle35 E: stopPropagation does not stop same-node document
    # capture handlers — select mode was wiped by the same Escape
    assert "e.stopImmediatePropagation()" in CTX


def test_long_press_swallow_anchored_at_release():
    # cycle35 F: hold >1.2s used to outlive the 700ms swallow window
    assert "swallow window runs from release" in UX
    assert "if (_longPressEl) { event.preventDefault(); return; }" in UX


def test_dead_css_removed():
    # cycle35 ponytail: 71 exact-selector dead declarations removed
    # (15 color-mix Tier C + 9 shorthand-kill + 43 cross-media + 4 orphan
    # vars); recount after removal = 0
    assert "--tab-hover-bg" not in STYLE
    assert "--text-shadow" not in STYLE
    assert ".clear-log-btn:hover" not in STYLE
    assert "{ }" not in STYLE and "{ }" not in SHELL
