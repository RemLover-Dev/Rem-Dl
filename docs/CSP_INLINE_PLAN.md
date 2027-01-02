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

## Done (cycle 23, tranches 3+4 + flip)

3. **Template-string handlers:** all gallery cards/tags/context menus,
   history, notifications, watcher rows, tag chips, history picker,
   pagination, wallpaper boxes and toasts converted to
   `data-action`/`data-arg*` (+ `data-ctx` for contextmenu, `data-stop`
   for stopPropagation, capture-phase `data-img` for image error/load,
   mouseover/out containment for hover previews). User data now travels
   in `escapeHtml`-escaped attribute values, never inside handler code;
   the `escJs(...)`-in-handler surface is gone. The remaining 53
   index.html handlers became `data-action="call"` resolved through the
   fixed `CALL_ACTIONS` allowlist in web/js/ux.js.
4. **Image `onerror`/`onload`:** delegated capture-phase listeners keyed
   by `data-img` (thumb retry/load, fallback src, hide).
5. **CSP flipped:** `'unsafe-inline'` removed from script-src in
   core/web_security.py. The login page's one inline script is allowed
   by exact `sha256-` hash (computed per base path), so sign-in still
   works; `style-src 'unsafe-inline'` remains until inline `style=`
   attributes are gone (separate effort). Pinned by
   test/test_cycle23_csp_complete.py (zero `on*=` attributes in web/,
   no inline script blocks, every used data-action has a dispatcher
   entry). Verified in a real browser (desktop + mobile screenshots,
   Gallery/Options/Planning/History, no CSP console errors, blur
   filter intact).

## Style tranche 1 (cycle 27)

181 repeated non-`display` inline styles in index.html moved to a
utility layer at the end of shell.css (triple-class selectors preserve
inline precedence; `!important` still wins as before). index.html
`style=` count: 442 -> 261, ratchet-pinned by
test/test_cycle27_frontend.py. Remaining: 155 `display` styles (JS
reads inline display as state — needs class-based state rework:
tabs/autosuggest/dual-progress first), ~80 singleton patterns, 177
`style=` in JS template strings, and the login page `<style>` element
(hash or externalize). Only then can `style-src 'unsafe-inline'` drop.

Cycle 45 recount: index.html `style="` is now 129 (ratchet ≤141 in
test/test_cycle27_frontend.py) — later tranches landed without updating
the numbers above; treat 129 as current, the tranche-1 figures as history.
