<!--
Sync Impact Report
Version change: 1.0.0 -> 2.0.0
Bump rationale: MAJOR. The mandated runtime and UI toolkit change from Python + Flask + pywebview
to Rust + Slint, which the constitution classifies as a MAJOR amendment. Principle intent is
preserved; only the stack-specific wording changes.
Modified principles:
  - I. Local-Only, Native Desktop (reworded: no listener in normal use; loopback if one exists)
  - IV. Test-Verified Behavior (reworded: cargo test + parity harness for Rust; pytest for the
    frozen Python reference)
  - V. Dependency and Complexity Discipline (reworded: Cargo.toml and requirements.txt)
Modified sections:
  - Technology and Platform Constraints (Rust + Slint workspace; Python frozen reference)
  - Development Workflow and Quality Gates (cargo test, parity harness, viewer golden gate)
Added sections: none
Removed sections: none
Deferred items: none
-->

# Rems Dl Constitution

## Core Principles

### I. Local-Only, Native Desktop

Rems Dl is a native desktop application, not a hosted website. Normal use MUST NOT start a web
server or expose any network listener. If a listener is introduced for a future remote-server
feature, it MUST bind only to `127.0.0.1` on an ephemeral port and MUST NOT be exposed to the
local network without explicit user opt-in. Outbound requests to user-supplied URLs MUST pass the
existing SSRF guard. No telemetry, analytics, or remote logging may be added. Rationale: users
scrape personal media libraries; a leak of the control plane or browsing history is unacceptable.

### II. No Data Loss

Every operation that moves, renames, deduplicates, or deletes user files MUST be reversible or
crash-safe. Case-only folder renames MUST use the existing two-step rename. Deduplication MUST
keep the larger copy and merge tags before deleting the other. Downloads MUST remain resumable.
A failure in any pipeline stage MUST leave the user's original files intact. The existing SQLite
databases (`gallery.db`, `dedup.sqlite3`) MUST be read and written byte-compatibly, with no
destructive migration. Rationale: the library is the product; silent loss is the worst possible
defect.

### III. Display Fidelity (NON-NEGOTIABLE)

The viewer's scale-aware Lanczos low-pass resampling in `web/script.js`
(`viewerLanczosResize`, `software-lanczos3-v2`) MUST be preserved in behavior by any UI rewrite.
Downscaled previews MUST widen the source footprint as the image shrinks and MUST normalize
coefficients at image edges with premultiplied alpha. A fixed-size kernel that reintroduces
minification aliasing or moire patterns is a regression. The Rust port MUST match the reference
filter with a maximum per-channel difference of 2/255 and identical output dimensions on
high-frequency test images before it replaces the current path. Rationale: the anti-moire filter
is a deliberate, hard-won visual guarantee; a naive native image widget silently discards it.

### IV. Test-Verified Behavior

Behavior changes MUST ship with a test that fails before the change and passes after. The Rust
workspace under `../rust/` is verified with `cargo test`, including golden-image tests, SQLite
fixture tests, and a parity harness that runs the frozen Python app as the oracle. The Python
suite under `test/` remains the reference suite for the frozen app. New scrapers, dedup paths,
download queue changes, folder-policy changes, and viewer changes require dedicated tests. Tests
MUST NOT be deleted or skipped to reach a green build. Rationale: multi-threaded scraping and
filesystem mutation have too many edge cases to verify by hand.

### V. Dependency and Complexity Discipline

New dependencies MUST be justified by a capability the standard library and existing crates or
packages cannot provide. Rust dependencies are pinned in `Cargo.toml`; Python dependencies remain
pinned with upper bounds in `requirements.txt`. A feature that is not requested MUST NOT be added.
Refactors MUST delete more than they add where possible, and MUST preserve existing error
handling, rate limiting, and validation. Rationale: every dependency and abstraction is a future
migration cost.

## Technology and Platform Constraints

The primary application is a Rust stable (edition 2024) desktop binary built in the `../rust/` Cargo
workspace, with Slint 1.x for the native UI and no webview. The engine uses tokio for async work,
reqwest with rustls for HTTP, rusqlite with bundled SQLite for the byte-compatible stores, the
`image` crate plus `jpegxl-rs`/libjxl for image and JPEG XL handling, and `image_hasher` for
perceptual hashes. The existing Python 3.10+ application at the repository root is frozen as the
reference implementation and parity oracle; it MUST NOT be modified, removed, or repackaged by
Rust work. Packaging targets native installers for Windows, Linux, and macOS (Inno Setup,
desktop/AppImage/deb, and `.app`/dmg). Headless/server mode is out of scope for the native app in
this release; remote-server support is a later feature. Any further change to the runtime stack,
UI toolkit, or packaging format is a MAJOR governance amendment and requires a written migration
plan that preserves Principle III and the user's on-disk library.

## Development Workflow and Quality Gates

- Run `cargo test --workspace` in `../rust/` before proposing a merge.
- Run the Python parity harness and confirm no divergence from the frozen reference.
- Verify the native app launches with no webview and starts no network listener in normal use.
- For any viewer or image-path change, attach before/after evidence on a high-frequency test
  image proving the Lanczos low-pass behavior is unchanged and within the 2/255 tolerance.
- Confirm the Python project's files are unchanged by the Rust build and test runs.
- Keep `CHANGELOG.md` and release notes current for user-visible changes.

## Governance

This constitution supersedes conflicting practices. Amendments require a written proposal, a
version bump under semantic versioning, and an update to the Sync Impact Report. MAJOR covers
removal or redefinition of a principle, a runtime/UI-stack change, or a change to the data
guarantees. MINOR covers a new principle or materially expanded guidance. PATCH covers wording
and non-semantic clarification. All reviews MUST verify compliance; any complexity that violates
Principle V MUST be justified in the change description.

**Version**: 2.0.0 | **Ratified**: 2026-11-21 | **Last Amended**: 2026-11-21
