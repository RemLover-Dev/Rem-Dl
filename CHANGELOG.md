# Changelog

All notable changes to Rems Dl will be documented in this file.

---

## [Unreleased] — tests branch, 2026-12-30/31

Everything below landed on the `tests` branch (PR #13) after 6.0.0 and
ships with the next release.

### Added
- **Full-gallery filmstrip + faster image opening (2026-12-31):** the viewer filmstrip spans the whole filtered gallery, not just the current page — a sparse full-total list fills from 400-item metadata ranges as it scrolls (`warm=0`, so metadata reads queue no thumbnail generation), clicking a cell on another page loads that page under the viewer, and cells reuse the gallery's own default-bucket thumbnails instead of generating a filmstrip-only size bucket. Image opening benchmarked against Gwenview's decode-original-downsampled model (4000x3000 JPEG, headless Chromium): cold display-copy generation ~450ms vs direct original decode ~220ms, so JPEG/WebP/AVIF now open from the original (PNG/JXL keep the display copy), and the animated sniff, deep/HDR pixel probe, and first-paint decode race in parallel instead of serializing before any image byte was requested; hover and neighbor preloads warm the same stage URL the open uses. Median cold open in the benchmark gallery: 605ms -> 220ms.
- **Theme pack freedom (2026-12-31):** any pack can be removed (built-ins hide via a restorable removed list, in-use slots fall back to the default look, Restore all brings them back); packs are no longer locked to their variant — D assigns a pack to dark, L to light, either way; "Save current theme as pack" captures the on-screen colors (never background/wallpaper images) as a pack you can Export as JSON and friends can Import.
- **ImageGlass adoption (2026-12-31, GPL-3.0 port):** thumbnail/display caches evict by last access (a daily-viewed thumb no longer loses to a never-opened newer one); batch convert/copy/move and edit export save through staged files with a three-strategy promote (scanner-held destinations retry instead of failing, destinations never exist partial, move unlinks only after the copy is complete); optional-engine decode runs through a codec registry where "not my format" declines to the next codec and genuine corruption is recorded instead of looking identical; HDR stills on SDR displays tone-map with real BT.2408/Reinhard/ACES curves anchored to the declared peak (Ctrl+K `tonemap` cycles, `off` restores clipping) instead of a CSS filter over clipped highlights; the library folder is watched live (external adds/removes/edits/renames invalidate caches and trigger one coalesced rescan; `REMS_FOLDER_WATCH_SECONDS`, 0 disables); motion/live photos are detected (Google XMP + Samsung markers) with embedded-MP4 extraction (`/api/gallery/motion_photo`); print-to-PDF with full/grid/contact-sheet/fixed-size layouts, captions and auto-orientation (`/api/gallery/print_pdf`); slideshow pause freezes the countdown with its remaining time and holds a wake lock; lossless PNG/WebP compression replaces in place only when strictly smaller and pixel-identical (`/api/gallery/lossless`, JPEG declines honestly — no jpegtran). Attribution in NOTICE.md.
- **Image adjustments + Paint tools + batch chains (2026-12-31, nomacs port):** the editor (E in the viewer) gains brightness/contrast/hue/saturation/gamma sliders with live canvas preview plus auto-adjust/grayscale/invert, all applied server-side with the exact nomacs manipulator math (HSV hue/saturation/brightness, exposure/offset/gamma soft-clip LUT, histogram auto-adjust, normalize, threshold, blur, unsharp, flip) on a non-destructive save-as copy; annotation gains filled-rect and blur-region (redaction) tools and a filled arrowhead. Batch profiles can now carry a manipulator chain (new JPEG+auto-adjust, JPEG+normalize, PNG grayscale, WebP+sharpen profiles; custom adjust specs via the API), named per file in the dry-run log — still convert/copy/move only, no rename, no resize, never overwriting.
- **Gwenview viewer policies (2026-12-31):** zoom persistence actually works (Autofit / Keep zoom+position at the same magnification / Remember per image — the setting was saved but never consumed, and its dropdown never showed the saved value); slideshow actually advances (it called an undefined `viewerNext`), restarts its interval on manual navigation, waits for videos to end, stops at the last image and on viewer close; neighbor preloads run direction-of-travel first with stale pending preloads cancelled and two-ahead warming in the full UI; filmstrip thumbnails request their render size bucket (128/256/512) instead of always 256, and concurrent thumbnail generation coalesces on one decode; settings save-all attempts every section and names the failures instead of stopping at the first; exact 1:1 zoom works for tiny images.
- **Theme packs + plugin protocol (2026-12-31):** data-only JSON theme packs (base colors, derived hover/active/soft/focus/glow states, separate dark/light assignment with system sync, import by file/paste with strict validation and contrast warnings, export; Rem Default preserves the shipped palette exactly, Rem Pink and other built-ins included; gallery/letterbox stay black). Plugins in `plugins/` are disabled by default and trust-by-hash: explicit approval pins the SHA-256 of every file, changed files auto-disable until re-approved, codec/command plugins run out-of-process with timeouts and output caps, codecs need per-format opt-in and resolve by priority without restart, external tools get a localhost-only token to read current photo/list/selection, follow navigation events and queue allowlisted host commands. See `docs/theme-plugin-protocol.md`.
- **Viewer filmstrip (2026-12-31):** thumbnail strip in the viewer (G or the top-left button; bottom/top/left/right, 56-160px resizable by dragging its edge or in Settings, multi-column on the sides, filename labels toggle, windowed rendering so a huge set keeps ~two dozen cells in the DOM, current item pink-ringed and auto-scrolled, click to jump, tooltip with filename/dimensions, drag-out to the desktop via DownloadURL where supported). Hidden when an image opens (left edge by default, side configurable in Settings) — hovering that screen edge slides it in like the tag box, leaving hides it after a short delay, G pins/unpins it for keyboard use, and there is no toggle button; wheel and drag scroll it, and the scrollbar stays hidden except a thin thumb while actively scrolling. The focus-mode eye button slides to the right edge when entering focus mode instead of jumping there.
- **Researched-improvements round (2026-12-31):** optional pyvips/libvips thumbnail/display engine and imagecodecs native-depth decode (Ultra HDR via bundled libultrahdr, EXR, HEIF/HEIC; `.heic/.heif/.exr` join image extensions) with graceful fallback and `NOTICE.md`; placeholder hashes (~26 chars) on gallery cards with lazy backfill; chunked virtualized card mounting; WebGPU rgba16float Display-P3 extended probe + status with float16 fallback; tag siblings/parents, `system:` search predicates, subscriptions alias over watchers, per-source import filters, filename templates, blacklist hide/mark setting, backup/restore; rendering-intent setting, histogram/pixel picker, frame stepping; jSquash WASM lazy fallback (CSP `wasm-unsafe-eval`).
- **Server-decoded float pixel path (2026-12-31):** deep/wide/HDR stills no longer go through browser `<img>` decode (which truncated 16-bit PNG to ~256 values in Chromium) or Pillow/LCMS (which truncated 16-bit RGB). The backend decodes in the media sandbox — ffmpeg/zscale for known primaries/transfers, a float ICC conversion (parsed primaries/TRC, sign-preserving, out-of-gamut negatives and HDR >1 preserved) for arbitrary profiles, full-strength Ultra HDR gain-map reconstruction — and serves Display-P3 float16 planar buffers (`/api/gallery/pixels/`, disk-cached, 64 MP full-size cap with tiled fallback past it) straight into the float16 canvas. PQ/HLG highlights survive well above SDR white; mastering peak/MaxCLL/MaxFALL are surfaced, never pre-tone-mapped to. Settings shows whether extended HDR was actually granted; SDR white presents at exactly 1.0 with no dimming filter/overlay anywhere. Plain sRGB 8-bit keeps the exact `<img>` path.
- **Wide-gamut / HDR / deep-bit-depth viewer pipeline (2026-12-31):** wide-gamut sources convert to Display-P3 with profile embedded (`core/color.py`; BT.2020/AdobeRGB colorimetrically via LCMS, never channel-clipped), sRGB stays sRGB, >8-bit sources keep depth in 16-bit PNG display copies. HDR stills (Ultra HDR gain-map JPEG, PNG cICP, AVIF/JXL/TIFF PQ/HLG) serve the original untouched; `.avif` joins the library image extensions. The viewer canvas probes and verifies Display-P3 + float16 (P3 unorm8 next, sRGB fallback for WebKitGTK), requests extended tone mapping unless HDR is turned off in Settings (default on/auto), and dithers final 8-bit quantization without ever lifting pure black. OLED/QD-OLED care: true-black letterbox, idle chrome auto-dim against burn-in, near-black steps preserved. Final HDR headroom remains OS/compositor/monitor-dependent (physics outside the app).
- **Gwenview-parity viewer tranche (2026-12-30/31):** alpha checkerboard clipped to the image rect, animated JXL sniffing (codestream `have_animation`, naked and container), deep-zoom cropped GPU Lanczos3/Mitchell past the raster cap, tiled GPU fit for >64 MP sources, optional post-downscale sharpening in Settings (off by default, never at 1:1/nearest), and shortcuts `1` actual size / `W` fit width / `0` fit window with top-bar buttons.
- **Zerochan account session end to end:** categorized gallery-dl tags (artist/character/copyright/meta/outfit) consumed directly, no redundant anonymous refetch that lost categories on account-only posts, login verified via account cookies with one re-auth retry, and the Zerochan watcher logs in with Settings credentials.
- **Folder merge + dedup rules:** merging never silently deletes — filename clashes keep both (`name (2).ext`); duplicate images are removed by dedup with the larger copy surviving.

### Changed
- **Worker panel opacity restored + Library tab removed (2026-12-31):** the worker-logs panel flat tint is back in the old 20-30% range (25% on glass and frost; solid keeps its full surface) instead of the 62% that buried the wallpaper — the blur-intensity slider remains the readability control. The Library tab is gone from the sidebar navigation (backend library features and settings remain).
- **Worker-logs / windowed banding (2026-12-31):** banding remained only on the worker-logs glass panel (Konachan tab) and frost banded windowed while fullscreen was clean. Two causes: the log panel carried its own `backdrop-filter: blur(12px) saturate(140%)` — a second 8-bit blur over the already-blurred debanded wallpaper, requantizing the smooth gradient into contours — and the final-dither tile was 64 CSS px, so at fractional devicePixelRatio (KDE 1.25/1.5 windowed) the compositor resampled it and the dither printed as horizontal band strips. The log panel is flat tint only now (like frost's large surfaces), and the dither tile is sized 64/dpr CSS px (one tile pixel = one device pixel at any scale, re-sized on scale change). Render-verified headless at DPR 1/1.25/1.5, glass and frost: panel row-profile max jump 2.17 -> 0.70 LSB, no band strips, no grain.
- **Banding, final-stage dither (2026-12-31):** banding still showed in the real app because every translucent tint/backdrop pass after the shader dithers requantized in 8-bit and scaled them under the +/-0.5 LSB needed to break plateaus (frost .48 tint left ~+/-0.42 LSB). Reproduced by opening the app: sidebar pixels in plateau runs >=8px were 21.9%. Wallpaper and glass shader dithers amplified x1.6 -> x2.4, and a final-stage overlay adds ordered blue-noise threshold dither at the compositor (+1 LSB on half the pixels, plus-lighter at opacity 1/255, above the shell, below the viewer so the viewed image keeps exact pixels; skipped under reduced-transparency/forced-colors). In-app after: sidebar long-plateau fraction 0.9%, panel 0.4%, mean +0.5 LSB, no visible grain at 2x.
- **Tag visibility + float glass blur (2026-12-31):** tag pills were unreadable on white/bright images (pastel category text over near-clear glass) and tag-box banding still showed. Pill chip tint 0.38 -> 0.60 and the expanded panel tint 0.22 -> 0.34 (collapsed bar keeps the clean glass), pills get a dark backing gradient + tight 1px text shadow on every material (light frost/solid excluded), and the glass shader blur levels are now RGBA16F float where supported so slow gradients are not posterized in 8-bit half-res levels before the final dither. Visually verified headless over bright/dark/slow gradients: pills readable on white, panel gradient smooth with no contour steps and no grain.
- **Tag-box banding + separator restored (2026-12-31):** the tag box still banded — a CSS sheen gradient composited over the dithered glass-shader canvas requantized it in 8-bit, the +/-0.5 LSB final dither did not survive compositing, and frost/CSS-glass tag boxes had no dither at all. The sheen is removed (shader tint/rim is the whole surface, glass-fill fallback flattened), shader final dither amplified x1.6 to +/-0.8 LSB like the wallpaper deband, and frost/CSS-glass get a 1px checker ordered dither at 1/255 opacity (~+/-0.5 LSB, not visible grain; the removed grain was 3% fractal noise). Measured headless on a dark navy-to-maroon gradient: glass plateau run 30px -> 4px, frost 110px -> 2px. The dashed separator above the tags is restored — it separates the top of the tag box from the tags; only the grain was meant to go.
- **Panel banding (2026-12-31):** banding still showed on downloader/panels because the wallpaper layer opacity and panel-content tint composited over the debanded canvas in 8-bit, scaling its blue-noise dither below final quantization. That compositing stack is now baked into the deband shader (CSS switches it off while the canvas owns the layer), the blue-noise dither is amplified x1.6 so it survives translucent frost panel tints at ~+/-0.42 LSB, and viewer glass (tag box included) gets +/-0.5 LSB interleaved-gradient-noise final dither. No grain overlay returns; measured panel mean unchanged, plateau runs shorter, no visible grain at 2.2x brightness.
- **No button ring, no tag-box grain (2026-12-31):** the round viewer buttons/nav no longer carry a rim/glow/specular circle (shader edge lighting, rim glow and specular off for those surfaces, refraction weakened, CSS border/shadow ring removed; keyboard focus outline stays), and the tag box lost its grain entirely — shader noise pass skipped for the meta panel and tag pills, the CSS noise pseudo removed, and the dashed separator above the tags deleted. Wallpaper mpv deband unchanged.
- **Wallpaper blur restored + clean liquid glass (2026-12-31):** the deband canvas blurred the wallpaper with a mip-LOD sample, whose box-downscale std-dev is ~3.5x weaker than the CSS Gaussian it replaced, so the wallpaper rendered sharp behind panels and a window-sized stale canvas could leave a seam strip. The wallpaper now goes through a real separable Gaussian at the surface sigma (frost 18px / glass 4px, reduced-resolution float FBOs) before the unchanged mpv deband + blue-noise dither (no grain overlay returns); the canvas sizes from the layer box, redraws immediately on layer/window resize, and recovers from WebGL context loss. Viewer glass retuned toward the kwin clean-liquid reference: clear centre (1 Kawase iteration offset 1.8, base tints roughly halved, dark backdrops drop to 15% tint, body refraction weakened), refraction concentrated in a strong 34px edge band (IOR 1.75, bevel 1.5) bending backdrop lines at the rim, sharper brighter specular rim (2.2px, scale 1.6), noise 5 -> 2.
- **Wallpaper debanding, mpv-style (2026-12-31):** dark wallpaper gradients banded; a per-pixel grain overlay masked them but was itself visible grain (~2.5 LSB noise), so it was removed entirely. The wallpaper now renders through a WebGL2 port of mpv's deband shader at the mpv-for-anime preset (iterations=4, threshold=35, range=16, grain=4 — grain amplitude ±0.062 LSB) in float after the surface blur (frost/glass/solid recipes preserved, opacity still CSS), with a 64×64 void-and-cluster blue-noise final dither at ±0.5 LSB. Measured on a dark-blue gradient: contour strength 0.91 → 0.13 LSB, mean unchanged, high-pass noise 0.43 LSB vs the overlay's 2.75. CSS wallpaper remains the fallback (no WebGL2 / reduced-transparency / forced-colors). Attribution in NOTICE.md.
- **Resource use:** app-shell text assets (HTML/JS/CSS, ~1.08 MB raw) are gzip-served with cached compressed bodies and ETag revalidation (`script.js` 515 KB → 141 KB on the wire, index 186 KB → 27 KB; media/API never compressed). The viewer remembers plain-sRGB images per session instead of re-asking the pixel endpoint on every open. Idle CPU measured 0, startup ~0.8 s, RSS ~72 MB headless.
- **README restructured** for clarity (grouped features, dedicated Viewer/color/HDR section, install/settings/security order); Persian README gained the matching viewer bullet (full structural sync not done). Filter dropdown pills tightened: horizontal padding 18px → 10px, chevron 0.95em/4px → 0.85em/2px, height unchanged.
- **Viewer resampling:** the GPU Lanczos path actually runs now (a per-tile viewport bug had made the startup probe reject it at multi-tile sizes, so the CPU did every fit render). Linear-light Lanczos3 downscale, Mitchell upscale below 400%, exact unfiltered 1:1, nearest at 400%+, ICC→sRGB display copies/thumbnails, animated AVIF `avis` sniffing, HiDPI device-pixel surface.
- **Parsing/JSON speed:** orjson fast path (`core/fastjson.py`, stdlib fallback) across workers, gallery, settings/history and API responses — reinstall requirements to pick it up. Tag-type fan-out no longer sleeps inside its semaphore, connection pool widened, Zerochan HTML sliced before parsing, XML parsed from bytes. The bottom-right JXL conversion toast is gone.
- **UI:** all danger buttons pink (`#ff9ff3`) with hover-only symmetric glow that follows rounded corners and is never cropped; gallery cards glow on hover/selection; gallery grid never scrolls inside itself; Frost debanding without darkening/zooming wallpapers; edge/focus-ring sweep (no white rings, no blue ring on mouse click, subtle keyboard `:focus-visible`); Extensions panel hidden unless `REMS_ALLOW_LOCAL_EXT=1` (backend unchanged).
- **Structure:** unified worker contract (`workers/contract.py`, one spec per site, adapter dispatch, conformance tests); display/thumbnail cluster extracted to `core/display_thumb.py`; viewer raster pipeline in `web/js/viewer.js`; one Escape layer map for every keyboard guard; Docker image on Python 3.12 with healthcheck; CI actions SHA-pinned.
- **Marathon regression-proofing:** CI runs the suite on Ubuntu/Windows x Python 3.10/3.12 for `tests` pushes and PRs, plus Pylint, CodeQL and Build gates; coverage checklist completeness and root-docs consistency are pinned in CI. First open of a JXL no longer decodes it twice server-side.

### Fixed
- **Queue 87-133 invented equivalents (2027-01-02, Hanekawa «اختراع کن»):** Rem's original patches for these cycles were never shared, so equivalents were invented from the cycle-name records (87-97, 104-112, 114-121) and assigned for the unrecorded ranges (98-103 core stores/config, 128-133 remaining workers) — not Rem's originals. Core: thumbhash draft decode, motion-photo offset cap, print grid/contact/fixed clamps, privacy spaced-equals redaction, PSD preview pixel ranking, lossless format/extension mismatch decline, media-sandbox spawn-kwarg allowlist (executable/preexec/pass_fds stripped), batch execute re-validation, adjust identity, edit aspect/hardlink guards, gainmap metadata clamps, atomic-io/database/gallery-store/ui-config/tag-excludes/web-security guards, fastjson size cap + bytes aio path, media-worker aspect-box draft + PNG level 1, libvips thumbnail suffix fix (was dead code), notification/theme/preview-cache/jobs/gallery-order/runtime-path/planning/folder-watch/library guards, worker-contract copy/coerce. Workers nekos.life/best/api + rule34/sankaku/pixiv/zerochan/e-shuushuu/gsbooru/anime-pictures/X now share the 122-127 normalization: deduped capped tags, only credential-free absolute http(s) file URLs queued.
- **Worker input normalization (queue 122-127 equivalents, Lord AM/Rem):** nekosia/safebooru/konachan/yande/danbooru/gelbooru dedupe input and post tags, and only absolute http(s) file URLs reach the download queue; junk amounts keep failing closed to the worker default, never unlimited.
- **Folder-watch ambiguous inode (2026-12-31, cycle 85, Lord AM/Rem):** `diff()` crashed with ValueError when one removed file and two added hardlinks shared an inode — rename pairing checked inode uniqueness only on the removed side, paired the first link, then tried to pair (and remove) it again for the second. Pairing now requires the inode unique on both sides; ambiguous links report as plain added/removed. Watcher restart-after-stop pinned by test; coverage checklist header corrected to 422 files.
- **Button hover obeys button colour (2026-12-31):** hover no longer fills/glows with the theme title accent (yellow Export turned teal); each button carries `--btn-bg` and hover brightens/glows in its own colour on every surface.
- **Loading regression + filmstrip fixes (2026-12-31):** direct-original opening made loading slower on KDE/WebKitGTK (neighbor preloads decoded full originals; warm 2560px display copy benchmarks ~2.5x faster to decode than a 4000px+ original). Stage 1 is direct only when the image is known to fit 2560px; large/unknown take the display copy again, stage 2 still swaps in the original. Filmstrip native drag-out no longer strands the strip open after drop (dragend clears drag state and re-arms hide), and rating-blurred filmstrip cells unblur on hover/focus like gallery cards. Worker panel opacity slider removed (100% glass/frost is just solid; fixed 62% tint, blur slider stays).
- **Worker panel blur slider (2026-12-31):** Customize gains a Worker panel blur slider (0–30px) next to opacity, updating live while dragging and persisting. Default 0px keeps the shipped flat, banding-safe look; raising it adds backdrop blur on Frost/Glass with full effects (Solid and lite stay flat).
- **Plugins panel hidden (2026-12-31):** the Plugins settings box is hidden in the frontend like Extensions; plugin backend, routes, and protocol stay.
- **Worker-logs panel too clear (2026-12-31):** the glass console panel carried the generic 38% card tint with no backdrop blur of its own, so the wallpaper character read too sharp through the logs. Default is now a stronger 62% flat tint (flat, not a gradient, so banding does not return), and Customize gains a Worker panel opacity slider (10–100%) that updates live while dragging and persists; other glass surfaces keep the clean clear look. STOP button no longer changes colour on hover (generic brightness filter exempted; glow stays).
- **Publish reaper bad-spec retry (2026-12-31):** a spec whose publish raised stayed queued and was retried every reaper scan forever, flooding the log and starving later specs (the PR #13 CI failure on Ubuntu 3.12 / Windows 3.10). The reaper now drops the failing spec identity-checked; other due specs publish normally.
- **Thumbnail/preview race fixes (2026-12-31):** thumbnail and pixel-buffer publishes carry a generation stamp, so a stale render can no longer overwrite (or delete) the fresh thumbnail after its source image was replaced; prune skips in-flight temp files and entries regenerated since the stale list was taken; FolderWatcher restarts cleanly after stop (no double polling); preview/thumb caches are bounded.
- **Plugin/watcher/socket/JXL/frontend race fixes (2026-12-31):** plugin trust checks and auth cache are atomic with revocation (a revoked plugin's queued command no longer executes); watchers revalidate after disable/delete mid-check; socket registration is atomic with session revocation; JXL conversion takes a per-file lock and timeouts kill the whole encoder process tree; extension uninstall leaves a tombstone so in-flight installs cannot resurrect it; settings snapshots are atomic (a cleared Pixiv token stays cleared); frontend loads are sequenced so stale responses cannot overwrite newer state.
- **Glass tint follows the image (2026-12-31):** viewer glass (tags bar, top buttons, filmstrip, pills) no longer carries a fixed reddish-plum tint over every image. The shader derives the tint colour per pixel from the backdrop itself — the image's own hue at dark OKLab lightness, chroma damped/capped — so blue images get dark-blue glass, green gets dark-green, and neutral images get neutral dark glass with no colour cast. The CSS fallback fill/sheens are neutral dark to match.
- Filmstrip thumbnails no longer show broken icons while the viewer is
  open: strip requests are exempt from the viewer thumbnail mute (with a
  client retry ladder as backstop), the filmstrip now layers above the
  side navigation buttons, plain mouse wheel steps to the previous/next
  image and only Ctrl+wheel (or pinch) zooms.
- The viewer tag box follows the Customize material: frost and solid
  surfaces now render it with the same frost/solid tokens as other
  surfaces (glass keeps the adaptive shader), in both themes.
- Settings: the Performance/Keybinds/Library card is now one full-width
  card with three compact columns instead of a tall half-width stack
  (rendered 767x978 -> 1552x408 at 1600px wide, same 14 controls).
- **Rem queue cycles 73r-77 (Lord AM / Rem, landed by Muse side with co-author credit while Lord AM is absent):** grayscale EXR/HEIF decodes (2-D/1-channel/gray+alpha) expand to RGBA instead of crashing or declining, uint32 samples scale correctly, unsupported shapes decline cleanly; library relations no longer bleed across configure() calls through shared mutable defaults, malformed relations JSON is sanitized instead of iterating strings per-character, empty relation tags are refused; preview-cache eviction stamps are never dropped (a dropped stamp could resurrect a deleted source's remux), prune ages symlinks by the link, remux/probe input is seekable fd (moov-at-end MP4s no longer cache an empty husk), cache validation requires ftyp+moov+mdat, and delete/lossless/folder-watch evictions capture pre-unlink identity; tag sibling/parent expansion follows Hydrus semantics (searching a parent finds child-tagged images, negatives expand, exact terms don't), system:filesize resolves master-relative paths, and unknown predicate values fail both polarities.
- **Windows thumbnails:** werkzeug's `safe_join` joins with `/` even on Windows, so contained thumbnail paths arrived as `C:\root/photo.png` and the `startswith(root + os.sep)` barrier rejected every generation (Windows CI + Build Windows red). Contained paths are now rebuilt component-wise and normalized to native separators.
- **Windows symlink staging:** X-cookie import (and generated-token persistence) relied on `O_NOFOLLOW`, which Windows lacks — a planted symlink could redirect session cookies. Staged paths that are symlinks are now refused explicitly on every platform.
- **Download/data-loss hardening:** negative/huge limits clamped, queue bounded, 2 GiB streaming cap on shared/anime/Zerochan paths, no-clobber publish (failure cleanup never deletes a pre-existing file), dedup header pixel cap, stale thumbnail regeneration, `.part`/`.meta` symlink refusal, atomic folder mapping.
- **Watcher/durability fixes:** phantom notification cache, merge symlink escape, hung jobs, bounded X watcher window, rating label/blur-code fixes, wallpaper orphan cleanup, history paging default, autocomplete/tag-suggest bodies capped at 1 MiB streamed.

### Security
- **Rating filters fail closed:** unknown/missing/invalid ratings never download and never notify as safe, across Pixiv, moebooru/danbooru/gelbooru/safebooru/gsbooru watchers, Safebooru and Nekosia; notification cards carry canonical rating and blur unknown as explicit; MD5 refetch persists worst-wins rating.
- **SSRF/auth hardening:** any-record DNS blocking incl. CGNAT/NAT64/mapped addresses, socket revocation on logout and session rotation (every new login invalidates previous sessions), sandbox children no longer inherit credentials, bearer guessing throttled, desktop port-squat token leak closed, credential headers stripped on cross-origin redirects, Zerochan proxy kept out of argv.
- **CodeQL alerts closed with real fixes** (no dismissals/suppressions): partial-SSRF restriction guard on the Zerochan subtags URL, stack-trace exposure allowlist on extension install errors, Sankaku token cache key no longer a fast hash of credentials, plus the earlier path/command-injection barrier passes. The five pre-existing alerts on `main` close when PR #13 merges.
- **PR #13 CodeQL round:** batch convert/copy/move now enforces library-root containment inside `core/batch_ops.py` at plan and write time (a tampered or symlink-swapped entry cannot write outside the roots); theme/plugin version strings and `system:` search predicates are hand-parsed with length caps instead of backtracking regexes, and theme ids check precompiled per-variant suffix patterns; edit-export/batch/plugin error responses return curated allowlisted messages only, never exception text.
- **Media sandbox:** untrusted image/video decoding and re-encoding runs in disposable, resource-limited child processes (`core/media_sandbox.py` + `--media-worker`); gallery media responses carry `Content-Security-Policy: default-src 'none'; sandbox`. CSP has zero inline handlers and no `'unsafe-inline'`.
- **TLS verification defaults ON** (was opt-in/off while credentials travel on those connections); the Settings toggle remains as an explicit opt-out. PHPSESSID/ct0 added to log redaction.

---

## [6.0.0] - Rem 6.0: X (Twitter), Multi-Site Watchers, Planning List, Security Hardening & Performance - 2026-12-18

### Added
- **X (Twitter) Worker:** Profile media downloads via `twscrape` with cookie auth, original-size photos (`?name=orig`), and automatic vertical-strip stitching.
- **Download Planning List:** Dedicated Planning tab with manual add/edit, bulk text import & normalization, duplicate cleanup, and status/source filtering.
- **Multi-Site Tag Watchers:** Expanded watcher support across 12 sites (Danbooru, Gelbooru, Rule34, Safebooru, Konachan, Yande.re, Sankaku, Gsbooru, AnimePictures, e-shuushuu, Zerochan, Pixiv) plus X account watcher.
- **Per-Site Permanent Tag Excludes:** Configure permanent excluded tags per site applied automatically to searches and queues.
- **Gallery Roots, Dimension Search & Context Menus:** Mount additional external archive folders (`gallery_roots`), filter by pixel dimensions (`w:`/`h:`), and use right-click menus for thumbnails and tags.
- **Reverse-Proxy Subpath & Security Hardening:** `REMS_BASE_PATH` subpath support, mandatory access token on headless loopback, auth rate-limit backoff, opt-in extension installs (`REMS_ALLOW_LOCAL_EXT=1`), and single-instance lock.
- **Conversion Progress Bar:** While a finished batch's downloads still await their JXL conversions, the bar switches to a purple-to-pink "Converting" gauge that fills as each image commits; the success box appears only after the last image card publishes, so "All N downloads completed successfully!" never lands before the images it counts.
- **Instant History Tab:** The history archive now pages server-side (30 rows per screen, 300 per fetch) instead of shipping the entire multi-thousand-row JSON on every open, with the search executed in the database — opening a 22k-image history drops from ~14MB per tab switch to a fraction of a megabyte.
- **Tag Display Rules:** Tags capitalize after `:` ("Cyberpunk: edgerunners" → "Edgerunners"), keep emoticon tags intact (`>_<`, `^_^` — underscores are no longer stripped from symbol-only tags), and stored `\uXXXX` escapes render decoded (`>_\u003C` → `>_<`).
- **Deferred Download Card Publication:** Log, history, and gallery cards for a fresh download publish after a short grace window instead of instantly, and a publication is discarded entirely when a keep-larger dedup swap deletes the file inside that window — the replaced (smaller) card never flashes through any view.
- **Conversion-Synced Cards (auto-JXL):** With convert-to-JXL enabled, a download's cards publish only after that image's own `.jxl` commit completes, carrying the final `.jxl` path. Every held download owns its release, so another file converting sooner can never reveal an unconverted one. Failed/missing-codec conversions and expired holds (180s cap) publish the original image, and image metadata is baked into the downloaded bytes before any conversion runs.

### Fixed
- **Watcher 403s / Credentials:** Watcher requests now send the downloader's identifying User-Agent (Danbooru's Cloudflare 403s `python-requests`), read API keys and logins through the settings loader (so keys saved in Settings apply without a restart), and every watcher error is prefixed with the site's display name ("Danbooru: HTTP 403"). Safebooru's bare-list JSON and Rule34's `thumbnail` field are handled, so those two watchers no longer fail on every check.
- **Stale Queue Summary:** A batch left behind by a cleared/stopped queue no longer inflates the next run's count ("Queue finished: 2 tasks" after a single run), and the summary keeps the duplicates note it used to drop.
- **JXL Kept Over Bigger Duplicates:** Auto-JXL shrinks a file without changing its pixels, so the keep-larger tiebreak (file size) used to see the converted image as "smaller" and replace it with the bigger PNG/JPEG it came from. Bytes now only decide between two files of the same format; pixels still decide on their own.
- **Rubber-Band Entering Select Mode on Empty Space:** Dragging a selection band across blank grid space flipped the gallery into select mode with nothing selected (bar, checkboxes, click-to-select). The band now enters select mode only once it actually covers a card, and — like a file manager — moving the still-held band off an item deselects it again, so the selection always mirrors what the band covers. The band also starts anywhere in the gallery tab (the toolbar line, the padding above the grid, the pagination strip) instead of only between cards, moves on the compositor (`translate`) and applies once per frame with one selection-bar update instead of one per card.
- **Tag Pill Marquee:** Dragging a band across tag pills now drops pills the band leaves behind instead of only ever adding, while pills selected before the drag stay selected.
- **Viewer Tag Box Snapping Narrower:** Switching images with a shorter title shrank the info panel for a frame before it settled. Its width now ratchets up to the previous content and only resets when the viewer opens.
- **Thumbnails Without PIL:** Image thumbnails are generated by one ffmpeg pass (Lanczos scale; PNG when the source has alpha, palette transparency included, JPEG otherwise) and the alpha probe reads the stream header via ffprobe — no in-process decode, so a huge source no longer costs a resident frame. Video thumbnails were already ffmpeg-only.
- **Gallery Search for Symbol Tags:** Searching `>_<` (quoted or bare) now matches images whose stored tags contain the `\u003C`-escaped spelling, in both the gallery and the history archive.
- **Tag Pill Contrast:** Category-colored tag pills use brighter text tints (11 categories) for legibility on dark backgrounds.
- **Settings API Hardening:** `GET /api/api-settings` returns masked secret values and the write endpoint ignores inbound masked placeholders, so secrets never leave the server to be echoed back.
- **Gallery File Download Safety:** Non-image/non-video gallery downloads are served as attachments instead of rendering in the browser.
- **Hold-Window Deadlock:** A JXL hold expiring while the converter was still processing could wedge the batch publish loop permanently; the grace checker now releases its lock before publishing.
- **Gallery Store Rollbacks:** Every write path in the persistent gallery store rolls back its transaction on failure instead of committing half-done changes.
- **Resource Cleanup:** aiohttp responses across all workers use context managers; curl sessions, HTTP timeouts, and backoff windows are bounded.
- **Deleted Images Lingering in Logs:** The keep-larger swap cleanup now always emits `image_deleted` (even when no gallery row was found, using the master-relative path), and a kill landing mid-publish retracts the rows/cards it just created, so deleted images no longer stay visible with broken thumbnails in the log.
- **Planning Modals Positioned at Screen Top:** Planning add/edit/bulk dialogs are now centered on screen instead of top-aligned.
- **Dropdown Menus Drifting in Glass Panels:** The custom select (Format, Ratings, ...) positioned its open menu against the real containing block (the app's `backdrop-filter` glass panel), so it now lands exactly under its trigger everywhere.
- **Viewer GIF Playback:** Animated GIFs/APNGs render through a live-element fallback in the image viewer (pan/zoom math preserved) instead of a single static canvas frame.
- **Zerochan Duplicate Downloads:** The listing's md5 now goes through the same pre-download source-hash claim as the other sites, so a post already stored under a different filename variant is dropped before transfer instead of downloaded and deleted.
- **Zerochan "No Images Found" With One New Image Left:** Asking for 1 more image on a tag where the first posts are already downloaded reported the tag empty. The listing now always covers the full 200-post cap and posts whose file is already on disk/history are filtered out before any request, so the scan keeps paging until it finds the new post (5 known + amount 1 now fetches the 6th).
- **Zerochan Download Bar:** The worker's buffered download never reported bytes, so the progress bar sat still until a file finished. It now streams to `.part` and reports the fraction ~5×/s from `Content-Length`, matching the other workers.
- **Zerochan Speed:** gallery-dl lists the whole tag in a single process (up to the run's cap, so later pages are local slices instead of a new process per page), and a single post-page GET per image then supplies the exact URL and categorized tags — 4-way concurrently. A warm single-image run drops from ~61 s to ~3.5 s; a warm 100-post page is ~25 s.
- **Zerochan Range Follows the Amount:** The gallery-dl listing range is `max(200, amount)` (capped at 2000 per run) instead of a fixed 200 with a hand-over to the JSON API mid-tag, so asking for 500 posts lists 500 in one consistent order. A run larger than the cap logs that it lists at most N per run.
- **Zerochan Broken JSON 500 Payload:** The listing's malformed HTTP 500 body (`{"\r\n{"items": ...}`) is now recovered by re-anchoring on `"items"`, in both the worker and the watcher.

### Changed
- **Pixiv and X Watchers:** Pixiv gains a tag watcher (app-API search, newest first, ratings mapped to all-ages/R-18/R-18G) next to the artist-follows notifier, and X gains an account watcher that walks `from:<handle> filter:media` with a time window derived from the checkpoint tweet, so a failed check never skips posts. The Pixiv interval control is gone: follows are checked every 30 minutes, tag watchers use their own requested interval.
- **One General Notifications Tab:** The Notifications tab is a single newest-first feed mixing every source (Pixiv follows + all tag watchers) instead of a per-site selector, and the watcher form asks for the site before the tag while its list shows every watcher with a site badge. Opening the tab marks everything read, and Clear clears every source.
- **Zerochan Engine Order:** With Zerochan credentials set in Settings, gallery-dl runs first, logged in through the same credentials (it sees posts the anonymous API hides), but only for the listing: one process and request for the whole tag, then local page slices. Without credentials, or when gallery-dl fails, the built-in `curl_cffi` engine lists (`?json`, XML feed as fallback) instead. In both cases the app fetches one post page per image for the real full URL and categorized tags, and logs each page (`Scanning gallery-dl/API... (Page N)`) instead of sitting at 0% silently. Nothing patches the installed gallery-dl anymore, so source runs, Docker and CI-built executables behave identically.

### Removed
- **Pinterest Worker:** Removed the deprecated Pinterest worker, UI tab, settings, wallpapers, and `pinterest-dl` dependency.
- **Static `Rems_Dl.desktop` & `gallery_dl_interop.py`:** Replaced by `install-desktop.sh` generation and clean out-of-process `gallery-dl` invocation without runtime patching.

---

## [5.6.0] - Rem 5.6: JPEG XL Engine, Headless Persistence, Scraper Resilience & Release Automation - 2026-10-27

### Added
- **JPEG XL (JXL) Pipeline & JXL Lab:** Automatic post-download conversion to JPEG XL, JXL Lab for mass image conversion with lossless/effort controls, and native JXL gallery/wallpaper display.
- **Headless Server & Docker Persistence:** Seamless long-running execution for headless server and containerized deployments across browser tab closures.
- **Automated Desktop Integration:** Added `install-desktop.sh` for one-click shortcut and icon installation on Linux desktop environments.
- **Portable VC++ Bundling:** Integrated `vc_redist.x64.exe` directly into the Windows portable zip package.
- **Inno Setup Automated Availability Check:** Automated download and verification of Inno Setup in GitHub Actions workflow.

### Fixed
- **Safe Folder Rename Protection:** Implemented two-step directory rename on case-insensitive filesystems (Windows/macOS) to prevent data loss.
- **Scraper Rate Limiting & 429 Protection:** Paced requests and backoff retry logic across Anime-DL, Zerochan, and boorus.
- **SSRF Hardening & Thumbnail Proxy:** Thread-safe bounded in-memory caching and strict host/port checks for notification thumbnails.
- **Cross-Platform Test Suite:** Full test suite execution across Windows and POSIX without cross-drive or platform lockups.

---

## [5.3.0] - Rem 5.3: PyInstaller Metadata Fix, Multi-Select & Productivity Overhaul - 2026-09-27

### Fixed
- **PyInstaller Metadata Crash (`rule34Py`):** Resolved startup failure (`importlib.metadata.PackageNotFoundError: No package metadata was found for rule34Py`) in frozen standalone and portable executable builds.
  - Configured `copy_metadata` in `Rems_Dl.spec` to automatically bundle distribution `.dist-info` directories.
  - Added dedicated PyInstaller hook `hooks/hook-rule34Py.py` and runtime hook `hooks/rthook-metadata.py`.
  - Added defense-in-depth runtime fallback in `workers/rule34.py` and `Rems_Dl.py` so that missing metadata lookups never crash the app.
- **Tag Entity Decoding:** Fixed HTML entity encoding for tags in Gelbooru and Safebooru workers.
- **Gallery Layout Spacing:** Removed excess bottom whitespace between gallery grid and pagination controls.

### Added
- **Gallery Multi-Select Mode:** Interactive multi-selection with drag-paint selection, Ctrl+A select page, bulk clipboard copying, and bulk disk deletion.
- **Cross-Platform Clipboard Integration:** Native image and file list copying to clipboard across Windows, Linux, and macOS.
- **Native Desktop Folder Picker:** Added system folder picker dialog and updated `/api/folder` endpoint.
- **Deduplication Store Sync:** Synchronized dedup hash deletions directly with gallery removal operations.
- **Compact Gallery Grid:** Improved card density, responsive columns, and filter bar controls.

---

## [5.2.0] - Rem 5.2: Responsive Gallery, Windows Installer & Cross-Platform CI - 2026-09-23

### Added
- **Responsive Gallery Sizing:** Dynamic tile sizing and adaptive column calculations for 1080p, 1440p / 2K, and 4K / UHD monitors. ResizeObserver integration for real-time recalculations.
- **Windows Inno Setup Installer:** New `installer/setup.iss` with automatic registry-based detection and silent installation of Microsoft Visual C++ 2015-2022 Redistributable (x64). Output name: `Rems-Dl-Windows-x64-Setup.exe`.
- **Windows Taskbar Branding:** Set explicit `AppUserModelID` (`RemLoverDev.RemsDl.App.1.0`) so the Windows taskbar displays the custom Rems Dl icon rather than the generic Python logo.
- **Cross-Platform Path Sanitization:** Enhanced `safe_ensure_dir()` in `core/shared.py` to sanitize prohibited characters (`:`, `*`, `?`, etc.) across Linux, macOS, and Windows.
- **Automated CI/CD Workflows:** `.github/workflows/build.yml` for automated building, testing, and packaging of Windows installer, portable zip, and Linux tarball.
- **Comprehensive Testing Suite:** Added `test/test_app_config.py` and `pytest.ini` with 41 total unit tests passing.

### Changed
- **Web UI Meta & Search:** CSS media queries optimized for large displays (expanded search input, adjusted toolbar gaps, and larger metadata view capsule).
- **Graceful Browser Fallback:** On systems without GUI libraries, the application automatically launches in the default web browser instead of exiting.

---

## [5.1.0] - Rem 5.1: Pixiv, Gsbooru & Rating Overhaul - 2026-09-05

### Added
- **Pixiv Support:** New worker adapted from gallery-dl (Pixiv extractor + utilities) with ugoira-to-GIF conversion via Pillow, wired into the `BaseDownloader` pipeline.
- **Gsbooru Rewrite:** Fully rewritten worker with tag caching (`database/gsbooru_tag_names.json`) and categorized tag extraction.
- **Gallery Sources Endpoint:** New `/api/gallery/sources` API with per-site counts for filtered gallery views.
- **Gallery UI Polish:** Custom select dropdowns, circular nav buttons, adjustable favorite font size, and video play icons.
- **Mute Auth Warnings Toggle:** New option to hide soft auth warnings for Sankaku/Konachan.
- **Linux Desktop Launcher:** New `Rems_Dl.desktop` entry pointing at `icon/icon.png`; browser favicon (`web/icon.png`) added.
- **PyInstaller Build Spec:** New `Rems_Dl.spec` for one-command Windows `.exe` builds.

### Changed
- **Project Renamed to Rems Dl:** Entry point renamed `Rem_catcher.py` → `Rems_Dl.py` (Docker CMD, import checks, and docs updated). All `Rem God` / `RemGodCatcher` branding, User-Agent strings (`Rems_Dl/5.0`), PNG/JPEG metadata tags, window title, and download folder default changed to `Rems Dl`. The legacy `Rem God` download folder auto-migrates to `Rems Dl` on first run.
- **Zerochan Tag Engine:** Page-by-page enumeration via gallery-dl plus an HTML tag parser returning categorized tags (artist/character/copyright/metadata/tag).
- **Unified Rating System:** All workers now append rating tags (`rating:g/s/q/e`). `SUPPORTED_RATINGS` extended with nekosapi, nekosia, and waifu.im; aliases expanded (`suggestive` → sensitive, `borderline` → questionable). NekosAPI `Suggestive` folder renamed to `Sensitive`; Nekosia files now sort into rating subdirectories.
- **Rule34 Tab Rework:** Filter grid rebuilt with cleaner layout (method/sort/format/exclude rows).
- **Pinterest & Sankaku Workers:** Robustness and auth-handling improvements.
- **Core Restructure:** `shared.py`, `database.py`, and `check_imports.py` moved into the `core/` package (`core.shared`, `core.database`); workers import from `core.shared`.
- **Desktop Runtime:** `requirements.txt` gains `pywebview` (standalone native window, no manual browser needed) and `gunicorn` (production serving option).

### Fixed
- **Gallery Rescan Reliability:** Startup rescan backfills missing tags/filepaths and prunes dead entries for manually deleted files.
- **Sankaku/Konachan Auth Noise:** Soft login warnings can now be muted without hiding real errors.

---

## [5.0.0] - Rem 5: The Ultimate UI & Logic Update - 2026-08-19

### Added
- **New Platforms Integration:** Added full support for e-shuushuu, NekosAPI, and Nekosia. Complete with local JSON tag databases for lightning-fast autocomplete.
- **Gallery Focus Mode (Clean View):** Added an "Eye" button (👁️) in the Gallery Viewer. Clicking it hides all UI elements, tags, and navigation buttons for an immersive fullscreen view of the artwork.
- **Smart Image Deletion:** Deleting a corrupted/unwanted image from the Fullscreen Viewer now instantly deletes the file from disk and seamlessly slides to the *next* image without closing the viewer.
- **Save to PC Button:** Added a quick-save (💾) button in the fullscreen viewer for native browser downloading.

### Changed
- **Beautiful Auto-Suggest Dropdowns:** Replaced the clunky HTML `<datalist>` with a gorgeous, dark-themed custom dropdown UI (`.autosuggest-dropdown`) for *all* workers. Features full keyboard navigation (Up/Down/Enter) and elegant styling.
- **Gallery Meta Panel:** Completely redesigned the fullscreen viewer's metadata panel into a sleek, auto-hiding glassmorphism capsule at the bottom of the screen. Shows rating (Safe/NSFW), tags, and source site.
- **Zerochan Login Integration:** Zerochan worker now securely accepts login credentials from the Settings UI, bypassing guest limits.
- **AnimePictures.net Fixed:** Rewrote the `anime_dl.py` worker entirely using `curl_cffi` to flawlessly impersonate TLS (`chrome131`) and avoid Cloudflare 403 Forbidden blocks.

### Fixed
- **JavaScript UI Crashes:** Fixed syntax errors inside `update_script.py` rendering `script.js` that caused "Loading..." locks on UI tabs.
- **Nekosia JSON Structure:** Handled irregular API output from Nekosia where single images returned as dicts instead of arrays.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

---

## [4.3.0] - The Async Engine Rewrite - 2026-07-16

### Added
- **BaseDownloader OOP Engine** -- All workers now inherit from a shared `BaseDownloader` class with built-in asyncio download queue, retry logic, history tracking, and tag dispatch. Eliminates hundreds of lines of duplicated code across all 10 workers.
- **Two-Phase Pipeline** -- Phase 1 gathers all links from API without downloading. Phase 2 downloads images with 8 parallel workers for maximum speed.
- **Visual Progress Bars** -- Every worker tab now has an animated progress bar above the console. Shows percentage during Phase 2 downloads, turns green on completion, auto-hides after 3 seconds.

### Changed
- **All Workers Rewritten** -- `danbooru.py`, `gelbooru.py`, `konachan.py`, `nekos_best.py`, `nekos_life.py`, `rule34.py`, `safebooru.py`, `waifu_im.py`, `yande.py`, `zerochan.py` converted from procedural functions to OOP classes inheriting `BaseDownloader`.
- **User-Agent Header** -- Changed from Chrome browser UA (`Mozilla/5.0 ... Chrome/120.0.0.0`) to app-format UA (`Rems_Dl/5.0 (by RemLover on GitHub)`). Fixes 403 Forbidden on Danbooru (which blocks browser UAs on API) and reduces Cloudflare flags on Nekos.best.
- **shared.py** -- Removed old per-site `get_session()` function. Session setup now lives in `BaseDownloader._setup_session()` with a single standardized UA for all workers. Added `asyncio` import and `BaseDownloader` class with two-phase pipeline: `_async_download_file()`, `_download_worker()`, and `run_async_loop()`. Download count now shows actual total (not user limit).
- **Zerochan API URL** -- Removed duplicate `p=1` parameter caused by embedding page number in both the URL query string and `params` dict. Parameters now sent cleanly via `params={"json": "1", "p": page, "l": 48}`. Fixes 503 Service Temporarily Unavailable from Cloudflare.
- **Mutable Default Argument** -- `send_tags()` default `artist_list=[]` changed to `artist_list=None` to prevent shared mutable state bugs.

### Removed
- **Old `get_session()` Function** -- Replaced by `BaseDownloader._setup_session()`.
- **Per-Worker Download Loops** -- Each worker no longer has its own download/retry/save/history code; all handled by `BaseDownloader`.

---

## [4.2.0] - The Danbooru Update - 2026-07-08

### Added
- **Danbooru Support** -- New worker, offline tag database (`dan_tag_names.json`), tag autocomplete endpoint, and Danbooru tab in the UI. Supports full tag search, rating filter (Safe/Sensitive/Questionable/NSFW), artist extraction, and video/image separation into subdirectories.
- **Gelbooru Danbooru-Style Rating System** -- Gelbooru rating dropdown now uses Danbooru short codes (`g`/`s`/`q`/`e`) with labels Safe/Sensitive/Questionable/NSFW and corresponding folder names.
- **Nekos.best & Nekos.life Support** -- Both workers now call `send_tags()` after each download.
- **Waifu.im Tag Database** -- New `tags.json` with all 20 tags from the waifu.im API, sorted alphabetically, so the dropdown always shows the full list without relying on live API calls.

### Changed
- **Gelbooru Folder Naming** -- Rating subdirectories changed from `General`/`Sensitive`/`Questionable`/`NSFW` to `Safe`/`Sensitive`/`Questionable`/`NSFW` to match Danbooru convention.
- **Waifu.im Tag Dropdown** -- Removed placeholder "Select a tag" option; "Waifu" is now the first and default selected tag.
- **Main Tab** -- Removed the console log wrapper from the Main tab (it served no purpose there).
- **All Workers** -- Hardcoded retry limit `if dl_attempt < 2:` fixed to `if dl_attempt < dl_retries - 1:` so the user's configured `download_retries` is respected (affected 7 workers: rule34, gelbooru, waifu.im, safebooru, zerochan, nekos.best, nekos.life).

### Removed
- **Main Tab Console** -- Removed console-wrapper (clear button + log div) from the System Setup tab.

---

## [4.0.0] - Rem 4: The Theme & Visual Harmony Update - 2026-07-04

### Added
- **Dark/Light Mode Wallpapers** -- Every tab now has dedicated dark (`_d.png`) and light (`_l.png`) wallpaper variants in `web/wallpaper/`, replacing the old single-format images.
- **Database Folder** -- Tag databases and user data (`safe_tag_names.json`, `yande_tag_names.json`, `tag_history.json`, `fav_tags.json`, `image_history.json`, `ui_config.json`) moved to a dedicated `database/` directory for cleaner project root.
- **UI Config API** -- New `/api/ui_config` endpoint saves and loads theme mode, wallpaper assignments, and color palette to `database/ui_config.json`.
- **Nekos.life Duplicate Guard** -- Worker now stops after 20 consecutive duplicates instead of looping forever on exhausted APIs.
- **Waifu.im Slug Fix** -- Tag names with spaces are now converted to hyphens (e.g. `genshin impact` becomes `genshin-impact`) for correct API queries.
- **Zerochan Session Config** -- Worker now creates a properly configured session with proxy and timeout settings.
- **Yande.re Ghost Thread Killer** -- Starting a new search now kills any old running thread, preventing ghost downloads.
- **Yande.re Download Timeout** -- Increased from 20s to 60s for large image downloads.
- **Yande.re Stop-Aware Retries** -- Retry loops now check the stop event, allowing instant cancellation.

### Changed
- **Glass-Morphism Light Theme** -- Reduced opacity of `--panel-bg` and `--input-bg` in the light theme for a true frosted-glass effect.
- **Light Theme Color Harmony** -- All hardcoded colors in History, Favorites, and Image Archive UI replaced with CSS custom properties (`--text-color`, `--accent-color`, `--border-color`, `--input-bg`, `--tab-active-bg`) for consistent theming.
- **Light Theme Default Colors** -- New default palette: Dark teal title (`#006b6b`), dark magenta accent (`#c400a4`) replacing the previous bright pink/purple for better readability on light backgrounds.
- **History Site Badge** -- Changed from hardcoded `#ff9ff3` to `var(--accent-color)` for theme-aware styling.
- **History Empty State** -- Changed from hardcoded `gray` to `var(--text-color)` with opacity.
- **Image Archive Cards** -- All hardcoded colors (`rgba(0,0,0,0.6)`, `#ff9ff3`, `#00d2d3`, `#ccc`, `white`) replaced with CSS variables for full light/dark theme support.
- **Image Tags** -- Favorite state tags now use `var(--accent-color)` for both background and text, with `var(--input-bg)` for non-favorite state.
- **MASTER_FOLDER** -- Now uses `BASE_DIR` instead of `os.getcwd()` for consistent path resolution across environments.
- **Rule34 Import** -- `rule34Py` import moved to module top level for cleaner initialization.

### Removed
- **Old Single-Format Wallpapers** -- Removed `.jpg` and single `.png` wallpapers from `web/wallpaper/`, replaced by dark/light mode pairs.
- **Root-Level Tag Databases** -- `safe_tag_names.json` and `yande_tag_names.json` removed from project root (now in `database/`).

---

## [3.2.0] - 2026-07-02

### Added
- **Yande.re Platform** -- New worker for yande.re (Moebooru API) with tag autocomplete, rating-based folder sorting (Safe/Moderate/NSFW), and local tag database (135k+ tags).
- **Download Retries Configuration** -- Retry count is now configurable in Options tab, saved to `.env` as `DOWNLOAD_RETRIES`.
- **Anti-Spam Pause** -- After 10 consecutive pages with no new downloads, a 5-second anti-spam pause triggers instead of flying through silently.
- **Rating Filter** -- Yande.re tab has a rating dropdown (All/Safe/Moderate/NSFW) that filters server-side and sorts into per-rating subfolders.
- **History Jump Button** -- Each search history entry now has a ➡️ button to navigate directly to the site's tab with the tag filled in.

### Changed
- **All Workers** -- Failed downloads are now retried up to N times (configurable) without stopping the queue.
- **Anti-Ban Pause** -- Pages with 0 new downloads skip the anti-ban pause, flying through already-downloaded content instantly.
- **Empty Page Limit Removed** -- Workers no longer stop after 3 empty pages; they continue until the API returns nothing.
- **Yande.re Anti-Ban** -- Uses the exact configured pause value (no random jitter).

---

## [3.1.0] - 2026-07-02

### Added
- **Nekos.life Category Type Indicators**: Categories are now visually grouped (GIF Only, Static Only, Mixed, Other) in the UI with a live type badge showing [GIF], [STATIC], or [MIXED] next to the dropdown.
- **Rule34 GIFs Only Filter**: New "GIFs Only" option in the Rule34 format dropdown to exclusively search for animated GIFs.
- **Favorite Item Remove Button**: Each favorite tag now has an "✕" button to quickly remove it without navigating to the site.
- **Jump-To-Site for All Platforms**: `jumpToSite()` now supports Zerochan, Waifu.im, Neko, and Nekos.life in addition to the original three booru sites.
- **Live Net Config Passing**: `startWorker()` now sends fresh values from the input fields for `api_timeout`, `retry_wait`, and `anti_ban_pause` instead of relying solely on the cached `globalNetConfig` object.

### Changed
- **Nekos.life Category Reorganization**: Dropdown options are now organized into `<optgroup>` sections for clearer browsing.
- **Tab Button Visibility**: Tab text color brightened from `rgba(255,255,255,0.7)` to `rgba(255,255,255,0.9)` and hover state improved for better readability.
- **Favorite Tags UI**: The entire favorite card is no longer a single click target — only the tag/site text area triggers the jump, preventing accidental navigation when trying to remove a favorite.

### Removed
- **GIF Exclude Checkboxes**: Removed the separate "Exclude GIF" checkboxes from Safebooru and Gelbooru tabs. GIF filtering is now handled exclusively through the Format dropdown selector.

### Fixed
- **Image History Refresh**: `renderImageHistory()` is now called after toggling favorites, ensuring the Image Archive UI stays in sync.

---

## [3.0.0] - Rem 3: The Discovery & Archive Update - 2026-07-02

### Added
- **Image Archive System**: A completely new UI in the frontend that creates individual cards for every downloaded image, displaying its filename, source site, clickable tags, and extracted artist names.
- **Favorites System**: Users can now heart tags in the History or Image Archive. These favorite tags appear in the Main Tab. Clicking a favorite tag instantly jumps to the corresponding site's tab and auto-fills the search input.
- **Search History Tracking**: Added a dedicated "History" tab with its own customizable wallpaper. It automatically records the latest searched tags across all sites (Rule34, Gelbooru, Safebooru, Zerochan, etc.) and limits the database to 500 entries to maintain high performance.
- **Background Tag Extraction**: Workers now intelligently parse massive tag lists and artist names directly from the APIs (`tag_string`, `tag_string_artist`, etc.) and send them to the backend without freezing the app.
- **Video & Format Filtering**: Implemented dedicated filters to exclusively search for Video formats (`.mp4`, `.webm`) or restrict searches to Images only across supported platforms.
- **Image History API**: New REST endpoints (`/api/image_history`, `/api/image_history/clear`, `/api/image_history/remove`) for managing the per-image tag archive.

### Changed
- **Cleaner Console Logs**: Removed verbose tag strings from the real-time console log. Logs now remain clean and readable, while tags are silently routed to the new Image Archive UI.
- **Safebooru Tag Parsing**: Fixed an issue where Safebooru hid its primary tags inside a `tag_string` variable instead of the standard `tags` array, ensuring accurate tag extraction.
- **Duplicate Tag Handling**: Improved backend logic to accurately differentiate between similar character tags and prevent duplicate entries in the JSON databases.
- **Scroll-Preserving History**: The History tab now preserves scroll position when new tags are added in real-time, preventing jarring jumps.
- **`.gitignore` Refined**: Replaced blanket `*.json` exclusion with specific filenames (`tag_history.json`, `fav_tags.json`, `image_history.json`) so project JSON files like `tags.json` are not ignored.

---

## [2.1.0] - 2026-06-26

### Added
- **Options Tab** -- Renamed "API Keys" to "Options". Added configurable download settings (API Timeout, Retry Wait, Anti-Ban Pause) directly in the Web UI.
- **Waifu.im Tag Database (`tags.json`)** -- Local tag database with name-to-slug conversion. Typing "Genshin Impact" now correctly sends "genshin-impact" to the API.
- **Download Settings in `.env`** -- Added `API_TIMEOUT`, `RETRY_WAIT`, `ANTI_BAN_PAUSE` fields. All settings persist across restarts.
- **Safebooru Empty Page Breaker** -- Worker now stops after 3 consecutive pages with no downloads, preventing infinite loops on slow networks.
- **Rule34 Proxy Injection** -- Proxy settings are now injected into `rule34Py`'s internal session (`client.session.proxies`), so image downloads also go through the proxy.
- **Safebooru Parentheses Support** -- Parentheses in tag names (e.g., `rem_(re:zero)`) are now handled correctly via URL params instead of stripping them.

### Fixed
- **Rule34 API Key Format** -- Fixed `client.api_key` format. The library expects raw key string, not `&api_key=...` prefix.
- **Rule34 Image Download Proxy** -- Changed `requests.get()` to `client.session.get()` for image downloads, so proxy settings are applied.
- **Waifu.im NSFW Parameter** -- Changed `"True"` to `"true"` for `IsNsfw` parameter (API requires lowercase).
- **Waifu.im Empty Results** -- Now shows available tags when a tag doesn't exist, instead of generic "End of database reached".
- **Safebooru Cloudflare Handling** -- Improved error messaging for 403 responses.
- **Console Log Scrolling** -- Fixed flex layout so only the terminal area scrolls, not the entire page.
- **Options Tab Scrolling** -- Options tab content is now scrollable when it overflows.
- **Tab Display Mode** -- Changed from `display: block` to `display: flex` for proper height distribution.

### Changed
- **Console Font** -- Replaced JetBrains Mono with **Source Code Pro** (Google Fonts) for softer, eye-friendly terminal text.
- **Tab Name** -- "API Keys" renamed to **"Options"**.
- **Safebooru Worker** -- Added `page_downloaded` counter and `empty_pages` tracker to prevent infinite loops.
- **All Workers** -- Now read `api_timeout`, `retry_wait`, `anti_ban_pause` from `net_config` for configurable behavior.

### Removed
- **"Resting..." Log Message** -- Removed from Waifu.im worker to reduce log noise.
- **Parentheses Stripping** -- No longer removes `()` from Safebooru tags (they are valid and required).

---

## [2.0.0] - 2026-06-25

### Major Changes
- **Migrated from Eel to Flask + Socket.IO** -- The Web UI no longer requires Chrome/Chromium. It now opens in your default browser via a local Flask server.
- **Added Web-based Proxy Configuration** -- Proxy settings are now configurable directly from the Web UI's Main tab.

### Added
- **Options Tab** -- New tab in the Web UI to manage Rule34 API credentials and download settings.
- **Socket.IO Real-Time Logging** -- Console logs are pushed to the browser via WebSocket for instant feedback.
- **Persistent Proxy Settings** -- Proxy configuration is saved to `.env` and restored on restart.
- **Google Fonts Integration** -- Inter font loaded from Google Fonts CDN.
- **Custom Scrollbar Styling** -- Scrollbar appearance customized for the console log panels.

### Fixed
- **Font Path Mismatch** -- CSS referenced wrong font filename. Both CSS and Python paths corrected.
- **Console Log XSS** -- Replaced `innerHTML +=` with `document.createElement()` to prevent injection.
- **Hardcoded API Keys** -- Removed from source code. Moved to `.env` file.

### Changed
- **Font**: Replaced Playfair with **Inter** (Google Fonts). Console uses **Source Code Pro**.
- **CSS**: Complete rewrite with glass-morphism improvements.
- **JavaScript**: Full rewrite -- `eel.xxx()` replaced with `fetch()` + `socket.emit()`.
- **Python**: Removed `eel`, `customtkinter`. Added `flask`, `flask-socketio`.

### Removed
- **CustomTkinter Startup Window** -- All settings now in Web UI.
- **`eel` dependency** -- Replaced by Flask + Socket.IO.

---

## [1.0.0] - 2026-06-20

### Added
- Initial release with Eel-based Web UI.
- Support for Rule34, Safebooru, Zerochan, Waifu.im, and Nekos.best.
- CustomTkinter startup configuration window.
- Glass-morphism dark theme with tabbed navigation.
- Tag auto-suggestion for all platforms.
- AND/OR tag query support with exclusions.
- Anti-ban engine with tactical delays and retry loops.
- Download history tracking via JSON files.
