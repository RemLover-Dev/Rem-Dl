---

description: "Task list for the Rust + Slint native port"
---

# Tasks: Rust + Slint Native Port

**Input**: Design documents from `/specs/001-rust-slint-port/`

**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/

**Tests**: Required by constitution Principle IV and the spec; test tasks are included and MUST be
written before their implementation tasks.

**Organization**: Tasks are grouped by user story so each story can be implemented and validated
independently.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: US1–US4; setup, foundational, and polish tasks carry no story label
- All paths are relative to the repository root; the Python project is never modified

## Path Conventions

- Rust workspace: `../rust/`
- Crates: `../rust/crates/rems-{core,store,sources,download,viewer,ui,app}/`
- Slint files: `../rust/ui/`
- Tests and fixtures: `../rust/tests/`

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Create the new workspace without touching the Python project.

- [x] T001 Create the Cargo workspace at `../rust/Cargo.toml` with members `crates/rems-core`, `crates/rems-store`, `crates/rems-sources`, `crates/rems-download`, `crates/rems-viewer`, `crates/rems-ui`, `crates/rems-app`
- [x] T002 Add `../rust/rust-toolchain.toml` pinning stable Rust with edition 2024
- [x] T003 [P] Add workspace lint/format config in `../rust/Cargo.toml` (`[workspace.lints]`), `../rust/rustfmt.toml`, and `../rust/clippy.toml`
- [x] T004 [P] Create crate skeletons: `../rust/crates/rems-core/src/lib.rs`, `../rust/crates/rems-store/src/lib.rs`, `../rust/crates/rems-sources/src/lib.rs`, `../rust/crates/rems-download/src/lib.rs`, `../rust/crates/rems-viewer/src/lib.rs`, `../rust/crates/rems-ui/src/lib.rs`, `../rust/crates/rems-app/src/main.rs`
- [x] T005 [P] Create the Slint skeleton `../rust/ui/app.slint` with an empty native window and include it from `../rust/crates/rems-ui/build.rs`
- [X] T006 [P] Add CI workflow `.github/workflows/rust.yml` running fmt, clippy, and `cargo test --workspace`
- [x] T007 [P] Create fixture directories `../rust/tests/fixtures/viewer/`, `../rust/tests/fixtures/sources/`, and `../rust/tests/fixtures/db/` with `.gitkeep`
- [X] T008 [P] Create packaging directories `../rust/packaging/windows/`, `../rust/packaging/linux/`, and `../rust/packaging/macos/`
- [x] T009 [P] Add `../rust/target/` and fixture output patterns to `.gitignore` without changing existing Python ignores
- [X] T010 [P] Add `../rust/README.md` with build, run, and test commands from `quickstart.md`

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Shared infrastructure every user story depends on.

**⚠️ CRITICAL**: No user story work can begin until this phase is complete.

- [x] T011 Implement typed errors with `thiserror` in `../rust/crates/rems-core/src/error.rs`
- [x] T012 Implement settings loading from the existing settings source in `../rust/crates/rems-core/src/config.rs` (unknown keys preserved on write)
- [x] T013 Implement data/library path resolution in `../rust/crates/rems-core/src/paths.rs` using the `directories` crate and honoring explicit settings paths
- [x] T014 Implement `tracing` setup with a local file appender and no remote sink in `../rust/crates/rems-core/src/logging.rs`
- [x] T015 Implement the SSRF guard and guarded HTTP client in `../rust/crates/rems-core/src/net.rs` (reject private/loopback/link-local targets for user URLs)
- [x] T016 Implement per-site token-bucket rate limiting plus exponential backoff helpers in `../rust/crates/rems-core/src/ratelimit.rs`
- [x] T017 Implement the cooperative `CancelToken` in `../rust/crates/rems-core/src/cancel.rs`
- [x] T018 Define the object-safe `SourceWorker` trait and shared types (`SearchQuery`, `SourceListing`, `Candidate`, `ResolvedAsset`, `SourceError`) in `../rust/crates/rems-sources/src/lib.rs`
- [x] T019 Implement shared HTML/JSON parsing and tag-normalization helpers in `../rust/crates/rems-sources/src/util.rs`
- [x] T020 Implement CLI parsing in `../rust/crates/rems-app/src/cli.rs` per `contracts/cli.md` (`--config`, `--library`, `--data-dir`, `--no-dedup`, `--auto-jxl`, `--jxl-lossless`, `--jxl-effort`, `--version`, `--help`; unknown flags exit 2)
- [x] T021 Wire the binary entry point to open the Slint window in `../rust/crates/rems-app/src/main.rs`
- [X] T022 [P] Scaffold the Python parity harness in `../rust/tests/parity_python.rs` and `../rust/tests/common/mod.rs` that invokes the frozen app through a JSON bridge

