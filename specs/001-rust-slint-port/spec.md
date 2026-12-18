# Feature Specification: Rust + Slint Native Port

**Feature Branch**: `001-rust-slint-port`

**Created**: 2026-11-21

**Status**: Draft

**Input**: User description: "write this project in rust and using slint to make it a native app not a webapp; be sure to conserve our moire technique that protects against lanczos patterns, it's inside script.js; use the rust-anything MCP to write in rust"

## Clarifications

### Session 2026-11-21

- Q: Should the Rust port ship as staged slices or as one big-bang release? → A: Big-bang full parity, built in a separate directory; do not remove the Python project.
- Q: How must the Rust app handle the existing library database and history files? → A: Byte-compatible schema; read and write the exact existing SQLite files.
- Q: What pixel tolerance defines a passing match between the Rust preview and the current Lanczos filter? → A: Max per-channel difference of 2/255 with identical output dimensions.
- Q: Must the Rust app keep the existing headless/server mode? → A: No; the native app is the primary deliverable. Remote-server support will be added to the native app in a later feature.
- Q: After parity, what role should the existing Python project have? → A: Frozen reference and parity oracle; keep it in the repository unchanged.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Launch and Use a True Native App (Priority: P1)

A user opens Rems Dl and gets a native desktop window with the same scraping, browsing, and
downloading workflow as today, without a browser engine, web server, or localhost page.

**Why this priority**: The core value is the scraper and downloader. If the app cannot launch
natively and complete a download, nothing else matters.

**Independent Test**: Launch the packaged app on a clean machine with no browser installed,
search one source, queue an image, and confirm the file lands on disk.

**Acceptance Scenarios**:

1. **Given** the app is installed, **When** the user launches it, **Then** a native window opens
   within 5 seconds and no browser or webview process is started.
2. **Given** the app is running, **When** the user searches a supported source and starts a
   download, **Then** the image is saved with the same naming and folder rules as the current app.
3. **Given** the app is running, **When** the user closes the window, **Then** in-flight work is
   cancelled cleanly and no partial file is left behind.

---

### User Story 2 - Preview Images Without Moire Artifacts (Priority: P2)

A user views a large, high-frequency image (fine patterns, fabric, screens, line art) at a reduced
size and sees a clean preview with no moire banding or aliasing.

**Why this priority**: The current viewer uses a scale-aware Lanczos low-pass filter that is a
deliberate quality guarantee. A naive native image widget silently reintroduces the artifacts this
filter exists to prevent.

**Independent Test**: Open a set of high-frequency reference images at several zoom levels and
compare the native preview against the current implementation's output.

**Acceptance Scenarios**:

1. **Given** a high-frequency image, **When** the user views it downscaled, **Then** the preview
   shows no moire banding and matches the reference filter's output within the agreed tolerance.
2. **Given an image narrower than the viewport**, **When** the user zooms in, **Then** the preview
   stays sharp and does not resample the full bitmap unnecessarily.
3. **Given a transparent image**, **When it is downscaled**, **Then** edges show no dark or light
   fringing from incorrect alpha handling.

---

### User Story 3 - Keep the Existing Library and History (Priority: P3)

A returning user opens the new native app and finds their existing downloaded library, history,
tags, and duplicate records intact and usable.

**Why this priority**: Users have large existing libraries. A port that starts from an empty
database is not a port; it is data loss.

**Independent Test**: Point the native app at an existing library and database, then browse
history, search tags, and run a dedup pass.

**Acceptance Scenarios**:

1. **Given an existing library and database**, **When the app starts**, **Then** history and gallery
   entries appear without re-importing or re-downloading.
2. **Given a duplicate image already recorded**, **When a download would create the same image,
   **Then** the larger copy is kept and tags are merged exactly as today.
3. **Given a folder whose name differs only by letter case**, **When the user renames it**, **Then**
   the rename completes on case-insensitive filesystems without losing the folder.

---

### User Story 4 - Install and Update on Each Platform (Priority: P4)

A user installs the native app on Windows, Linux, or macOS and receives a working desktop entry,
with no separate browser or runtime setup.

**Why this priority**: A native app that cannot be installed is not shippable.

**Independent Test**: Build the installer for each supported platform and install on a clean VM.

**Acceptance Scenarios**:

1. **Given a Windows machine**, **When the user runs the installer**, **Then** the app appears in the
   start menu and launches.
2. **Given a Linux machine**, **When the user runs the desktop integration step**, **Then** the app
   appears in the application menu and launches.
3. **Given an unsupported platform**, **When the user tries to install**, **Then** the installer
   reports the limitation clearly instead of failing silently.

---

### Edge Cases

- Very large images (e.g., 10000x10000) opened in the viewer must not freeze the UI.
- Missing or corrupted database must be reported and recoverable, not crash the app.
- An interrupted download must resume or restart cleanly without leaving a truncated file.
- Invalid or unreachable source URLs must produce a user-visible error and no crash.
- Duplicate detection across different source sites must not delete both copies.
- A source that rate-limits the app must back off and retry rather than hammering the endpoint.
- Disk full during download or conversion must leave existing files untouched.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST run as a native desktop application with no embedded browser, webview,
  or local web server required for normal use.
