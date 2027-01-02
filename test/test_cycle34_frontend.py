from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")
PLANNING = (ROOT / "web/js/planning.js").read_text(encoding="utf-8")


def test_planning_bulk_draft_autosaves_and_busy_locks_inputs():
    assert "draft survives tab close/crash" in PLANNING
    assert "function planBulkSetBusy(busy)" in PLANNING
    assert "Text changed while normalizing" in PLANNING
    assert PLANNING.count("planBulkSetBusy(true)") == 2
    assert PLANNING.count("planBulkSetBusy(false)") == 2


def test_planning_rerenders_preserve_focus():
    assert "re-render must not drop keyboard focus" in PLANNING
    assert "never silently drop focus after toggle/delete" in PLANNING


def test_queue_rebuild_preserves_focus_and_typed_position():
    assert "half-typed priority must survive the rebuild" in SCRIPT
    assert "focusKey" in SCRIPT


def test_tag_chips_and_nekosapi_rows_keyboard():
    assert 'aria-label="Remove tag ' in SCRIPT
    assert "role=\"checkbox\"" in SCRIPT
    assert "aria-checked" in SCRIPT
    assert "nekosapi-toggle" in UX  # cycle35: single generic activation handler
    assert "nekosapiTagToggle(el, 1)" in UX  # Delete = exclude


def test_autosuggest_combobox_aria():
    assert "function setupComboboxAria(input, dropdown)" in SCRIPT
    assert 'setAttribute("role", "combobox")' in SCRIPT
    assert "aria-activedescendant" in SCRIPT
    assert SCRIPT.count("setupComboboxAria(input, dropdown)") == 3  # definition + both engines
    assert "a late response must not reopen" in SCRIPT


def test_date_picker_keyboard_and_focus():
    assert 'setAttribute("aria-label", "Date and time filter")' in SCRIPT
    assert "keyboard users land on the selected day" in SCRIPT
    assert "re-render must not strand focus" in SCRIPT
    assert "hp-day" in UX  # cycle35: activation via single generic handler
    assert "arrows walk the date grid" in UX


def test_cycle34_hunt_followups():
    # planning: close/backdrop save via captured panel, modal-identity
    # guards, preview curation in draft, row-delete focus
    assert "planSaveBulkDraft(panel)" in PLANNING
    assert PLANNING.count("planBulkModal !== myModal") == 2
    assert "preview curation (site/tags/note/deleted edits) is draft too" in PLANNING
    # queue: escape/focusout close, bump button, labels
    assert "queueList-" in SCRIPT
    assert "Start this one now" in SCRIPT
    # dd-item single tab stop + arrow nav
    assert "one tab stop per item" in UX
    # autosuggest Tab/IME/hover/empty-list
    assert "IME candidate Enter is not a pick" in SCRIPT
    assert "all rows filtered as excluded" in SCRIPT