**Checkpoint**: Workspace builds, window opens, and shared primitives are tested.

---

## Phase 3: User Story 1 - Launch and Use a True Native App (Priority: P1) 🎯 MVP

**Goal**: Native window searches supported sources and downloads files with the same naming and
folder rules as the Python app.

**Independent Test**: On a machine with no browser, launch the app, search one source, download
one image, and confirm the file and path match the Python app for the same post.

### Tests for User Story 1

- [X] T023 [P] [US1] Capture recorded HTTP fixtures for every source in `../rust/tests/fixtures/sources/<site>/`
- [X] T024 [P] [US1] Write the source contract test in `../rust/crates/rems-sources/tests/contract.rs` covering search, resolve, rate limit, cancellation, and malformed data
- [X] T025 [P] [US1] Write the search-to-download integration test in `../rust/crates/rems-download/tests/e2e.rs`

### Implementation for User Story 1

- [x] T026 [P] [US1] Implement the Rule34 worker in `../rust/crates/rems-sources/src/rule34.rs`
- [x] T027 [P] [US1] Implement the Safebooru worker in `../rust/crates/rems-sources/src/safebooru.rs`
- [x] T028 [P] [US1] Implement the Gelbooru worker in `../rust/crates/rems-sources/src/gelbooru.rs`
- [x] T029 [P] [US1] Implement the Gsbooru worker in `../rust/crates/rems-sources/src/gsbooru.rs`
- [x] T030 [P] [US1] Implement the Zerochan worker in `../rust/crates/rems-sources/src/zerochan.rs`
- [x] T031 [P] [US1] Implement the Yande.re worker in `../rust/crates/rems-sources/src/yande.rs`
- [x] T032 [P] [US1] Implement the Konachan worker in `../rust/crates/rems-sources/src/konachan.rs`
- [x] T033 [P] [US1] Implement the Danbooru worker in `../rust/crates/rems-sources/src/danbooru.rs`
- [x] T034 [P] [US1] Implement the Sankaku worker in `../rust/crates/rems-sources/src/sankaku.rs`
- [x] T035 [P] [US1] Implement the e-shuushuu worker in `../rust/crates/rems-sources/src/eshuushuu.rs`
- [x] T036 [P] [US1] Implement the Nekos.best worker in `../rust/crates/rems-sources/src/nekos_best.rs`
- [x] T037 [P] [US1] Implement the Nekos.life worker in `../rust/crates/rems-sources/src/nekos_life.rs`
- [x] T038 [P] [US1] Implement the NekosAPI worker in `../rust/crates/rems-sources/src/nekosapi.rs`
- [x] T039 [P] [US1] Implement the Nekosia worker in `../rust/crates/rems-sources/src/nekosia.rs`
- [X] T040 [P] [US1] Implement the Anime-DL worker in `../rust/crates/rems-sources/src/anime_dl.rs`
- [X] T041 [P] [US1] Implement the Pixiv worker in `../rust/crates/rems-sources/src/pixiv.rs`
- [X] T042 [P] [US1] Implement the Pinterest worker in `../rust/crates/rems-sources/src/pinterest.rs`
- [X] T043 [P] [US1] Implement the X/Twitter worker in `../rust/crates/rems-sources/src/x_twitter.rs`
- [x] T044 [US1] Build the source registry keyed by the exact Python `site` strings in `../rust/crates/rems-sources/src/registry.rs`
- [X] T045 [US1] Implement the download queue and state machine (`queued -> active -> completed | failed | cancelled | deduplicated`) in `../rust/crates/rems-download/src/queue.rs`
- [x] T046 [US1] Implement resumable HTTP download with partial-file verification in `../rust/crates/rems-download/src/fetch.rs`
- [x] T047 [US1] Port `sanitize_filename`, `sanitize_path_component`, `folder_component`, and `media_subdir` in `../rust/crates/rems-core/src/naming.rs`, enforcing that output stays inside the library root
- [x] T048 [US1] Implement fsync-then-rename atomic publish so a truncated file is never given a final name in `../rust/crates/rems-download/src/publish.rs`
- [X] T049 [US1] Implement the JXL encode/decode wrapper mirroring quality, lossless, and effort settings in `../rust/crates/rems-download/src/jxl.rs`
- [X] T050 [US1] Wire retry/backoff and per-site concurrency into the queue in `../rust/crates/rems-download/src/queue.rs`
- [X] T051 [P] [US1] Implement the search view model in `../rust/crates/rems-ui/src/search.rs`
- [X] T052 [P] [US1] Implement the downloads view model in `../rust/crates/rems-ui/src/downloads.rs`
- [X] T053 [US1] Build the Slint search and downloads screens in `../rust/ui/search.slint` and `../rust/ui/downloads.slint`
- [X] T054 [US1] Wire UI callbacks to tokio tasks and deliver results with `slint::invoke_from_event_loop` in `../rust/crates/rems-app/src/wire.rs`
- [X] T055 [US1] Implement plain-language status, progress, and retry banner in `../rust/crates/rems-ui/src/status.rs`

