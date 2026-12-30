<div align="center">

# Rem-Dl

**Free, open-source desktop image downloader for booru sites and anime image boards — bulk download from Danbooru, Gelbooru, Rule34, Safebooru, Pixiv, X and more, with duplicate detection and a searchable local gallery.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10+-yellow.svg)](https://python.org)
[![Version](https://img.shields.io/badge/Version-6.0.0-ff9ff3.svg)](CHANGELOG.md)
[![Platforms](https://img.shields.io/badge/Platforms-Windows%20%7C%20Linux-4dabf7.svg)](#downloads)

[English](README.md) | [فارسی](README_fa.md) | [Linux & Docker](#linux-headless-and-docker)

</div>

---

Rem-Dl (Rems Dl) is a **multi-threaded booru downloader** for Windows and Linux.
It bulk-downloads images, GIFs and videos from **17 booru and anime image
sites** — Danbooru, Gelbooru, Rule34, Safebooru, Sankaku, Gsbooru, Konachan,
Yande.re, e-shuushuu, AnimePictures, Zerochan, Pixiv, X (Twitter), Nekos.best,
Nekos.life, NekosAPI and Nekosia — straight into a local folder, then indexes
everything into a **searchable gallery**.

It is a **native desktop application** (powered by `pywebview`): it opens as a
real app window, not a hosted website. The Python backend only listens on
`127.0.0.1` with an ephemeral port, so nothing is exposed to your network and
no browser setup is needed. Headless and Docker modes are available for
servers.

Built for people archiving a collection from several image boards at once:
per-site queues and workers that handle each API's quirks, retry and rate-limit
handling, duplicate detection across sites, offline tag autocomplete, and a
local tag database you can search without hitting the sites again.

---

## Contents

- [Screenshots](#screenshots) · [Features](#features) · [Supported sources](#supported-sources)
- [Downloads](#downloads) · [Windows](#windows) · [Linux, headless and Docker](#linux-headless-and-docker)
- [Project structure](#project-structure) · [Build from source](#build-from-source) · [FAQ](#faq)

## Quick start

- **Windows:** download the installer from [Releases](../../releases) and run it.
- **Linux:** download the tarball from [Releases](../../releases), extract, then `cd Rems_Dl && ./Rems_Dl`.
- **Docker:** `docker pull ghcr.io/remlover-dev/rem-dl:latest` — see [Docker](#6-running-with-docker-zero-host-dependencies) for the run command and required token/host settings.
- **From source:** `git clone https://github.com/RemLover-Dev/Rem-Dl.git && cd Rem-Dl && pip install -r requirements.txt && python Rems_Dl.py`

## Screenshots

| Gallery | Viewer |
|---|---|
| ![Gallery grid](docs/screenshots/gallery.png) | ![Image viewer](docs/screenshots/viewer.png) |
| ![Viewer toolbar and tags](docs/screenshots/viewer-tags.png) | ![Gallery selection and context menu](docs/screenshots/gallery-selection.png) |
| ![Download queue](docs/screenshots/downloader.png) | ![Settings](docs/screenshots/settings.png) |
| ![Home tab](docs/screenshots/main.png) | ![Customize tab](docs/screenshots/customize.png) |
| ![Download history](docs/screenshots/history.png) | |

## Features

### Sources and downloading
- **17 built-in sources** — Danbooru, Gelbooru, Rule34, Safebooru, Sankaku, Gsbooru, Konachan, Yande.re, e-shuushuu, AnimePictures, Zerochan, Pixiv, X (Twitter), Nekos.best, Nekos.life, NekosAPI and Nekosia
- **Multi-threaded async engine** — parallel downloads through a shared queue with visual progress bars, per-file logs and clear completion states
- **AND/OR tag search** — comma-separated AND tags, `|` OR queries, tag exclusions and saved search history
- **Format and rating filters** — images, videos (`.mp4`/`.webm`), GIFs, and a dedicated **GIFs only** mode for Rule34; rating filters and rating-based subfolders per site
- **Retry and anti-ban engine** — configurable retries, anti-ban pauses, request rate limit, HTTP 429 handling and request backoff
- **Proxy support** — enable/disable proxy and set its URL in the UI (v2rayN, Clash and other HTTP proxies; SOCKS depends on the worker transport)
- **TLS verification toggle** for networks with intercepting proxies
- **Pixiv ugoira → GIF** conversion, **X (Twitter)** original-size photos with multi-post strip stitching, **Zerochan** gallery-dl engine with built-in `curl_cffi` fallback, **AnimePictures** Cloudflare bypass via TLS impersonation
- **Live tag autocomplete** — bundled offline tag databases (Danbooru, Konachan, Yande.re, Sankaku, Gsbooru, e-shuushuu, NekosAPI, Nekosia, etc.) with a keyboard-navigable custom dropdown

### Duplicate detection
- **Cross-site duplicate-proof downloads** — perceptual hash + source hash, so the same image from two sites is downloaded once
- **Keep the larger copy** — when duplicates differ in size the bigger file survives and the duplicate's tags are merged into it
- **Toggleable** in Settings; dedup records stay in sync when gallery images are deleted

### Gallery and viewer
- **Searchable local gallery** — booru-style search (`kafka, honkai`, `"exact tag"`, `-exclude`), source filters with per-site counts, newest/oldest sorting
- **Tag, artist, character and copyright extraction** — stored per image and shown as category-colored tag pills
- **Full-screen viewer** — pan/zoom (mouse wheel and +/−), keyboard navigation, GIF/animated playback, focus ("clean") mode, save to disk, delete-and-advance, and an auto-hiding metadata capsule
- **Gwenview-grade image display** — linear-light Lanczos3 downscaling on the GPU (CPU fallback included), Mitchell upscale below 400%, exact unfiltered 1:1, nearest-neighbour at 400%+, deep-zoom crop rendering past the raster cap, tiled rendering for images over 64 MP, alpha checkerboard, and animated GIF/APNG/WebP/AVIF/JXL playback. Shortcuts: `1` actual size, `W` fit width, `0` fit window
- **Wide-gamut, HDR and deep-bit-depth pipeline** — wide-gamut sources are converted to Display-P3 (profile embedded) instead of being flattened to sRGB, >8-bit sources keep their depth in 16-bit display copies, and HDR stills (Ultra HDR gain-map JPEG, PNG cICP, AVIF/JXL/TIFF PQ/HLG) are served untouched so highlights above SDR white survive into a Display-P3 float16 canvas with extended tone mapping where the browser and monitor support it. On SDR displays the browser tone-maps; engines without P3 canvas (e.g. WebKitGTK) keep the plain sRGB path. Final 8-bit quantization is dithered so gradients don't band, pure black stays pure black (OLED/QD-OLED friendly), and idle viewer chrome dims against burn-in. How much of this reaches your eyes still depends on your browser, OS compositor and monitor — the app never limits gamut or bit depth itself
- **Rating blur** — blur Safe/Sensitive/Questionable/Explicit thumbnails in gallery and logs, reveal on hover; rating filters **fail closed** — unknown or missing ratings never download or notify as safe
- **Multi-select mode** — drag-paint selection, Ctrl+A, bulk copy (files, hashes, tags), bulk favourite and bulk delete
- **Right-click context menu** — copy image, file, hash, tags or dimensions; favourite; delete; search tags by exact match or substring; copy/favourite/search individual tags
- **Responsive grid** — adaptive tile sizing for 1080p, 1440p/2K and 4K displays
- **Favourites** — heart individual images or tags; favourite tags appear on the Main tab for one-click site search

### History, planning and notifications
- **Search history** — every search recorded with site badge, jump-to-site button, search, sort and paging
- **Downloaded images archive (History)** — per-image cards with source site, tags and artists; server-side search and paging for large collections
- **Planning list** — stage searches before running them; add manually, bulk import, remove duplicates, clear completed/all, filter by source or status
- **Watchers** — new posts for a tag on 12 sites (including Pixiv), Pixiv follow notifications and an X account watcher; baseline on creation, resumable scans and a "Check now" button
- **Single Notifications feed** — newest-first mix of all watcher sources with unread counter and clear button

### Settings and customization
- **Credential management** — Danbooru, Gelbooru, Gsbooru, Konachan, Rule34, Sankaku, Zerochan, Pixiv (refresh token / cookie with built-in OAuth helper), and X (cookie file import); secrets are masked when read back
- **Per-site permanent tag excludes** — tags automatically excluded from every search on that site
- **Download parameters** — API timeout, retry wait, anti-ban pause, download retries and request limit
- **JPEG XL (JXL)** — automatic post-download `.jxl` conversion plus **JXL Lab**: convert a single image or a folder (lossless reversible JPEG, lossless normalized pixels, or smaller lossy), choose quality and effort, include subfolders, and **restore** files to their previous format; embedded tags are preserved and verified
- **Appearance** — dark, light or system-auto themes; Frost material with debanding; custom color palette (text, accents, tabs, start/stop buttons); pink danger buttons with hover-only symmetric glow; per-tab wallpapers for dark and light modes; a filter box in the sidebar to jump straight to a source; lightweight (default) vs full visual effects. The gallery grid fits its panel exactly and never scrolls inside itself
- **Viewer controls** — fullscreen keybind, zoom speed, optional post-downscale sharpening (off by default, never at 1:1), and an HDR display toggle (auto/on by default; applies on next app load)
- **Progress and status** — per-tab progress bars, conversion progress gauge, ready/error states, unsaved-changes indicator and `Ctrl+S` to save settings
- **Video previews** — hover video previews and video thumbnails when FFmpeg is installed
- **Desktop integration** — native folder picker, cross-platform clipboard (images and file lists), custom icon, and a Linux `.desktop` installer

### Security and deployment
- **Headless / Docker mode** — long-running server that persists across browser tab closures; requires an access token (even on loopback) and an explicit host allowlist for non-loopback binding
- **URL subpath support** — `REMS_BASE_PATH` for reverse-proxy deployments
- **Local-first** — backend binds to `127.0.0.1` by default, settings stored locally, no telemetry, and SSRF-hardened notification thumbnails
- **Hardened by audit** — strict CSP with zero inline handlers, per-login sessions (every new login invalidates previous ones), credential redaction in logs, sandboxed decoding of untrusted media, path-containment on every file operation, and local extensions quarantined behind integrity verification (panel hidden unless `REMS_ALLOW_LOCAL_EXT=1`)
- **Fast parsing** — orjson fast path for worker/gallery/API JSON (stdlib fallback if orjson is missing), pooled connections and sliced HTML/XML parsing for tag fan-out; run `pip install -r requirements.txt` after updating to pick up orjson
- **Light by default** — lightweight effects mode out of the box, WebSocket transport with polling fallback, cached static assets, and compressed wallpapers

### Gallery search syntax

The Gallery tab search box understands:

| You type | Meaning |
|---|---|
| `kafka, honkai` | Both tags required (comma separates tags) |
| `kafka (arknights)` | One multi-word tag — spaces belong to the tag, no underscores needed |
| `hoshimachi_suisei` | Underscores still work (treated the same as spaces) |
| `"bra"` or `'bra'` | Exact tag only — finds `bra` but **not** `braid` |
| `-kafka` | Exclude every image tagged `kafka` |
| `-"bra"` | Exclude images whose tag is exactly `bra` |

Without quotes, a term matches anywhere inside a tag (substring), so `bra` also
finds `braid` and `long_bra`. Mix freely: `kafka, "braid", -ai_generated`.

---

## Supported sources

| Platform | Tags | NSFW | Notes |
|----------|------|------|-------|
| **Rule34** | Full search with AND/OR, exclusions, sorting, video support | Yes | Requires API key for best results |
| **Safebooru** | Standard tag search, video support, artist extraction | No | May require proxy (Cloudflare) |
| **Gelbooru** | Full search, format exclusions, video/GIF support, artist extraction | Yes | Danbooru-style rating system (Safe/Sensitive/Questionable/NSFW) |
| **Danbooru** | Full tag search, rating filter, artist extraction, offline tag DB, video/image separation | Yes | Sorts into Safe/Sensitive/Questionable/NSFW folders, separates videos |
| **Zerochan** | Tag search with live suggestions | No | Account session via `gallery-dl` when credentials are set (sees account-only posts), categorized artist/character/copyright tags, built-in fallback; watcher logs in too |
| **Nekos.best** | Category-based (PNG / GIF) | No | Multiple format support |
| **Nekos.life** | Category-based with type indicators (GIF/Static/Mixed) | Yes | Animated neko, hug, pat, cuddle, and more |
| **Yande.re** | Full tag search, rating filter, artist extraction, local tag DB | Yes | Moebooru API, images only |
| **Konachan** | Full tag search, rating filter, artist extraction, local tag DB, video/GIF format filtering | Yes | Moebooru API, sorts into Safe/Questionable/NSFW folders |
| **Sankaku** | Full tag search, rating filter, artist extraction, offline tag DB | Yes | Login via Settings unlocks higher limits |
| **Gsbooru** | Full search, rating filter, tag caching, categorized tags | Yes | Gelbooru-compatible API, fast offline autocomplete |
| **AnimePictures** | Tag search with TLS impersonation (`curl_cffi`) | Mixed | Bypasses Cloudflare 403 blocks |
| **e-shuushuu** | Tag search with local tag DB | Mixed | Fast offline autocomplete |
| **NekosAPI** | Tag search with rating filter, local tag DB | Mixed | Rating folders |
| **Nekosia** | Tag search with rating filter, local tag DB | Mixed | Rating subdirectories |
| **Pixiv** | Tag search, ugoira-to-GIF conversion | Mixed | Requires Pixiv refresh token in Settings |
| **X (Twitter)** | Original-size photos from a profile | Mixed | Accepts `@handle` or a profile URL; uses your imported cookies and stitches multi-post strips |

Not supported: e621, Nozomi.la, Szurubooru, Philomena, Shimmie2 and Pinterest.

---

## Downloads

Automated GitHub Actions workflows build and test every release for Windows and Linux with standardized filenames:

| Platform | Format | File Name | Description |
|----------|--------|-----------|-------------|
| **Windows (x64)** | **Installer** | `Rems-Dl-Windows-x64-Setup.exe` | **Recommended:** Complete installer with Desktop/Start Menu shortcuts, custom icon, and **automatic Microsoft Visual C++ Redistributable detection & installation**. |
| **Windows (x64)** | **Portable** | `Rems-Dl-Windows-x64-Portable.zip` | Standalone portable folder. Extract and double-click `Rems_Dl.exe`. |
| **Linux (x86_64)** | **Tarball** | `Rems-Dl-Linux-x86_64.tar.gz` | Standalone Linux application with desktop integration files. |

Download them from the [Releases](../../releases) page.

---

## Windows

### Option 1: Windows Installer (Recommended)
1. Download **`Rems-Dl-Windows-x64-Setup.exe`** from [Releases](../../releases).
2. Run the installer.
3. The installer automatically detects if your system has the required **Microsoft Visual C++ 2015-2022 Redistributable (x64)** installed. If missing, it will install it for you silently to prevent any missing C++ runtime DLL errors.
4. Shortcuts with the custom Rems Dl icon will be created on your Desktop and Start Menu.
5. The application will use its custom icon in the Windows taskbar rather than the default Python icon.

### Option 2: Portable Zip
1. Download **`Rems-Dl-Windows-x64-Portable.zip`**.
2. Extract the archive anywhere on your PC.
3. If you encounter any missing C++ runtime errors (e.g. `VCRUNTIME140.dll`), run the included **`vc_redist.x64.exe`** installer.
4. Microsoft Edge WebView2 runtime (pre-installed on Windows 10/11) is used for the glassmorphism UI. If missing, Rems Dl will notify you and open in your default browser.
5. Run `Rems_Dl.exe`.

---

## Linux, headless and Docker

Rems Dl runs on Linux as either a **native desktop application** (via WebKitGTK), a **headless web server** in your favorite browser, or inside **Docker**.

### 1. System Requirements for Native Linux Desktop GUI
If you want to run the native desktop window rather than the browser UI, ensure WebKitGTK, PyGObject, and desktop helper utilities are installed:

- **Debian / Ubuntu / Linux Mint / Pop!_OS:**
  ```bash
  sudo apt update
  sudo apt install -y python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.1 xclip zenity
  ```
  *(On older Ubuntu 20.04/Debian 11 releases, use `gir1.2-webkit2-4.0` instead. On Wayland, you can use `wl-clipboard` instead of `xclip`).*

- **Arch Linux / Manjaro:**
  ```bash
  sudo pacman -S python-gobject webkit2gtk-4.1 gtk3 xclip zenity
  ```

- **Fedora / RHEL:**
  ```bash
  sudo dnf install -y python3-gobject webkit2gtk4.1 gtk3 xclip zenity
  ```

- **Optional Video Previews:**
  Installing `ffmpeg` (`sudo apt install ffmpeg` / `pacman -S ffmpeg` / `dnf install ffmpeg`) enables audio-free hover video previews and video thumbnail extraction.

### 2. Running the Pre-Built Linux Standalone Package
1. Download **`Rems-Dl-Linux-x86_64.tar.gz`** from [Releases](../../releases).
2. Extract and launch:
   ```bash
   tar -xzf Rems-Dl-Linux-x86_64.tar.gz
   cd Rems_Dl
   ./Rems_Dl
   ```

### 3. Integrating with Linux Desktop Menu
To add Rems Dl to your application launcher with its custom icon automatically:
```bash
# Run the included installer script
./install-desktop.sh
```
The script writes a `.desktop` entry with this machine's absolute paths and copies the icon, so launch it from the folder where Rems Dl lives.

### 4. Running from Source on Linux
```bash
git clone https://github.com/RemLover-Dev/Rem-Dl.git
cd Rem-Dl
pip install -r requirements.txt
python Rems_Dl.py
```

#### Configuration (`.env`)
Copy `.env.example` to `.env` or configure options from the **Settings** tab:
```env
USE_PROXY=false
PROXY_URL=http://127.0.0.1:10808
VERIFY_TLS=true
```
TLS certificate verification is **on** by default — credentials travel on these connections. Turn it off (`VERIFY_TLS=false` or Settings) only behind an intercepting proxy whose CA you cannot install.

### 5. Automatic Fallback & Headless / Server Mode
- **Missing WebKitGTK?** No problem! If `pywebview` or WebKitGTK is not installed on your system, Rems Dl will automatically notify you and launch smoothly in your default web browser at `http://127.0.0.1:<port>`.
- **Headless Server / Remote VPS / SSH:** Run without opening a window:
  ```bash
  REMS_HEADLESS=1 PORT=5000 python Rems_Dl.py
  # or
  PORT=5000 python Rems_Dl.py --headless
  ```
  The app binds to `127.0.0.1:$PORT` by default. Set `PORT=5000` as above (or use the actual selected port) before creating the SSH tunnel:
  ```bash
  ssh -L 5000:127.0.0.1:5000 user@server
  ```
  Then open `http://127.0.0.1:5000` locally. Headless mode asks for the access token even on loopback — a same-host reverse proxy makes remote clients look local, so loopback alone cannot prove the request is yours. Closing browser tabs will **not** terminate the server.

  Direct network binding is opt-in and requires a 32+ character `REMS_ACCESS_TOKEN` plus an explicit `REMS_ALLOWED_HOSTS` allowlist. Only expose it behind a firewall/reverse proxy you control:
  ```bash
  REMS_HEADLESS=1 REMS_HOST=0.0.0.0 PORT=5000 \
    REMS_ACCESS_TOKEN='replace-with-a-random-32-plus-character-secret' \
    REMS_ALLOWED_HOSTS='rems.example.com,192.0.2.10' python Rems_Dl.py
  ```
  Behind a reverse proxy, the proxy must pass the original `Host` header (nginx: `proxy_set_header Host $host;`) — see the Docker section for a full nginx example. Do not put the access token in shell history or logs. If omitted, a generated token is saved to `database/rems_access_token` with mode `0600`; read it locally with `cat database/rems_access_token` and enter it on the login page. The value itself is never printed to service logs.

### 6. Running with Docker (Zero Host Dependencies)
Pull and run the official image:
```bash
docker pull ghcr.io/remlover-dev/rem-dl:latest
docker run -d -p 127.0.0.1:5000:5000 \
  -e REMS_HOST=0.0.0.0 \
  -e REMS_ACCESS_TOKEN="$(openssl rand -hex 32)" \
  -e REMS_ALLOWED_HOSTS=localhost,127.0.0.1 \
  -v "$(pwd)/Rems Dl:/app/Rems Dl" \
  -v "$(pwd)/database:/app/database" \
  --name rems-dl-app ghcr.io/remlover-dev/rem-dl:latest
```
The container listens internally on all interfaces, but Docker publishes it only on the host loopback address. Reach it remotely through `ssh -L 5000:127.0.0.1:5000 user@server`, then open `http://localhost:5000`. The container persists across browser-tab disconnects.

#### Public website behind a reverse proxy

Keep the loopback publish and put nginx in front; allowlist the public hostname and pass the original `Host` header:

```bash
docker run -d -p 127.0.0.1:5000:5000 \
  -e REMS_ACCESS_TOKEN="$(openssl rand -hex 32)" \
  -e REMS_ALLOWED_HOSTS=rems.example.com \
  -v "$(pwd)/Rems Dl:/app/Rems Dl" \
  -v "$(pwd)/database:/app/database" \
  --name rems-dl-app ghcr.io/remlover-dev/rem-dl:latest
```

```nginx
server {
  listen 443 ssl;
  server_name rems.example.com;
  # ssl_certificate     /etc/letsencrypt/live/rems.example.com/fullchain.pem;
  # ssl_certificate_key /etc/letsencrypt/live/rems.example.com/privkey.pem;

  location / {
    proxy_pass http://127.0.0.1:5000;
    proxy_http_version 1.1;
    proxy_set_header Host $host;              # the app allowlists this host
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header Upgrade $http_upgrade;   # socket.io websocket
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 60s;
  }
}
```

Open `https://rems.example.com` and enter the `REMS_ACCESS_TOKEN` value on the login page once. The session cookie is `HttpOnly` + `SameSite=Strict` and becomes `Secure` on HTTPS. Do not publish port 5000 on `0.0.0.0` directly, and pass the token via `--env-file` rather than the shell if you want it out of your history.

#### Serving under a URL subpath

To host the app at `https://example.com/remdl/` instead of its own domain, set `REMS_BASE_PATH=/remdl` and have nginx strip the prefix:

```nginx
location = /remdl { return 301 /remdl/; }
location /remdl/ {
  proxy_pass http://127.0.0.1:5000/;        # trailing slash strips /remdl/
  proxy_http_version 1.1;
  proxy_set_header Host $host;
  proxy_set_header X-Forwarded-Proto $scheme;
  proxy_set_header Upgrade $http_upgrade;   # socket.io websocket
  proxy_set_header Connection "upgrade";
  proxy_read_timeout 60s;
}
```

The app then prefixes every URL it hands to the browser (links, fetches, socket.io, cookies) with `/remdl`, while Flask routes stay unchanged. Leave `REMS_BASE_PATH` unset for root deployments.

---

## Project Structure

Source code only (docs, build output, downloads, and per-user data are not listed):

```
Rems Dl/
├── Rems_Dl.py              # App entry point: native desktop window + internal backend
├── Rems_Dl.spec            # PyInstaller build spec (Windows .exe / Linux binary)
├── install-desktop.sh      # Linux desktop launcher installer (writes the .desktop file)
├── Dockerfile              # Headless server image (REMS_HEADLESS=1)
├── requirements.txt        # Desktop dependencies
├── requirements.docker.txt # Server-only dependencies (no pywebview)
├── .env.example            # Example config (copy to .env)
├── .github/workflows/build.yml # Build + release automation (exe, binary, Docker)
├── docs/
│   ├── RELEASE_NOTES.md    # Release notes
│   ├── UI_CONVENTIONS.md   # UI conventions and styling guidelines
│   └── screenshots/        # README screenshots
├── core/
│   ├── shared.py           # Tag engine, gallery store, BaseDownloader async pipeline
│   ├── database.py         # JSON database manager (history, favorites, UI config)
│   ├── dedup_store.py      # Perceptual + source-hash dedup index
│   ├── color.py            # Display-P3 / deep-bit-depth display pipeline
│   ├── display_thumb.py    # Display copies + thumbnails (HDR/wide routing)
│   ├── fastjson.py         # orjson fast path with stdlib fallback
│   ├── jxl/                # JPEG XL codec, metadata, worker, and routes
│   ├── watchers/           # Tag / Pixiv / X watchers
│   └── extensions.py       # Local extension loader
├── workers/                # Source-specific download modules
├── tools/
│   ├── backfill_tags.py    # Embedded metadata / tag backfill utility
│   ├── check_environment.py # Read-only installation & dependency check
│   └── benchmarks/         # Local performance benchmarks
├── web/
│   ├── index.html          # Main UI (tabs, forms, archives, settings)
│   ├── css/                # Stylesheets (style.css, shell.css, jxl.css)
│   ├── js/                 # Frontend scripts (script.js, ux.js, jxl.js, ...)
│   ├── icons/              # SVG icons and favicons
│   ├── vendor/             # Offline web fonts and vendored assets
│   └── wallpaper/          # Per-tab dark/light backgrounds
├── test/                   # Domain-organized pytest suite
├── icon/
│   ├── icon.ico            # Windows executable icon
│   └── icon.png            # Linux launcher icon (512×512)
└── database/               # Offline tag databases for autocomplete (*_tag_names.json, ...)
```

---

## Build from source

### Windows `.exe` (one command)
```bash
pip install -r requirements.txt
pip install pyinstaller
pyinstaller Rems_Dl.spec
mkdir dist\Rems_Dl\database 2>nul & xcopy database\*_tag_names.json dist\Rems_Dl\database\ 2>nul
```
The ready-to-run build lands in `dist/Rems_Dl/Rems_Dl.exe` (onedir), with `icon/icon.ico` baked in as the executable icon. Zip the `dist/Rems_Dl` folder and share it -- no Python needed on the target PC.

> The spec bundles `web/` (UI + favicon) and `icon/`. The `database/*_tag_names.json` tag DBs are generated locally (git-ignored, absent on a fresh clone); the optional `xcopy` step copies any you have built next to the exe so offline autocomplete works immediately — without them the app rebuilds them at runtime. Your `Rems Dl/` downloads folder is created next to the exe on first run; `.env` is written when settings are saved. Zerochan runs the bundled gallery-dl (frozen builds self-dispatch it; never patched) when Zerochan credentials are set in Settings and otherwise falls back to the app's built-in `curl_cffi` engine, so source runs, Docker and frozen builds behave the same.

### Linux binary (via WSL)
PyInstaller is not cross-platform -- a Linux binary must be built **on Linux**. From Windows, use WSL:
```bash
wsl -d Ubuntu
cd /mnt/e/Rems\ Dl            # mount of this project folder (adjust the path)
pip install -r requirements.txt
pip install pyinstaller
sudo apt install python3-gi gir1.2-webkit2-4.1   # for the pywebview desktop window (optional)
pyinstaller Rems_Dl.spec --noconfirm
mkdir -p dist/Rems_Dl/database && cp database/*_tag_names.json dist/Rems_Dl/database/ 2>/dev/null || true  # optional, generated locally
```
The Linux build lands in `dist/Rems_Dl/Rems_Dl` (no `.exe` extension). Notes:
- Build **inside WSL**, never on Windows, when the target is Linux.
- On a headless server, skip `pywebview` -- run with `REMS_HEADLESS=1` (or `--headless`). The default bind is loopback; use SSH forwarding for remote access. A non-loopback `REMS_HOST` requires `REMS_ACCESS_TOKEN` and `REMS_ALLOWED_HOSTS`.
- For servers/containers, the Docker image (see above) is usually simpler than a binary.

> You don't need to build by hand for every release: pushing a `v*` tag runs [`.github/workflows/build.yml`](.github/workflows/build.yml), which builds the Windows `.exe`, the Linux binary, and the Docker image, then attaches the archives to the GitHub Release and pushes the image to GHCR.

---

## FAQ

**Is Rem-Dl free?**
Yes. Rem-Dl is open source under the MIT License. `workers/pixiv.py` is GPL-2.0 (adapted from gallery-dl), and `rule34Py` is GPL-3.0; the notices are in [LICENSE](LICENSE).

**Does Rem-Dl work on macOS?**
It can run from source on macOS, but prebuilt releases target Windows and Linux only. There is no macOS installer or tested build.

**Is there a mobile app?**
No. Rem-Dl is a desktop application and headless server.

**Which sites are supported?**
Danbooru, Gelbooru, Rule34, Safebooru, Sankaku, Gsbooru, Konachan, Yande.re, e-shuushuu, AnimePictures, Zerochan, Pixiv, X (Twitter), Nekos.best, Nekos.life, NekosAPI and Nekosia. e621, Nozomi.la, Szurubooru, Philomena, Shimmie2 and Pinterest are not supported.

**Does Rem-Dl delete duplicates or my files?**
It *skips* duplicates it can detect through dedup. It does not delete your existing files; it only deletes images you explicitly remove in the gallery. When two copies of the same picture are downloaded, the smaller copy is removed and the larger one is kept.

**Where are downloads and data saved?**
Downloads go to the Master Folder you pick on the Main tab. Settings, history, favourites, tag databases and dedup data live in `database/` next to the app.

**Why does a source return no results?**
Common causes: rate limiting (wait or lower the amount), Cloudflare blocks (enable a proxy), missing credentials (Rule34 API key, Sankaku/Zerochan/Pixiv login, X account), or a site-side API change. Check the tab console for the specific HTTP error.

**Why do I need an access token in headless/Docker mode?**
Because headless mode can be reached through a reverse proxy on the same host, loopback alone is not proof the request is yours. If you don't set `REMS_ACCESS_TOKEN`, a token is generated at `database/rems_access_token` (mode `0600`); read it with `cat database/rems_access_token`.

**Is it safe to expose Rem-Dl to the internet?**
Only deliberately, behind a reverse proxy and firewall you control, with a 32+ character `REMS_ACCESS_TOKEN` and `REMS_ALLOWED_HOSTS` set. The proxy must forward the original `Host` header.

**Windows says `VCRUNTIME140.dll` is missing.**
Install the Microsoft Visual C++ 2015-2022 Redistributable (x64). The installer does this automatically; the portable zip includes `vc_redist.x64.exe`.

**The desktop window doesn't open on Linux.**
Install WebKitGTK and PyGObject (see the Linux section). If they are absent, Rem-Dl falls back to opening in your default browser at `http://127.0.0.1:<port>`.

**Does the viewer support wide-gamut and HDR images?**
Yes, end to end: wide-gamut sources become Display-P3 display copies, HDR stills (gain-map JPEG, PQ/HLG AVIF/JXL/PNG/TIFF) are served untouched, and the viewer canvas runs Display-P3 float16 with extended tone mapping when your browser and monitor support it. On an SDR display the browser tone-maps HDR down; on engines without P3 canvas the viewer falls back to sRGB. The final step is always your OS compositor and monitor — the app itself does not limit gamut or bit depth. Toggle it in Settings → HDR display.

**What is JPEG XL conversion?**
An optional setting that re-encodes downloaded images to `.jxl` to save disk space. It is off by default, and JXL Lab can convert or restore images manually with lossless or lossy options.

**Does Rem-Dl send telemetry?**
No. Everything runs locally and nothing is sent anywhere except to the sites you download from.

**How do I report a bug or contribute?**
Open an issue or pull request on [GitHub](https://github.com/RemLover-Dev/Rem-Dl). UI changes should follow `docs/UI_CONVENTIONS.md`.

---

## Disclaimer

This software is provided for **educational and archiving purposes only**. Some supported APIs index NSFW content -- users must be of legal age in their jurisdiction. Please respect API rate limits and do not aggressively spam requests.

---

## License

[MIT License](LICENSE) for our own code, with third-party notices in the same file: `workers/pixiv.py` is GPL-2.0-only (adapted from gallery-dl, bundled as a dependency and run out-of-process), and the `rule34Py` dependency is GPL-3.0-only. See [LICENSE](LICENSE) for details.
