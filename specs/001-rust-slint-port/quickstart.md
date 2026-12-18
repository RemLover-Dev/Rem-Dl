# Quickstart: Rust + Slint Native Port

**Feature**: 001-rust-slint-port | **Date**: 2026-11-21

Validation guide for the Rust app. Implementation details live in `tasks.md` and the code; this
file only proves the feature works end to end.

## Prerequisites

- Rust stable with the pinned toolchain in `../rust/rust-toolchain.toml`
- Platform build tools: MSVC on Windows, Xcode command line tools on macOS, `build-essential` and
  the Slint system libraries on Linux
- Node.js only for regenerating viewer fixtures from the reference JS filter
- Python 3.10+ only for the parity harness that runs the frozen app

## Setup

```bash
cd rust
cargo build --workspace
```

## Run

```bash
# Native window (default)
cargo run -p rems-app

# Isolated data directory so tests never touch the real library
cargo run -p rems-app -- --data-dir /tmp/rems-dl-test --library /tmp/rems-dl-library
```

Expected: a native window opens in under 5 seconds, with no browser or webview process started.

## Automated Tests

```bash
cd rust
cargo test --workspace
cargo test -p rems-viewer --test viewer_golden
cargo test -p rems-store --test store_compat
cargo test -p rems-app --test parity_python
```

Expected: all pass; the viewer golden test reports max per-channel delta <= 2/255.

## Validation Scenarios

1. **Native launch** — run `rems-app`; confirm a native window, no webview, and no listening port
   (`ss -ltnp` shows nothing owned by the process).
2. **Search and download** — search one source, download one image, confirm the file, name, and
   folder match the Python app for the same post.
3. **Viewer fidelity** — open each fixture in `../rust/tests/fixtures/viewer/` at fit, 50%, and 200%;
   confirm no moire banding and that `viewer_golden` passes.
4. **Library compatibility** — point `--data-dir` at a copy of a real `gallery.db` and
   `dedup.sqlite3`; open Gallery and History; search a tag; confirm no re-import prompt.
5. **Dedup** — download an image already in the library; confirm the larger copy survives and tags
   merge.
6. **Resume** — start a large download, kill the app, relaunch, and confirm it resumes or restarts
   with no truncated final file.
7. **JXL** — enable auto-JXL, download, and confirm a `.jxl` file plus progress reporting.
8. **Packaging** — install the Windows, Linux, and macOS packages on clean VMs; confirm desktop
   entries and launch.

## Constitution Gates

- Principle III: `viewer_golden` is mandatory and must pass at 2/255.
- Principle IV: no test may be skipped or deleted to pass the suite.
- Technology Constraints: the constitution must be amended to v2.0.0 before implementation begins.

## Packaging

```bash
# Linux example; see ../rust/packaging/<platform>/ for the others
cargo packager --release --formats appimage,deb
```

Expected: an installable artifact with a desktop entry that launches the native app.