**Checkpoint**: US1 is fully usable and testable without the viewer, gallery, or installer.

---

## Phase 4: User Story 2 - Preview Images Without Moire Artifacts (Priority: P2)

**Goal**: The native viewer reproduces the scale-aware Lanczos low-pass filter and shows no moire
banding.

**Independent Test**: Run `cargo test -p rems-viewer --test viewer_golden`; open the fixtures at
fit, 50%, and 200% and confirm no banding.

### Tests for User Story 2

- [X] T056 [P] [US2] Add the Node fixture generator `../rust/tests/fixtures/viewer/generate.mjs` that runs the current `viewerLanczosResize` over high-frequency images at three ratios
- [X] T057 [P] [US2] Write `../rust/crates/rems-viewer/tests/viewer_golden.rs` asserting identical dimensions and max per-channel difference <= 2/255 for every fixture

### Implementation for User Story 2

- [x] T058 [US2] Port the filter to `../rust/crates/rems-viewer/src/lanczos.rs` with `ratio = source / target`, `scale = max(1, ratio)`, `radius = 3 * scale`, edge-normalized taps, premultiplied alpha, horizontal-then-vertical passes, and row caching
- [X] T059 [US2] Implement the display cache keyed by `(source_path, mtime, display_w, display_h)` in `../rust/crates/rems-viewer/src/cache.rs`
- [X] T060 [US2] Implement the Slint `SharedPixelBuffer<Rgba8Pixel>` bridge in `../rust/crates/rems-ui/src/viewer.rs` with no UI-side smoothing
- [X] T061 [US2] Build the Slint viewer screen in `../rust/ui/viewer.slint` with fit/zoom/pan and next/previous
- [X] T062 [US2] Wire viewer zoom, pan, and navigation in `../rust/crates/rems-ui/src/viewer.rs`
- [X] T063 [US2] Add the 24 MP / 1/4-scale performance test asserting <150 ms in `../rust/crates/rems-viewer/tests/perf.rs`
- [X] T064 [US2] Add the transparent-edge and no-upscale tests in `../rust/crates/rems-viewer/tests/edges.rs`

