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

## Done (cycle 22, tranches 1+2)

1. **Lookup-coupled (index.html):** `openTab('X', this)` x25 ->
   `data-action="open-tab"`, `toggleDropdown('X')` x18 (incl. the
   `galleryRootsMenu` + `loadGalleryRoots()` combo via `data-then`) ->
   `data-action="toggle-dropdown"`. Every lookup that parsed the `onclick`
   attribute (appearance.js active-tab background; script.js openTab fallback,
   worker nav icon, history-jump, wallpaper upload, and all dropdown-button
   label lookups) now matches `dataset.arg` or
   `[data-action="toggle-dropdown"][data-arg="X"]`; a test pins that no
   `getAttribute('onclick')` / `[onclick=` selector remains in web/js.
2. **Simple value handlers (index.html):** `changeThemeMode(this.value)` x3,
   `changeSurfaceStyle(this.value)` x3, `toggleMenu` x3, `selectSort` x2,
   `selectHistorySort` x2, `openHistoryPicker` x2, `renderPlanning` x2
   (input + change), `historySearchInput(this.value)`, and the
   `if (event.key==='Enter') ...` keydown set x12 (ten add-tag inputs,
   gallery search, gallery-root add with its `preventDefault` kept via
   `data-prevent`). The dispatcher in web/js/ux.js is now keyed by event
   type (click/input/change/keydown); Enter targets resolve through the
   fixed `ENTER_ACTIONS` allowlist, never dataset interpolation.

Index inline handlers: 126 -> 53.

## Remaining, in safe order

3. **Template-string handlers (script.js ~95, planning.js, viewer.js):**
   gallery cards/tags/context menus. These embed escaped user data
   (`escJs(...)`) inside handler code today; moving to `data-*` attributes
   plus delegation removes that escaping surface entirely — do it per
   surface (tags, cards, menus), keeping `escapeHtml` on attribute values.
   The remaining 53 index.html handlers (viewer/selection/settings buttons,
   fullscreen-key capture, misc one-off `onchange` selects) convert in the
   same pass style — each is a plain named call with literal args.
4. **Image `onerror`/`onload`:** replace with delegated capture-phase
   `error`/`load` listeners keyed by class, then delete the attributes.
5. **Flip the CSP:** remove `'unsafe-inline'` from script-src in
   core/web_security.py (Rem/Lord side), keep `style-src 'unsafe-inline'`
   until inline `style=` attributes are also gone (separate effort), and
   add a test asserting zero `on*=` attributes in web/ and no
   `'unsafe-inline'` in script-src. Verify in a real browser: every tab,
   dropdown, gallery card, viewer, and settings control.
