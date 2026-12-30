# Third-party notices

Rem-Dl is MIT-licensed. Optional components, when installed by the user:

- **pyvips** (MIT) binding to **libvips** (LGPL-2.1-or-later, dynamically
  linked at runtime; source: https://github.com/libvips/libvips).
- **imagecodecs** (BSD-3-Clause) with bundled codec libraries including
  libultrahdr (Apache-2.0), libjxl (BSD-3), libheif (LGPL-3.0, dynamic),
  OpenEXR (BSD-3). See the wheel's license files for full texts.
- **ThumbHash** algorithm (MIT, Evan Wallace) — reimplemented in
  `core/thumbhash.py` / `web/js/thumbhash.js` from the specification.
- **TanStack Virtual** (MIT) design reference for the gallery
  virtualizer in `web/js/virtual-grid.js` (own implementation).
- Hydrus/Grabber/desktop viewers were design references only; no code
  copied (GPL/AGPL projects are ideas-only for this MIT codebase).