**Checkpoint**: US2 passes the 2/255 gate and the UI shows the filtered preview.

---

## Phase 5: User Story 3 - Keep the Existing Library and History (Priority: P3)

**Goal**: The Rust app opens the existing databases and library with no re-import, and dedup keeps
the larger copy with merged tags.

**Independent Test**: Point `--data-dir` at a copy of real `gallery.db` and `dedup.sqlite3`; browse
Gallery and History, search a tag, and run a dedup pass.

### Tests for User Story 3

- [X] T065 [P] [US3] Write `../rust/crates/rems-store/tests/compat.rs` opening copies of real databases and asserting every table, column, index, and trigger from `data-model.md`
- [X] T066 [P] [US3] Write the dedup keep-larger and tag-merge test in `../rust/crates/rems-store/tests/dedup.rs`

### Implementation for User Story 3

- [x] T067 [US3] Implement the gallery store in `../rust/crates/rems-store/src/gallery.rs`; connections MUST set `journal_mode=WAL` and `synchronous=NORMAL`, and no `ALTER`, `DROP`, or migration may run
- [x] T068 [US3] Implement the dedup store in `../rust/crates/rems-store/src/dedup.rs` with `image_hashes` and `source_hashes`, the unique index `uq_source_hashes(image_id, site, algo, hash)`, and batched commits every 32 writes
- [x] T069 [US3] Implement history paging and search in `../rust/crates/rems-store/src/history.rs`
- [x] T070 [US3] Implement tag normalization and search parity in `../rust/crates/rems-store/src/tags.rs`; `normalized` MUST be `LOWER(REPLACE(tag, '_', ' '))` and each image carries each tag once per bucket
- [x] T071 [US3] Implement the dedup pipeline (signature lookup, keep larger by `content_w * content_h` then bytes, merge tags, then delete loser) in `../rust/crates/rems-download/src/dedup.rs`
- [x] T072 [US3] Implement the two-step case-only folder rename in `../rust/crates/rems-core/src/rename.rs`
- [X] T073 [P] [US3] Implement the gallery view model with paging, filters, and selection math in `../rust/crates/rems-ui/src/gallery.rs`
- [X] T074 [P] [US3] Implement the history view model with paging and search in `../rust/crates/rems-ui/src/history.rs`
- [X] T075 [US3] Build `../rust/ui/gallery.slint` with a virtualized grid
- [X] T076 [US3] Build `../rust/ui/history.slint` with selectable rows and a context menu
- [X] T077 [US3] Implement click, shift-click, drag-paint, Ctrl+A, bulk copy, and bulk delete in `../rust/crates/rems-ui/src/selection.rs`
- [X] T078 [US3] Implement native clipboard copy of images and paths with `arboard` in `../rust/crates/rems-ui/src/clipboard.rs`
- [X] T079 [US3] Implement native folder selection with `rfd` in `../rust/crates/rems-ui/src/folder_picker.rs`
- [X] T080 [US3] Implement settings persistence in `../rust/crates/rems-ui/src/settings.rs` and `../rust/ui/settings.slint`, preserving unknown keys

**Checkpoint**: US3 reads and writes the real databases with no re-import and no data loss.

---

## Phase 6: User Story 4 - Install and Update on Each Platform (Priority: P4)

**Goal**: Native installers for Windows, Linux, and macOS with desktop integration.

**Independent Test**: Install each package on a clean VM and launch from the desktop entry.

- [X] T081 [P] [US4] Add the Inno Setup script in `../rust/packaging/windows/rems-dl.iss`
- [X] T082 [P] [US4] Add Linux `.desktop`, AppImage, and deb packaging in `../rust/packaging/linux/`
- [X] T083 [P] [US4] Add macOS `.app` and dmg packaging in `../rust/packaging/macos/`
- [X] T084 [US4] Add the `cargo-packager` configuration in `../rust/Cargo.toml` or `../rust/packaging/packager.toml`
- [X] T085 [US4] Add desktop entries and icons under `../rust/packaging/` referencing the existing `icon/` assets without modifying them
- [X] T086 [US4] Add the clean-VM install smoke checklist in `../rust/packaging/INSTALL.md`
- [X] T087 [US4] Add version and update metadata sourced from `../rust/Cargo.toml` into the packaged binary

