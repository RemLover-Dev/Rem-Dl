# Third-party notices

Rem-Dl's own code is licensed under the GNU General Public License,
version 3 only (GPL-3.0-only) — see [LICENSE](LICENSE), which also
carries the project notice. This file lists the third-party code,
assets, and dependencies that ship with or are used by Rem-Dl, with
the license that governs each part. If you redistribute Rem-Dl —
especially the prebuilt binaries from GitHub Releases or the Docker
image — you must comply with these licenses for the parts they cover.
[NOTICE.md](NOTICE.md) is the attribution record for design
references and optional native engines; this file is the complete
inventory.

## Copyleft components

- **workers/pixiv.py** — GPL-2.0-or-later. Adapted from gallery-dl
  (https://codeberg.org/mikf/gallery-dl, Copyright 2014-2026 Mike
  Fährmann). See the header of that file.
- **gallery-dl** (bundled dependency, run out-of-process) —
  GPL-2.0-only. No gallery-dl code is vendored in this repository;
  frozen builds bundle it as a dependency and no part of it is
  modified at runtime. Source: https://codeberg.org/mikf/gallery-dl
- **rule34Py** (imported library, bundled in binaries) —
  GPL-3.0-only. Installed via pip (see `requirements.txt`); the
  corresponding source is the upstream rule34Py release within the
  range pinned there, plus this repository.
  https://pypi.org/project/rule34Py/
- **nomacs** (GPL-3.0-or-later, https://github.com/nomacs/nomacs,
  v3.22.6 commit 15949b7) — manipulator formulas, PaintPlugin
  annotation modes, and the batch profile model ported into
  `core/adjust_ops.py`, `core/edit_ops.py`, and `core/batch_ops.py`
  with upstream copyright headers in each file; full record in
  [NOTICE.md](NOTICE.md). Its bundled third-party components
  (exiv2, LibRaw, libqpsd, QuaZip, Breeze) are not included.
- **kwin-effects-glass** (GPL-3.0,
  https://github.com/4v3ngR/kwin-effects-glass) — the viewer glass
  recipe in `web/css/shell.css` is a translation of its default
  parameters into CSS; no shader or source code was copied. Full
  attribution record in [NOTICE.md](NOTICE.md).

## Bundled web assets

- **Socket.IO client** (`web/vendor/socket.io.min.js`, v4.7.5,
  Copyright 2014-2024 Guillermo Rauch) — MIT License, as stated in
  the file header.
- **Inter** and **Source Code Pro** fonts (`web/vendor/fonts/`) —
  SIL Open Font License 1.1 (https://openfontlicense.org), as
  recorded in the font files themselves.
- **Streamline icons** (`web/icons/*.svg`) — Streamline
  (https://streamlinehq.com) icons, used under the Streamline free
  license terms with this attribution; each file carries its
  Streamline source comment.
- **ThumbHash** algorithm (MIT, Evan Wallace) — reimplemented in
  `core/thumbhash.py` / `web/js/thumbhash.js` from the specification.
- **TanStack Virtual** (MIT) — design reference for the gallery
  virtualizer in `web/js/virtual-grid.js`; own implementation.

## Python dependencies

Runtime dependencies are declared in `requirements.txt` (desktop),
`requirements.docker.txt` (headless image), and
`requirements-optional.txt` (optional native engines). Each package
remains under its own license, and its license text ships with the
package distribution (pip metadata / wheel license files, collected
into frozen builds where applicable). In particular:

- Flask, Flask-SocketIO, simple-websocket, requests, urllib3,
  python-dotenv, Pillow, aiohttp, curl-cffi, twscrape, httpx,
  pillow-jxl-plugin, loguru, orjson, PySocks, and pywebview are
  permissively licensed (MIT/BSD/Apache-2.0 family; see each
  package's metadata for the exact terms).
- Optional engines: **pyvips** (MIT) binding to **libvips**
  (LGPL-2.1-or-later, dynamically linked at runtime;
  https://github.com/libvips/libvips), **imagecodecs**
  (BSD-3-Clause) with bundled codec libraries including libultrahdr
  (Apache-2.0), libjxl (BSD-3), libheif (LGPL-3.0, dynamic), and
  OpenEXR (BSD-3), and **NumPy** (BSD-3-Clause). See the wheels'
  license files for full texts.
- The Docker image is built on `python:3.12-slim` (PSF License) with
  ffmpeg (LGPL/GPL depending on build; Debian package) and tini
  (MIT) from Debian.
- Windows installers bundle the Microsoft Visual C++ Redistributable
  under Microsoft's redistributable terms; it is not part of Rem-Dl.

## Design references (no code copied)

Gwenview, Hydrus, Grabber, and other desktop viewers were studied
as design/technique references. Where a technique was translated
rather than copied, the source file says so and
[NOTICE.md](NOTICE.md) records it.

## Ported code (GPL)

- **ImageGlass** (GPL-3.0-only, https://github.com/d2phap/ImageGlass,
  commit 14efc11; Copyright (C) 2010-2027 DUONG DIEU PHAP) — logic
  ported into `core/display_thumb.py` (thumbnail LRU),
  `core/atomic_io.py` (save staging/promote),
  `core/optional_engines.py` (codec registry/decline),
  `web/js/viewer.js` (HDR tone curves), `core/folder_watch.py`,
  `core/motion_photo.py`, `core/print_pdf.py`,
  `web/js/viewer-tools.js` (slideshow pause), `core/lossless.py`.
  Full record in [NOTICE.md](NOTICE.md); each file carries the
  upstream copyright header. No trademarks, Pro/licensing code,
  Avalonia or Skia code used.
