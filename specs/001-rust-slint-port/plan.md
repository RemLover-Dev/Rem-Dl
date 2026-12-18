# Implementation Plan: Rust + Slint Native Port

**Branch**: `001-rust-slint-port` | **Date**: 2026-11-21 | **Spec**: [spec.md](./spec.md)

**Input**: Feature specification from `/specs/001-rust-slint-port/spec.md`

## Summary

Rewrite Rems Dl as a single native Rust desktop application with a Slint UI, built in a new
`../rust/` workspace alongside the unchanged Python project. The Rust app reads and writes the exact
existing SQLite databases, implements the same source workers, download queue, dedup/JXL pipeline,
and gallery/history behavior, and reproduces the scale-aware Lanczos low-pass viewer from
`web/script.js` with a max per-channel difference of 2/255 against the reference. Headless/server
mode is out of scope; the native window is the only UI in this release.

## Technical Context

**Language/Version**: Rust stable, edition 2024 (MSRV pinned in `../rust/rust-toolchain.toml`)

**Primary Dependencies**: Slint 1.x (UI), tokio (async runtime), reqwest + rustls (HTTP),
rusqlite with bundled SQLite (byte-compatible DB access), image (decoding), jpegxl-rs/libjxl
(JXL encode/decode), image_hasher (perceptual hashes), scraper/serde_json (HTML/JSON parsing),
arboard (clipboard), rfd (native file dialogs), notify-rust (notifications), tracing (logs),
rayon (parallel image work)

**Storage**: Existing SQLite files (`gallery.db`, `dedup.sqlite3`) and the on-disk media library,
read and written byte-compatibly; JSON settings and caches in the existing locations

**Testing**: `cargo test` (unit + integration), golden-image tests for the Lanczos filter,
recorded-fixture contract tests per source, SQLite fixture tests against copies of real schemas,
and a Python-parity harness that runs the frozen app as the oracle

**Target Platform**: Windows 10+, macOS 12+, and Linux (glibc, X11/Wayland); desktop app only

**Project Type**: Desktop application (native UI + local engine), new workspace in `../rust/`

**Performance Goals**: Interactive window in <5 s; 20k-image history search <2 s; viewer preview
for a 24 MP image at fit-to-window in <150 ms on a reference machine; downloads saturate the
configured concurrency

**Constraints**: No webview or embedded browser; no listener beyond loopback (and none for normal
use); byte-compatible SQLite; viewer max channel delta 2/255; Python project untouched; no
telemetry

**Scale/Scope**: 18 source workers, ~85 existing HTTP routes' worth of user-facing features, two
SQLite databases, libraries of 20k+ images

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle | Status | Notes |
|-----------|--------|-------|
| I. Local-Only, Native Desktop | PASS | Native Slint window; no webview; no listener in normal use; SSRF guard ported |
| II. No Data Loss | PASS | Byte-compatible DB; resumable downloads; keep-larger dedup; two-step case renames |
| III. Display Fidelity (NON-NEGOTIABLE) | PASS (gated) | Rust Lanczos port validated against JS reference at 2/255 before replacing the viewer |
| IV. Test-Verified Behavior | PASS | Golden tests, source contract tests, DB fixtures, Python parity harness |
| V. Dependency and Complexity Discipline | PASS (justified) | New crates are required by the mandated stack; each is listed in research with a rejected simpler alternative |
| Technology Constraints | **AMENDMENT REQUIRED** | The constitution currently mandates Python + Flask + pywebview. This feature changes the runtime and UI toolkit, which the constitution classifies as a MAJOR amendment. |

**Gate decision**: Implementation MUST NOT start until `.specify/memory/constitution.md` is amended
to v2.0.0 with the Rust/Slint stack, the `../rust/` directory, the frozen Python reference, and the
same Principles I–V. The amendment is a prerequisite task, not part of this plan's code.

## Project Structure

### Documentation (this feature)

