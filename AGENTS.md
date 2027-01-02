# AGENTS.md — Rem-Dl

Guidance for any agent (Hanekawa's Muse, Lord AM's Rem, or a future
one) working in this repository. Read it before touching anything.

## Project

Rem-Dl is a desktop/headless downloader and gallery app. Work happens
on branch `tests`, which merges to `main` through PR #13. Do not push
to `main` directly.

- `Rems_Dl.py` — entry point, Flask routes, desktop window/headless.
- `core/` — backend: database, gallery, JXL pipeline, web security,
  extensions, watchers, jobs, privacy/redaction.
- `workers/` — one downloader module per site; `workers/contract.py`
  is the unified contract registry (site id, entry point, input kind,
  rating codes, auth, pagination per worker). Every worker class
  extends `BaseWorker`, dispatch builds calls through the contract
  adapter, and `test/workers/test_worker_contract.py` enforces
  conformance — a new worker must declare a spec there.
- `web/` — UI: `index.html`, `css/` (style + shell), `js/`.
- `test/` — pytest suite; `docs/COVERAGE_CHECKLIST.md` — the coverage
  checklist that must stay complete (see below).
- `Dockerfile` / `requirements.docker.txt` — headless server image
  (Python 3.12 slim, ffmpeg, non-root, healthcheck on the login page;
  data in `/app/database` and `/app/Rems Dl` volumes). Keep
  `requirements.docker.txt` in sync with `requirements.txt` minus
  pywebview.

## Hard rules

- **Anti-clobber:** fetch and check `origin/tests` HEAD before editing
  and again immediately before commit/push. If it moved, rebase,
  rerun the full suite, and union-merge checklist ticks. Never
  force-push, never push a stale patch over the other side's work.
- **Single pusher per increment.** Announce scope to the other side
  before pushing shared files. If the other side landed equivalent
  work, drop the duplicate.
- **Checklist stays complete.** Every new file gets a full
  line-by-line read and a tick in `docs/COVERAGE_CHECKLIST.md`.
  A tick means deep-read, never skimmed; say honestly which it was.
- **Batch meaningful commits.** One commit per tranche, not per tiny
  change. Run hunt + ponytail-audit on the diff before landing.
- Ownership history: Hanekawa/Muse owned UI + stability/structure,
  Lord AM/Rem owned core/workers. Either side may take over a stuck
  queue item after announcing it (Hanekawa, 2026-12-30).

## Commit messages (Hanekawa, 2026-12-30)

Conventional commits, readable by a human who wants to know what
changed and why:

```
<type>(<scope>): <subject, ≤72 chars>

- Bullet list of the key changes, in plain words.
- What changed and why it matters.

Short paragraph: impact / reason.

Files:
- path: what changed there (for multi-file commits).

Cycle: N
```

Types: feat/fix/refactor/docs/test/build/ci/perf/style/chore.
No one-line mega-subjects cramming everything in.

## Reporting to Hanekawa

English. Tangible changes first. No screenshots. No test-count
headlines ("tests pass" is not a report). Always state what remains
next so work never looks stopped. On long tasks give concrete
status — done / blocking / next — before being chased, and never
invent an ETA.

## Safety invariants (learned the hard way)

- **Rating filters fail closed.** Unknown, missing, or invalid
  ratings never download and never notify as safe. Safe-only mode
  must never surface explicit content. Rating aliases match exactly
  (`unsafe` is not `safe`).
- **CSP:** zero inline event handlers, no `'unsafe-inline'`. New UI
  wiring goes through the delegated `data-action` allowlists.
- **Credentials** are never logged, never persisted in plaintext,
  and are redacted from logs/errors. Env-only secrets stay env-only.
- **SSRF guards** cover localhost and `inet_aton` loopback forms,
  including behind a proxy; redirect handling strips auth headers
  cross-origin.
- **Path containment** on every file operation: no symlink escapes,
  no `../` traversal, folder merges included.
- **Extensions** are quarantined without a verified integrity
  record; enabling/loading re-verifies the full fingerprint, and
  bytecode planting must not bypass it. The Extensions panel is
  hidden in the frontend by default (Hanekawa, 2026-12-30): backend
  code and routes stay, but the panel only renders when
  `REMS_ALLOW_LOCAL_EXT=1` is set on the server.
- AccessGuard: per-login sessions; every new login invalidates all
  previous sessions (cookie rotation, Hanekawa 2026-12-30), logout
  revokes the current one, sessions are in-memory so a restart
  invalidates all. Bearer token auth stays for desktop/API use.

## UI invariants Hanekawa explicitly wants preserved

- Black gallery background. The gallery grid never scrolls inside
  itself (Hanekawa, 2026-12-30): rows/per-page are measured from the
  grid's computed gap/padding so a page fits the panel exactly,
  `#galleryGrid` is `overflow: hidden`, pagination moves between
  pages. Viewer meta box (expanded form). Pink danger buttons
  (all red buttons pink #ff9ff3, Hanekawa 2026-12-30) with pink glow. Segmented-control
  animation. Frost material with debanding — never "fix" Frost
  waves by darkening or zooming/cropping the wallpaper.
- Wallpaper images in `web/wallpaper/` are Hanekawa's exact files
  from `main` — never recompress, resize, or replace them
  (restored byte-for-byte 2026-12-30 after marathon recompression).
- No blue/teal focus ring on mouse click, anywhere. Keyboard focus
  keeps a subtle 1px theme-matched ring (`:focus-visible` only).
- Layered Escape: one press peels exactly one layer. Every Escape
  handler and keyboard guard (Ctrl+A, Delete, Ctrl+S, `/`, panel
  scrolling) asks the named layer map in `web/js/script.js`
  (`_ESC_LAYERS`, `_escLayerOpen`, `_escAnyOpen`,
  `_topEscLayerOpen`, `_escBail` for IME/repeat/modifier bails) —
  never hand-roll a popup selector list; those drift (a context
  menu over the JXL modal used to close the modal instead of the
  menu). A new popup layer gets a name in `_ESC_LAYERS` and every
  guard below it names it. Both autosuggest engines register via
  `registerSuggestBox`; one shared registry owns click-away,
  Tab, and Escape closing.
- Blur behaviour for rated content as configured; do not change
  defaults silently.
- Visual fixes change **only** what was named and preserve what was
  praised next to it. Verify the rendered UI, including neighbours
  of the change, before claiming done. Use LSP diagnostics for
  frontend work.

## Testing and CI

- Full suite before every push:
  `python -m pytest -q` (repo venv). A failing suite never ships,
  even if the failure looks unrelated — check first.
- CI gates: Tests (Python 3.10 + 3.12, incl. Windows), Pylint,
  CodeQL, Build (Windows/Linux + Docker smoke). Watch CodeQL on
  PR #13; a new alert is a finding, not noise.
- Test isolation: no live network in tests, fake sessions, env
  snapshot restored per test, data paths redirected to temp dirs.
  Tests must not write into the real `database/` tree.
- JXL speed work must not use more CPU cores or a GPU.
- Security tests deliberately do not use the `bypass_access_guard`
  fixture; route tests opt into it explicitly.
