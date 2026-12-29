# CSP inline-handler migration plan

Goal: drop `'unsafe-inline'` from `script-src` (core/web_security.py) without
breaking the UI. That is only safe when **zero** inline event-handler
attributes remain in web/index.html and in JS template strings; removing it
earlier silently kills every remaining handler.

## Done (cycle 20)

Repetitive, lookup-free handlers converted to `data-action`/`data-arg` with a
fixed allowlist dispatcher in web/js/ux.js (no eval, no `window[dataset]`):
`dropdown-check` (+ optional `data-then`), `toggle-worker`, `clear-log`,
`live-color` — 96 attributes in index.html plus the dynamic dropdown-item
templates in script.js/planning.js. Index inline handlers: 225 -> 126
(counting only `on*="..."` attributes; meta content excluded by the test).

## Remaining, in safe order

1. **Lookup-coupled (index.html):** `openTab('X', this)` x25 and
   `toggleDropdown('X')` x18. Other code finds these buttons by parsing the
   `onclick` attribute (appearance.js, script.js tab/dropdown lookups).
   Convert lookups to `[data-action="open-tab"][data-arg="X"]` first, in the
   same commit as the attribute conversion, with a test pinning that no
   `getAttribute('onclick')` remains.
2. **Simple value handlers (index.html):** `changeThemeMode(this.value)`,
   `changeSurfaceStyle(this.value)`, `toggleMenu`, `selectSort`,
   `selectHistorySort`, `openHistoryPicker`, `renderPlanning`, and the
   `if (event.key==='Enter') ...` keydown set — extend the allowlist with
   `data-value`/`data-key` variants; never interpolate dataset into code.
3. **Template-string handlers (script.js ~95, planning.js, viewer.js):**
   gallery cards/tags/context menus. These embed escaped user data
   (`escJs(...)`) inside handler code today; moving to `data-*` attributes
   plus delegation removes that escaping surface entirely — do it per
   surface (tags, cards, menus), keeping `escapeHtml` on attribute values.
4. **Image `onerror`/`onload`:** replace with delegated capture-phase
   `error`/`load` listeners keyed by class, then delete the attributes.
5. **Flip the CSP:** remove `'unsafe-inline'` from script-src in
   core/web_security.py (Rem/Lord side), keep `style-src 'unsafe-inline'`
   until inline `style=` attributes are also gone (separate effort), and
   add a test asserting zero `on*=` attributes in web/ and no
   `'unsafe-inline'` in script-src. Verify in a real browser: every tab,
   dropdown, gallery card, viewer, and settings control.
