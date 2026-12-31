# Third-party notices

Rem-Dl is GPL-3.0-licensed. Optional components, when installed by the user:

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
  copied (GPL/AGPL projects were design references only).
- **kwin-effects-glass** (GPL-3.0, https://github.com/4v3ngR/kwin-effects-glass):
  the viewer glass recipe in `web/css/shell.css` is a translation of its
  default parameters into CSS — blur strength 6/15 with finetune 3
  (dual-Kawase kernel sigma ≈ 15px → `blur(15px)`), saturation
  compensation 1.18 + 0.13·0.89 ≈ 1.30, brightness/contrast 1.0, tint as
  a separate fill layer, 1.9px rim with top-right/bottom-left specular
  corners, and additive deband noise ≈ +0.8%. No shader or source code
  was copied; values were re-derived for CSS `backdrop-filter` (which
  cannot reproduce the shader's luma-gated saturation or refraction).
  Adopted at the project owner's direction (Hanekawa, 2026-12-31
  10:34 Tehran: "the license is now gpl 3"); Rem-Dl is GPL-3.0-only
  and this entry is the attribution record for the translated recipe.