```text
specs/001-rust-slint-port/
├── plan.md              # This file
├── research.md          # Phase 0 output
├── data-model.md        # Phase 1 output
├── quickstart.md        # Phase 1 output
├── contracts/           # Phase 1 output
│   ├── source-worker.md
│   ├── store-schema.md
│   ├── viewer-filter.md
│   ├── ui-viewmodel.md
│   └── cli.md
└── tasks.md             # Phase 2 output (/speckit.tasks)
```

### Source Code (repository root)

```text
../rust/                              # new workspace; Python project untouched
├── Cargo.toml                     # workspace
├── rust-toolchain.toml
├── ui/                            # .slint files
│   ├── app.slint
│   ├── gallery.slint
│   ├── viewer.slint
│   ├── downloads.slint
│   ├── history.slint
│   └── settings.slint
├── crates/
│   ├── rems-core/                 # config, paths, errors, logging, settings
│   ├── rems-store/                # gallery.db + dedup.sqlite3, byte-compatible
│   ├── rems-sources/              # source trait + 18 workers
│   ├── rems-download/             # queue, resume, dedup pipeline, JXL
│   ├── rems-viewer/               # Lanczos filter, caches, preview decode
│   ├── rems-ui/                   # Slint view models, image bridge, callbacks
│   └── rems-app/                  # binary, wiring, platform integration
├── tests/
│   ├── fixtures/                  # DB copies, source responses, reference images
│   ├── viewer_golden.rs
│   ├── store_compat.rs
│   └── parity_python.rs
└── packaging/
    ├── windows/                   # Inno Setup script
    ├── linux/                     # .desktop, AppImage/deb
    └── macos/                     # .app bundle, dmg
```

**Structure Decision**: One Cargo workspace with feature-focused crates so the UI, engine, and
store can be tested without launching a window. The Python project stays at the repository root,
frozen. `../rust/` is chosen so the rust-anything MCP can analyze the Python source, bridge units,
record behavior, and gate each port without touching the original.

## Complexity Tracking

| Violation | Why Needed | Simpler Alternative Rejected Because |
|-----------|------------|-------------------------------------|
| New runtime/UI stack (Rust + Slint) | Explicit user requirement; native app without a webview | Keeping Python + pywebview fails the "native app, not a webapp" requirement |
| Multi-crate workspace | UI must be testable headlessly; store and viewer need isolated golden tests | A single crate would force a window for every test and make the 2/255 viewer gate awkward |
| libjxl dependency | JXL encode/decode parity with the current pipeline | Decode-only crates cannot write JXL, which FR-013 requires |
| Python parity harness | Constitution III and IV require proof against the reference | Manual comparison is not reproducible and cannot gate merges |

## Phase 0: Research

See [research.md](./research.md). All Technical Context unknowns are resolved there; no
`NEEDS CLARIFICATION` items remain.

## Phase 1: Design

- [data-model.md](./data-model.md) — entities and the byte-compatible SQLite schema
- [contracts/](./contracts/) — source-worker trait, store schema, viewer filter, UI view model, CLI
- [quickstart.md](./quickstart.md) — build, run, and parity-validation scenarios

## Post-Design Constitution Re-Check

| Principle | Status | Post-design note |
|-----------|--------|------------------|
| I. Local-Only, Native Desktop | PASS | `rems-app` opens a Slint window; no HTTP server crate is linked |
| II. No Data Loss | PASS | `rems-store` writes through WAL with the same pragmas and keep-larger logic |
| III. Display Fidelity | PASS | `rems-viewer` ships the ported filter plus a golden test at 2/255 |
| IV. Test-Verified Behavior | PASS | Contracts define the tests; parity harness runs the frozen Python app |
| V. Dependency and Complexity Discipline | PASS | Research lists each crate with a rejected alternative |
| Technology Constraints | AMENDMENT REQUIRED | Still blocking; amend to v2.0.0 before `/speckit.tasks` implementation |