- **FR-002**: System MUST support the same set of image sources as the current app, including
  Rule34, Safebooru, Gelbooru, Gsbooru, Zerochan, Nekos.best, Nekos.life, Yande.re, Konachan,
  Danbooru, Sankaku, e-shuushuu, NekosAPI, Nekosia, AnimePictures, Pixiv, and Pinterest.
- **FR-003**: System MUST provide multi-threaded search, listing, and download with live progress.
- **FR-004**: System MUST apply the same file naming, folder layout, and path-safety rules as the
  current app.
- **FR-005**: System MUST keep the existing download queue behavior, including pause, resume, and
  retry.
- **FR-006**: System MUST preserve resumable downloads and never leave a truncated file presented
  as complete.
- **FR-007**: System MUST keep the larger copy when a perceptual-hash duplicate is found and MUST
  merge the duplicate's tags.
- **FR-008**: System MUST read and write the existing library database and history using the exact
  existing schema, with no re-import and no migration that breaks the Python app's ability to read
  the same files.
- **FR-009**: System MUST provide gallery browsing, multi-selection, bulk copy, and bulk delete.
- **FR-010**: System MUST provide tag search and filtering with the same normalization and
  capitalization rules as today.
- **FR-011**: System MUST render downscaled previews with a scale-aware low-pass filter that
  widens its source footprint as the image shrinks, normalizes coefficients at edges, and handles
  alpha correctly.
- **FR-012**: System MUST avoid resampling the full bitmap when the displayed size does not
  require it.
- **FR-013**: System MUST support automatic and on-demand conversion to JPEG XL, including
  progress reporting.
- **FR-014**: System MUST apply the same rate limiting and exponential backoff per source.
- **FR-015**: System MUST keep the local-only security posture: no network listener exposed beyond
  loopback, no telemetry, and SSRF protection for user-supplied URLs.
- **FR-016**: System MUST provide native folder selection and native clipboard copy of images and
  file paths.
- **FR-017**: System MUST make the native window the primary and only user interface in this
  release; headless/server operation is out of scope. The native app MUST be structured so remote
  server support can be added later without a rewrite.
- **FR-018**: System MUST ship installable packages for Windows, Linux, and macOS with desktop
  integration.
- **FR-019**: System MUST preserve settings and preferences across upgrades.
- **FR-020**: System MUST report errors to the user in plain language and MUST NOT crash on a
  single failed source or download.
- **FR-021**: System MUST live in its own directory alongside the existing Python project and MUST
  NOT modify or remove the Python source, tests, or packaging.

### Key Entities *(include if feature involves data)*

- **Source Site**: A supported image provider with its own search, pagination, rate limits, and
  authentication needs.
- **Search Query**: User search terms, filters, ratings, and page position for a source.
- **Image Asset**: A downloaded image with its source URL, local path, dimensions, format, hash,
  and tags.
- **Download Job**: A queued or active download with state, progress, retry count, and target path.
- **Duplicate Group**: A set of image assets considered the same image, with the surviving copy
  and merged tags.
- **History Entry**: A record of a past search or download shown in the history tab.
- **Settings**: User preferences for folders, concurrency, conversion, and UI behavior.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: The app launches to an interactive window in under 5 seconds on a reference machine
  and starts no browser or webview process.
- **SC-002**: 100% of the supported sources can complete a search and a download in the native app.
- **SC-003**: A 20-image batch download completes with the same files, names, and folder layout as
  the current app in a side-by-side comparison.
- **SC-004**: Viewer output on the reference high-frequency image set shows no moire banding and
  stays within a maximum per-channel difference of 2/255 from the current filter at every tested
  zoom level, with identical output dimensions.
- **SC-005**: An existing library of at least 20,000 images opens and is searchable in under 2
  seconds without re-import, using the same database file as the Python app.
- **SC-006**: Duplicate handling keeps the larger copy and merged tags in 100% of the reference
  duplicate set.
- **SC-007**: Interrupted downloads resume or restart with zero corrupted files across 50 forced
  interruptions.
- **SC-008**: Installers for all three platforms install and launch on clean virtual machines.
- **SC-009**: The Python project's files are byte-for-byte unchanged after the port's test and
  build runs.

## Assumptions

- The target implementation is a Rust application with a Slint native UI, per the user's explicit
  request. It is built in a separate directory and does not replace the Python project's files.
- The existing Python application is frozen as the reference implementation and parity oracle; it
  is kept in the repository unchanged.
- The existing on-disk library, database schema, and settings are read and written byte-compatibly;
  no migration is performed.
- The anti-moire resampling behavior in `web/script.js` is the reference for viewer fidelity.
- Network access to the supported sources is available and their public interfaces remain stable
  enough for the port.
- Headless/server operation is out of scope for this release; the native app is the primary
  deliverable, and remote-server support is a later feature.
- No new paid services or telemetry are introduced.
