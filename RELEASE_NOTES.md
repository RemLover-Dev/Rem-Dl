# Rem 6.0 - Rems Dl Release Notes

We are excited to present **Rem 6.0 (Rems Dl v6.0.0)**! This major release adds **X (Twitter)** downloading with automatic strip stitching, a dedicated **Download Planning List**, **multi-site tag watchers** with a unified Notifications feed, **per-site permanent tag excludes**, major **gallery/viewer performance and UX upgrades**, a rewritten faster **Zerochan** engine, and comprehensive **security & deployment hardening**.

---

## 🚀 What's New in Rem 6.0

### 🌐 New Platforms & Workflow Tools
- **X (Twitter) Support:** Download original-size photos (`?name=orig`) from X profiles via cookie authentication (`X_COOKIES` + `X_USERNAME`), including automatic vertical-strip stitching for multi-photo artworks.
- **Download Planning List:** Stage and organize searches before running them — add/edit entries manually, bulk-import and normalize text lists, clean up duplicates, and filter by source or completion status.
- **Multi-Site Watchers & Unified Notifications:** Watch tags across 12 sites (Danbooru, Gelbooru, Rule34, Safebooru, Konachan, Yande.re, Sankaku, Gsbooru, AnimePictures, e-shuushuu, Zerochan, Pixiv) alongside Pixiv artist follows and an X account watcher, all merged into one newest-first Notifications feed.
- **Per-Site Permanent Tag Excludes:** Save permanent excluded tags per site that apply automatically to searches and queued jobs.

### 🖼️ Gallery, Viewer & Performance Overhaul
- **Instant Server-Side History:** The History archive now searches and pages in SQLite (30 rows per screen, 300 per fetch) instead of transferring multi-megabyte JSON payloads on every tab switch.
- **Gallery Extra Roots & Dimension Search:** Mount additional local/external archive folders (`gallery_roots`), filter images by pixel dimensions (`w:` / `h:`), and use rich right-click context menus for thumbnails, tags, and dimension pills.
- **Marquee Selection & Viewer Upgrades:** Drag-paint and rubber-band selection across gallery cards and tag pills, live animated GIF/APNG playback, stabilized tag info box width, and improved category pill contrast.
- **JXL Conversion-Synced Cards & Progress Bar:** Deferred card publication prevents keep-larger dedup flashes and holds cards until their auto-JXL conversion finishes, backed by a live "Converting" progress gauge.
- **Faster Zerochan Engine & Bounded Caches:** Single-process `gallery-dl` listing with 4-way concurrent post-page fetches and streaming progress bars (without patching installed `gallery-dl`), plus bounded display/thumbnail/preview caches and memory slimming.

### 🔒 Security & Deployment Hardening
- **Mandatory Headless Access Token:** Headless and Docker deployments now require `REMS_ACCESS_TOKEN` even on loopback, with exponential rate-limit backoff on failed sign-ins and `REMS_ALLOWED_HOSTS` enforcement for non-loopback binds.
- **Reverse-Proxy Subpath Support:** Deploy cleanly under a URL prefix (e.g., `/remdl`) using `REMS_BASE_PATH`.
- **Hardened APIs & Runtime Safety:** Secrets are masked in `GET /api/api-settings`, extension installs are strictly opt-in (`REMS_ALLOW_LOCAL_EXT=1`), a single-instance lock prevents concurrent database corruption, and CodeQL/audit hardening secures gallery paths, SSRF proxies, and error responses.

### ⚠️ Breaking Changes & Removals
- **Pinterest Removed:** The deprecated Pinterest worker, UI tab, settings, wallpapers, and `pinterest-dl` dependency have been removed.
- **Headless / Docker Auth Required:** Headless and container deployments must authenticate with `REMS_ACCESS_TOKEN` (or the auto-generated `database/rems_access_token` file), and non-loopback `REMS_HOST` bindings require both `REMS_ACCESS_TOKEN` (32+ characters) and `REMS_ALLOWED_HOSTS`.

---

## 📦 Downloads & Packages

| File | Platform | Type | Description |
|------|----------|------|-------------|
| **`Rems-Dl-Windows-x64-Setup.exe`** | Windows (x64) | Installer | **Recommended for Windows.** Full setup with automatic Visual C++ runtime detection & installation. |
| **`Rems-Dl-Windows-x64-Portable.zip`** | Windows (x64) | Portable Archive | Standalone portable folder with bundled `vc_redist.x64.exe`. Extract and launch `Rems_Dl.exe`. |
| **`Rems-Dl-Linux-x86_64.tar.gz`** | Linux (x86_64) | Standalone Archive | Standalone Linux application with `install-desktop.sh` integration script. |
| **`ghcr.io/remlover-dev/rems-dl:latest`** | Linux (Docker) | Container Image | Official container image for zero-host-dependency headless server deployment. |
