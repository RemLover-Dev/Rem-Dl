# Third-party notices

Rem-Dl is GPL-3.0-only-licensed (see LICENSE). The complete
inventory of third-party code, bundled assets, and dependencies is
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md); this file is the
attribution record for optional components and design references.
Optional components, when installed by the user:

- **pyvips** (MIT) binding to **libvips** (LGPL-2.1-or-later, dynamically
  linked at runtime; source: https://github.com/libvips/libvips).
- **imagecodecs** (BSD-3-Clause) with bundled codec libraries including
  libultrahdr (Apache-2.0), libjxl (BSD-3), libheif (LGPL-3.0, dynamic),
  OpenEXR (BSD-3). See the wheel's license files for full texts.
- **ThumbHash** algorithm (MIT, Evan Wallace) — reimplemented in
  `core/thumbhash.py` / `web/js/thumbhash.js` from the specification.
- **TanStack Virtual** (MIT) design reference for the gallery
  virtualizer in `web/js/virtual-grid.js` (own implementation).
- **psd-tools** (MIT) and **rawpy** (MIT) wrapping **LibRaw**
  (LGPL-2.1-or-later / CDDL-1.0, dynamically linked by the wheel) —
  optional PSD/RAW engines used by `core/psd_raw.py` when installed.
- **nomacs** (GPL-3.0-or-later, https://github.com/nomacs/nomacs,
  version 3.22.6, commit 15949b7; Copyright (C) 2011-2016 Markus
  Diem, Stefan Fiel, Florian Kleber): manipulator formulas ported
  from `DkManipulators.cpp` / `DkManipulatorsIpl.cpp` /
  `DkImageStorage.cpp` into `core/adjust_ops.py` (hue/saturation/
  brightness, exposure/offset/gamma soft-clip LUT, auto-adjust,
  normalize, grayscale, invert, flip, threshold, blur, unsharp);
  PaintPlugin arrowhead geometry, blur-region and filled-rect modes
  ported from `plugins/PaintPlugin/src/DkPaintPlugin.cpp` into
  `core/edit_ops.py`; batch profile model (manipulator chain +
  output format/dir + dry-run preview/log) ported from
  `DkGui/DkBatch.cpp` / `DkCore/DkBatchInfo.cpp` into
  `core/batch_ops.py` (convert/copy only — no rename, no resize).
  Each file carries the full upstream copyright header. nomacs'
  bundled third-party code (exiv2, LibRaw, libqpsd, QuaZip, Breeze
  icons) is not used. Adopted at the project owner's direction
  (Hanekawa, 2026-12-31: GPL-3.0, full advantage).
- Gwenview (GPL-2.0-or-later) crop/annotate was a design reference
  for `core/edit_ops.py`; own implementation, no code copied.
- Gwenview (GPL-2.0-or-later, https://invent.kde.org/graphics/gwenview,
  master 68ddbbd) crop/annotate was a design reference for
  `core/edit_ops.py`; own implementation. Its viewer policies were
  ported in the Lane G tranche, distributed under GPL-3.0-only per
  the or-later grant: ZoomMode Autofit/KeepSame/Individual
  (`lib/zoommode.h`, Copyright 2008 Aurélien Gâteau, 2014 John
  Zaitseff; `app/viewmainpage.cpp` openUrls setup handling) →
  zoom persistence in `web/js/script.js`; SlideShow timer policy
  (`lib/slideshow.cpp`, Copyright 2007 Aurélien Gâteau: interval
  restart on manual navigation, WaitForEndOfUrl for videos, pause
  at end without looping) → `web/js/viewer-tools.js`; ThumbnailGroup
  size buckets + thumbnail generator coalescing
  (`lib/thumbnailgroup.h`, Copyright 2008 Aurélien Gâteau;
  `lib/thumbnailprovider/`, Copyright 2000-2007 Aurélien Gâteau,
  2000 David Faure) → `core/display_thumb.py`; Preloader
  supersede/downsample scheduling (`app/preloader.cpp`, Copyright
  2008 Aurélien Gâteau) → neighbor preload in `web/js/script.js`;
  SaveAllHelper attempt-all + per-item error list
  (`app/saveallhelper.cpp`, Copyright 2010 Aurélien Gâteau) →
  settings save-all in `web/js/script.js`. Policy/logic ports, no
  Qt/KDE code, names, or assets copied.
- nomacs (GPL-3.0-or-later) batch processing was a design reference
  for `core/batch_ops.py`; own implementation, no code copied.
- Hydrus/Grabber/desktop viewers were design references only; no code
  copied (GPL/AGPL projects were design references only).
- **mpv deband shader** (LGPL-2.1-or-later, by Niklas Haas / haasn,
  https://github.com/mpv-player/mpv): the debanding algorithm and its
  PRNG (mod289/permute/rand, quarter-turn neighbour averaging,
  threshold/(i*16384) gating, grain/8192 noise) ported to WebGL2 in
  `web/js/appearance.js`, parameters from the mpv-for-anime preset
  (iterations=4, threshold=35, range=16, grain=4). Final quantization
  dither is an own-generated 64x64 void-and-cluster blue-noise tile
  (Ulichney's algorithm), libplacebo-style.
- **kwin-effects-glass** (GPL-3.0, https://github.com/4v3ngR/kwin-effects-glass,
  commit a589608): shader code ported to WebGL2 in
  `web/js/glass-shader.js` — dual-Kawase down/upsample 9-tap kernels
  with luma-gated saturation compensation, the onscreen rounded-box
  SDF mask, glass SDF refraction (plain + Snell's-law IOR with RGB
  fringing), rim OKLab glow and corner speculars, OKLab saturation,
  and the additive 256x256 deband noise. Values follow its defaults
  where the existing CSS recipe already did (BlurStrength 6/15 ->
  3 iterations at offset 3.2, finetune 3 -> 0.89, saturation
  compensation 1.18 + 0.13*0.89, brightness/contrast 1.0, specular
  corners top-right/bottom-left); refraction, rim, body refraction,
  edge lighting, auto-tint and OKLab saturation, off by default
  upstream, are enabled toward the showcase end of the upstream
  slider ranges (e.g. RimWidth 32 -> 3.2px) as documented in that
  file. No new upstream code was added by that tuning. The CSS
  `backdrop-filter` glass in
  `web/css/shell.css` remains as the fallback when WebGL2 is
  unavailable. Adopted at the project owner's direction (Hanekawa,
  2026-12-31 10:34 Tehran: "the license is now gpl 3"); Rem-Dl is
  GPL-3.0-only and this entry is the attribution record for the port.
- **ImageGlass** (GPL-3.0-only, https://github.com/d2phap/ImageGlass,
  commit 14efc11; Copyright (C) 2010-2027 DUONG DIEU PHAP): logic
  ported from C#/Avalonia to Python/JS at the project owner's
  direction (Hanekawa, 2026-12-31) — ThumbnailDiskCache LRU-by-access
  eviction (`Common/Photoing/ThumbnailDiskCache.cs`) →
  `core/display_thumb.py`; SaveStaging staged save + three-strategy
  promote (`Common/Photoing/Codecs/Registry/SaveStaging.cs`) →
  `core/atomic_io.py`, used by batch convert/copy/move and edit
  export; CodecRegistry priority selection + CodecDeclinedException
  decline semantics (`Common/Photoing/Codecs/Registry/`) →
  `core/optional_engines.py`; HdrToneMapper BT.2408/Reinhard/ACES
  curves + declared-peak white level
  (`Common/Photoing/Codecs/SkiaCodecs/HdrToneMapper.cs`) →
  `web/js/viewer.js` SDR fallback; PhotoManager file-watcher policy
  (300 ms debounce/coalesce, rename handling, external-edit cache
  invalidation; `Common/Photoing/Manager/PhotoManager_FileWatcher.cs`)
  → `core/folder_watch.py` polling snapshots; LivePhotoDetector
  motion-photo detection/extraction
  (`Common/Photoing/Photos/LivePhotoDetector.cs`) →
  `core/motion_photo.py`; PrintLayoutEngine pagination/placement
  (`Common/Printing/`) → `core/print_pdf.py`; SlideshowProvider
  pause-with-remaining/countdown/sleep-guard
  (`Common/ServiceProviders/SlideshowProvider.cs`) →
  `web/js/viewer-tools.js`; LosslessCompressionTool
  only-if-smaller rule (`Tools/Builtins/LosslessCompression/`,
  MagickCodec optimizer) → `core/lossless.py`. Each file carries the
  upstream copyright header. No ImageGlass name, logo, icons, Pro/
  licensing code, Avalonia controls, or Skia plumbing used.
