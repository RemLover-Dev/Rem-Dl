<div align="center">

# Rem-Dl

**Free, open-source desktop downloader and gallery for booru sites and
anime image boards — bulk download from 17 sources, cross-site duplicate
detection, and a searchable local gallery with a wide-gamut/HDR viewer.**

[![License: GPL-3.0](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10+-yellow.svg)](https://python.org)
[![Version](https://img.shields.io/badge/Version-6.0.0-ff9ff3.svg)](CHANGELOG.md)
[![Platforms](https://img.shields.io/badge/Platforms-Windows%20%7C%20Linux-4dabf7.svg)](#install)

[English](README.md) | [فارسی](README_fa.md)

</div>

Rem-Dl (Rems Dl) bulk-downloads images, GIFs and videos from **17 booru
and anime image sites** into a local folder, then indexes everything
into a **searchable gallery**. It is a native desktop app (pywebview):
the backend listens only on `127.0.0.1` with an ephemeral port, so
nothing is exposed to your network. Headless and Docker modes cover
servers.

Per-site queues handle each API's quirks, with retry/rate-limit
handling, duplicate detection across sites, offline tag autocomplete,
and a local tag database you can search without hitting the sites
again.

## Contents

- [Quick start](#quick-start) · [Screenshots](#screenshots)
- [Features](#features) · [Viewer, color and HDR](#viewer-color-and-hdr)
- [Gallery search syntax](#gallery-search-syntax) · [Supported sources](#supported-sources)
- [Install](#install) · [Settings](#settings) · [Security](#security)
- [Project structure](#project-structure) · [Build from source](#build-from-source)
- [FAQ](#faq) · [License](#license)

## Quick start

- **Windows:** download the installer from [Releases](../../releases) and run it.
- **Linux:** download the tarball from [Releases](../../releases), extract, then `cd Rems_Dl && ./Rems_Dl`.
- **Docker:** `docker pull ghcr.io/remlover-dev/rem-dl:latest` — see [Docker](#running-with-docker-zero-host-dependencies) for the run command and required token/host settings.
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

### Downloading

- **17 built-in sources** — see [Supported sources](#supported-sources).
- **Multi-threaded async engine** — parallel downloads through a shared queue, per-file logs, clear completion states.
- **Tag search** — comma-separated AND tags, `|` OR queries, tag exclusions, saved search history, live tag autocomplete from bundled offline databases.
- **Format and rating filters** — images, videos (`.mp4`/`.webm`), GIFs, a dedicated GIFs-only mode for Rule34; rating filters and rating-based subfolders. Rating filters **fail closed**: unknown or missing ratings never download or notify as safe.
- **Retry and anti-ban engine** — configurable retries, anti-ban pauses, request rate limit, HTTP 429 handling and backoff.
- **Proxy and TLS controls** — proxy URL in the UI (v2rayN, Clash and other HTTP proxies; SOCKS depends on the worker transport); TLS verification on by default, toggleable for intercepting proxies.
- **Site specifics** — Pixiv ugoira → GIF, X original-size photos with multi-post strip stitching, Zerochan gallery-dl engine with `curl_cffi` fallback and account session, AnimePictures Cloudflare bypass via TLS impersonation.

### Duplicate detection

- **Cross-site duplicate-proof downloads** — perceptual hash + source hash: the same image from two sites downloads once.
- **Keep the larger copy** — when duplicates differ in size the bigger file survives and the duplicate's tags merge into it.
- Toggleable in Settings; dedup records stay in sync when gallery images are deleted.

### Gallery

- **Searchable local gallery** — booru-style search (`kafka, honkai`, `"exact tag"`, `-exclude`), source/rating filters, newest/oldest sorting. See [search syntax](#gallery-search-syntax).
- **Metadata pills** — tag, artist, character and copyright extraction, shown as category-colored pills.
- **Rating blur** — blur Safe/Sensitive/Questionable/Explicit thumbnails in gallery and logs, reveal on hover.
- **Multi-select** — drag-paint selection, Ctrl+A, bulk copy (files, hashes, tags), bulk favourite, bulk delete.
- **Right-click menu** — copy image/file/hash/tags/dimensions, favourite, delete, search by tag.
- **Responsive grid** — adaptive tile sizing for 1080p, 1440p/2K and 4K; the grid fits its panel exactly and never scrolls inside itself.
- **Favourites** — heart images or tags; favourite tags appear on the Main tab for one-click search.

### History, planning and watchers

- **Search history** and a **downloaded-images archive**, both server-side searched and paged.
- **Planning list** — stage searches before running them; bulk import, dedup, clear completed/all.
- **Watchers** — new posts for a tag on 12 sites (including Pixiv), Pixiv follow notifications and an X account watcher, in one Notifications feed; baseline on creation, resumable scans.

## Optional engines and library features

- **Optional native engines** (`pip install -r requirements-optional.txt`):
  pyvips/libvips streaming thumbnails + display copies when present
  (Windows: libvips binaries on PATH; Linux: `libvips42`; macOS:
  `brew install vips`), and imagecodecs native-depth decode for
  Ultra HDR (libultrahdr bundled in the wheel — no separate native
  dep), EXR, HEIF/HEIC. Absence is graceful: ffmpeg/Pillow paths
  remain. License notices in `THIRD_PARTY_NOTICES.md` / `NOTICE.md`.
- **Library:** tag siblings/parents expand searches, `system:`
  predicates (`system:duplicate`, `system:filesize>2mb`,
  `system:width>1920`, `system:rating=explicit`, `system:favourite`),
  perceptual-hash duplicate review in Settings, saved-search
  subscriptions (tag watchers), per-source import tag filters,
  Grabber-style filename templates (`%artist% %character% %md5%
  %ext%` …), blacklist hide/mark, settings/favourites backup.
- **Viewer touches:** rendering-intent setting, histogram + pixel
  picker (`H`), animated frame stepping (`,`/`.`), neighbor
  preloading, WebGPU rgba16float Display-P3 extended probe with
  float16-2D/WebGL2 fallback, placeholder hashes on gallery cards,
  chunked card mounting, jSquash WASM fallback only where the
  browser lacks JXL/AVIF (vendor modules under `web/vendor/jsquash/`).

## Viewer, color and HDR

- **Full-screen viewer** — pan/zoom (wheel and +/−), keyboard navigation, GIF/animated playback, focus ("clean") mode, save to disk, delete-and-advance, auto-hiding metadata capsule. Shortcuts: `1` actual size, `W` fit width, `0` fit window.
- **Gwenview-grade display** — linear-light Lanczos3 downscaling on the GPU (CPU fallback included), Mitchell upscale below 400%, exact unfiltered 1:1, nearest-neighbour at 400%+, deep-zoom crop rendering, tiled rendering for images over 64 MP, alpha checkerboard, animated GIF/APNG/WebP/AVIF/JXL playback.
- **Wide gamut, deep bit depth, HDR — no truncation anywhere in the app.** Browsers decode 16-bit images down to 8 bits inside `<img>` and tone-map HDR there, so deep/wide/HDR stills bypass browser decode entirely: the server decodes them in a sandbox child at float precision (zscale for known color spaces, float ICC conversion for arbitrary profiles, gain-map reconstruction for Ultra HDR) and ships Display-P3 float16 pixels straight into the viewer's float16 canvas. Wide-gamut sources are never flattened to sRGB, >8-bit sources keep their depth, and HDR highlights (Ultra HDR gain-map JPEG, PNG cICP, AVIF/JXL/TIFF PQ/HLG) stay above SDR white with extended tone mapping. Plain sRGB 8-bit images keep the ordinary path, pixel-identical.
- **Honest limits** — the app never limits gamut or bit depth itself; what remains is physical. HDR headroom depends on your OS compositor and monitor (Settings → HDR display shows whether extended HDR was granted; on SDR the display tone-maps). Engines without a Display-P3 canvas (e.g. WebKitGTK) fall back to sRGB. Full-size float buffers cap at 64 MP; larger images get a float fit view and tiled deep zoom.
- **OLED/QD-OLED care** — true-black letterbox, near-black steps preserved, final 8-bit quantization dithered without ever lifting pure black, idle viewer chrome dims against burn-in.
- **Viewer controls** — fullscreen keybind, zoom speed, optional post-downscale sharpening (off by default, never at 1:1), HDR toggle (auto/on by default; applies on next app load).

## Gallery search syntax

| You type | Meaning |
|---|---|
| `kafka, honkai` | Both tags required (comma separates tags) |
| `kafka (arknights)` | One multi-word tag — spaces belong to the tag, no underscores needed |
| `hoshimachi_suisei` | Underscores still work (treated the same as spaces) |
| `"bra"` or `'bra'` | Exact tag only — finds `bra` but **not** `braid` |
| `-kafka` | Exclude every image tagged `kafka` |
| `-"bra"` | Exclude images whose tag is exactly `bra` |

Without quotes, a term matches anywhere inside a tag (substring), so
`bra` also finds `braid` and `long_bra`. Mix freely:
`kafka, "braid", -ai_generated`.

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

Not supported: e621, Nozomi.la, Szurubooru, Philomena, Shimmie2 and Pinterest.

## Install

Automated GitHub Actions workflows build and test every release for
Windows and Linux:

| Platform | Format | File Name | Description |
|----------|--------|-----------|-------------|
| **Windows (x64)** | **Installer** | `Rems-Dl-Windows-x64-Setup.exe` | **Recommended:** Complete installer with Desktop/Start Menu shortcuts, custom icon, and **automatic Microsoft Visual C++ Redistributable detection & installation**. |
| **Windows (x64)** | **Portable** | `Rems-Dl-Windows-x64-Portable.zip` | Standalone portable folder. Extract and double-click `Rems_Dl.exe`. |
| **Linux (x86_64)** | **Tarball** | `Rems-Dl-Linux-x86_64.tar.gz` | Standalone Linux application with desktop integration files. |

Download them from the [Releases](../../releases) page.

### Windows

**Installer (recommended):** download `Rems-Dl-Windows-x64-Setup.exe`
from [Releases](../../releases) and run it. It detects and silently
installs the Microsoft Visual C++ 2015-2022 Redistributable (x64) if
missing, and creates Desktop/Start Menu shortcuts with the app icon.

**Portable:** download `Rems-Dl-Windows-x64-Portable.zip`, extract
anywhere, run `Rems_Dl.exe`. If `VCRUNTIME140.dll` is missing, run the
included `vc_redist.x64.exe`. The UI uses Microsoft Edge WebView2
(pre-installed on Windows 10/11); without it, Rem-Dl opens in your
default browser.

### Linux

Rems Dl runs on Linux as either a **native desktop application** (via WebKitGTK), a **headless web server** in your favorite browser, or inside **Docker**.

### System Requirements for Native Linux Desktop GUI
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

### Running the Pre-Built Linux Standalone Package
1. Download **`Rems-Dl-Linux-x86_64.tar.gz`** from [Releases](../../releases).
2. Extract and launch:
   ```bash
   tar -xzf Rems-Dl-Linux-x86_64.tar.gz
   cd Rems_Dl
   ./Rems_Dl
   ```

### Integrating with Linux Desktop Menu
To add Rems Dl to your application launcher with its custom icon automatically:
```bash
# Run the included installer script
./install-desktop.sh
```
The script writes a `.desktop` entry with this machine's absolute paths and copies the icon, so launch it from the folder where Rems Dl lives.

### Running from Source on Linux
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

### Automatic Fallback & Headless / Server Mode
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

### Running with Docker (Zero Host Dependencies)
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

## Settings

- **Credentials** — Danbooru, Gelbooru, Gsbooru, Konachan, Rule34, Sankaku, Zerochan, Pixiv (refresh token / cookie with built-in OAuth helper), X (cookie file import); secrets are masked when read back.
- **Per-site permanent tag excludes**, applied automatically to every search on that site.
- **Download parameters** — API timeout, retry wait, anti-ban pause, download retries, request limit.
- **JPEG XL** — automatic post-download `.jxl` conversion plus **JXL Lab**: convert a single image or folder (lossless reversible JPEG, lossless normalized pixels, or smaller lossy), quality/effort controls, subfolders, and restore to the previous format; embedded tags preserved and verified.
- **Appearance** — dark/light/system themes; Frost material with debanding; custom palette (text, accents, tabs, start/stop buttons) and data-only JSON theme packs with derived states and per-variant assignment; trust-by-hash plugins (codec/command/external-tool, out-of-process, localhost token API — see `docs/theme-plugin-protocol.md`); pink danger buttons with hover-only symmetric glow; per-tab wallpapers; lightweight (default) vs full visual effects.
- **Progress and status** — per-tab progress bars, conversion progress gauge, ready/error states, unsaved-changes indicator, `Ctrl+S` to save settings.
- **Video previews** — hover previews and video thumbnails when FFmpeg is installed.
- **Desktop integration** — native folder picker, cross-platform clipboard (images and file lists), custom icon, Linux `.desktop` installer.

## Security

- **Local-first** — backend binds `127.0.0.1` by default, settings stored locally, no telemetry, SSRF-hardened notification thumbnails.
- **Headless / Docker** — requires an access token (even on loopback) and an explicit host allowlist for non-loopback binding; `REMS_BASE_PATH` supports reverse-proxy subpaths.
- **Hardened by audit** — strict CSP with zero inline handlers, per-login sessions (every new login invalidates previous ones), credential redaction in logs, sandboxed decoding of untrusted media, path containment on every file operation, local extensions quarantined behind integrity verification (panel hidden unless `REMS_ALLOW_LOCAL_EXT=1`).
- **Fast parsing** — orjson fast path for worker/gallery/API JSON (stdlib fallback), pooled connections, sliced HTML/XML parsing; run `pip install -r requirements.txt` after updating to pick up orjson.

## Project structure

Source code only (docs, build output, downloads and per-user data are
not listed):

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
│   ├── color.py            # Float color pipeline: ICC/gain-map/PQ/HLG -> Display-P3
│   ├── display_thumb.py    # Display copies, thumbnails, float pixel buffers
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
│   ├── css/                # Stylesheets (style.css, shell.css, jxl.css, themes.css)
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
Yes. Rem-Dl is open source under the GPL-3.0 License. `workers/pixiv.py` is GPL-2.0-or-later (adapted from gallery-dl), and `rule34Py` is GPL-3.0; see [LICENSE](LICENSE), [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md), and [NOTICE.md](NOTICE.md).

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
Yes, end to end. Deep-bit-depth, wide-gamut and HDR stills are decoded on
the server at float precision and shipped to the viewer as Display-P3
float16 pixels, so the browser's 8-bit `<img>` decode never truncates
them and HDR highlights stay above SDR white into an extended-tone-mapping
canvas. Plain sRGB 8-bit images keep the ordinary path. The remaining
limit is physical: how much HDR headroom you actually see depends on
your OS compositor and monitor (Settings shows whether extended HDR was
granted), and engines without a Display-P3 canvas (e.g. WebKitGTK) fall
back to sRGB. Toggle in Settings → HDR display.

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

[GPL-3.0 License](LICENSE) (GPL-3.0-only) for our own code. `workers/pixiv.py` is GPL-2.0-or-later (adapted from gallery-dl, which is bundled as a dependency and run out-of-process), and the `rule34Py` dependency is GPL-3.0-only. The complete third-party inventory is in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md), with the attribution record in [NOTICE.md](NOTICE.md); all three files ship with the application.