**Checkpoint**: All three installers launch the native app with no browser or runtime setup.

---

## Phase 7: Polish & Cross-Cutting Concerns

**Purpose**: Final gates across stories.

- [X] T088 Run the full Python parity harness and fix every divergence in `../rust/tests/parity_python.rs`
- [X] T089 Audit loopback/SSRF/no-telemetry posture in `../rust/crates/rems-core/src/net.rs` and `../rust/crates/rems-app/src/main.rs`
- [X] T090 Profile startup, history search, and viewer on the reference machine and record results in `../rust/README.md`
- [X] T091 Add keyboard navigation and accessibility labels to `../rust/ui/*.slint`
- [X] T092 Update `CHANGELOG.md` and add `../rust/README.md` user notes without editing Python files
- [X] T093 Add the CI matrix (Windows, macOS, Linux) to `.github/workflows/rust.yml`
- [x] T094 Run `cargo fmt --check` and `cargo clippy --workspace -- -D warnings` across `../rust/crates/**/src/` and fix all findings
- [x] T095 Audit `../rust/crates/**/tests/` and `../rust/tests/` for `#[ignore]`, skipped tests, and deleted assertions; none may remain
- [ ] T096 Execute every scenario in `specs/001-rust-slint-port/quickstart.md` and record pass/fail in the PR description

---

## Dependencies

```
Setup (T001-T010)
  -> Foundational (T011-T022)
     -> US1 (T023-T055)  [MVP]
     -> US2 (T056-T064)  [needs T021 window + T060 bridge]
     -> US3 (T065-T080)  [needs T018 source types + T021]
     -> US4 (T081-T087)  [needs US1 built binary]
        -> Polish (T088-T096)
```

- US1 depends only on Setup + Foundational.
- US2 depends on the window from T021; it does not depend on US1's sources.
- US3 depends on the source types from T018 for dedup integration, but gallery/history reading can
  start after Foundational.
- US4 depends on a working US1 binary.
- Polish runs after all selected stories.

## Parallel Execution Examples

### User Story 1

```bash
# Fixtures and tests
Task: "T023 Capture recorded HTTP fixtures"
Task: "T024 Write source contract test"
Task: "T025 Write search-to-download integration test"

# All 18 workers touch different files
Task: "T026 rule34" ... Task: "T043 x_twitter"

# UI view models
Task: "T051 search view model"
Task: "T052 downloads view model"
```

### User Story 2

```bash
Task: "T056 Node fixture generator"
Task: "T057 golden test"
```

### User Story 3

```bash
Task: "T065 store compat test"
Task: "T066 dedup test"
Task: "T073 gallery view model"
Task: "T074 history view model"
```

### User Story 4

```bash
Task: "T081 Windows installer"
Task: "T082 Linux packaging"
Task: "T083 macOS packaging"
```

## Implementation Strategy

### MVP First

1. Complete Phase 1 and Phase 2.
2. Complete Phase 3 (US1): native search and download.
3. Validate US1 independently with `quickstart.md` scenarios 1, 2, and 6.
4. Stop for review before starting US2/US3.

### Full Parity

1. US1 → US2 → US3 → US4, validating each checkpoint.
2. Run the full parity harness (T088) before packaging sign-off.
3. Complete Polish before merging.

## Notes

- Tests MUST fail before implementation and pass after; never skip or delete a test.
- The Python project MUST remain byte-for-byte unchanged; verify with `git status` before merging.
- The viewer golden gate (2/255) is non-negotiable per Principle III.
- Commit after each task or logical group.
