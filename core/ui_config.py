"""UI config validation, extracted from the /api/ui_config route.

The frontend POSTs partial patches, so unknown keys are dropped silently
(never persisted) instead of rejecting the save; known keys are
type-checked so a malformed value cannot persist and break the UI on
every load (e.g. wallpapers=null crashed Object.keys in script.js).
gallery_roots is deliberately NOT allowlisted: it is managed only by
/api/gallery/roots, whose confinement checks this route would bypass.
"""

import math

from core.theme_packs import validate_theme_config as _validate_theme_config

PERFORMANCE_MODES = ("lite", "full")
SURFACE_STYLES = ("frost", "glass", "solid")
THEME_MODES = ("dark", "light", "system")
DEFAULT_SURFACE_STYLE = "frost"


def _is_str_dict(value, leaf_ok):
    """Two-level string-leaf dict: {outer: {inner: leaf}}.

    wallpapers is {tab: {mode: filename}} and colors is
    {theme: {key: value}}, so a flat {dark: "a.jpg"} shape must fail —
    it once passed, persisted, and silently broke the UI on every
    load (wp[mode] / colors[theme][key] never resolved). Both levels
    are size-capped; leaves must satisfy leaf_ok."""
    if not isinstance(value, dict) or len(value) > 64:
        return False
    for k, inner in value.items():
        if not isinstance(k, str) or len(k) > 128:
            return False
        if not isinstance(inner, dict) or len(inner) > 64:
            return False
        for ik, v in inner.items():
            if not isinstance(ik, str) or len(ik) > 128:
                return False
            if not isinstance(v, str) or len(v) > 512 or not leaf_ok(v):
                return False
    return True


def _wallpaper_filename(v):
    # joined into a served wallpaper URL and a url('...') CSS string:
    # a bare filename only, no URL/CSS metacharacters (# ? ' " % ())
    return (len(v) <= 255 and "/" not in v and "\\" not in v
            and v not in (".", "..")
            and not any(c in v for c in "#?'\"%()")
            and all(ord(c) >= 32 and ord(c) != 127 for c in v))


def _color_value(v):
    # lands in a CSS custom property via setProperty: hex or rgb()/rgba()
    # only (Reset Colors sends rgba(...)), never arbitrary CSS text
    if v == "transparent":
        return True
    if v.startswith("#"):
        return len(v) in (4, 5, 7, 9) and all(
            c in "0123456789abcdefABCDEF" for c in v[1:])
    for prefix, parts in (("rgb(", 3), ("rgba(", 4)):
        if v.startswith(prefix) and v.endswith(")"):
            nums = [n.strip() for n in v[len(prefix):-1].split(",")]
            if len(nums) != parts:
                return False
            try:
                vals = [float(n) for n in nums]
            except ValueError:
                return False
            return (all(math.isfinite(x) for x in vals)
                    and all(0 <= x <= 255 for x in vals[:3])
                    and (parts == 3 or 0 <= vals[3] <= 1))
    return False


# full names the UI sends, plus legacy single-letter codes
_BLUR_RATINGS = {"safe", "sensitive", "questionable", "explicit",
                 "g", "s", "q", "e"}


def _blur_ratings_ok(v):
    if not isinstance(v, str) or len(v) > 128:
        return False
    tokens = v.replace(",", " ").split()
    return all(tok.lower() in _BLUR_RATINGS for tok in tokens)


def _fullscreen_key_ok(v):
    # a single space is a legitimate e.key; control chars are not
    return (isinstance(v, str) and 1 <= len(v) <= 32
            and all(ord(c) >= 32 and ord(c) != 127 for c in v))


# (key, validator, error) for every allowlisted UI config key.
# UI_CONFIG_KEYS is derived from this table so the allowlist and the
# validators can never drift apart (a key in one but not the other
# would either persist unvalidated or be silently dropped).
_CHECKS = (
    ("performance_mode", lambda v: v in PERFORMANCE_MODES,
     "Invalid visual effects mode"),
    ("surface_style", lambda v: v in SURFACE_STYLES, "Invalid surface style"),
    ("console_blur",
     lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
     and math.isfinite(v) and 0 <= v <= 30,
     "Invalid console_blur"),
    ("theme_mode", lambda v: v in THEME_MODES, "Invalid theme mode"),
    ("mute_auth_warnings", lambda v: isinstance(v, bool),
     "Invalid mute_auth_warnings"),
    ("wallpapers",
     lambda v: _is_str_dict(v, _wallpaper_filename),
     "Invalid wallpapers"),
    ("colors",
     lambda v: _is_str_dict(v, _color_value),
     "Invalid colors"),
    ("blur_ratings", _blur_ratings_ok, "Invalid blur_ratings"),
    ("gallery_blur_nsfw",
     lambda v: v in ("true", "false") or isinstance(v, bool),
     "Invalid gallery_blur_nsfw"),
    ("viewer_zoom_pct",
     lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
     and math.isfinite(v) and 0 < v <= 100,
     "Invalid viewer_zoom_pct"),
    ("fullscreen_key", _fullscreen_key_ok, "Invalid fullscreen_key"),
    ("viewer_post_sharpen", lambda v: isinstance(v, bool),
     "Invalid viewer_post_sharpen"),
    ("viewer_hdr", lambda v: isinstance(v, bool),
     "Invalid viewer_hdr"),
    ("filename_template",
     lambda v: isinstance(v, str) and len(v) <= 200
     and "/" not in v and "\\" not in v
     and all(ord(c) >= 32 and ord(c) != 127 for c in v),
     "Invalid filename_template"),
    ("zoom_persistence",
     lambda v: v in ("autofit", "keep", "per-image"),
     "Invalid zoom_persistence"),
    ("untagged_policy",
     lambda v: v in ("srgb", "p3", "adobergb"),
     "Invalid untagged_policy"),
    ("tag_blacklist_mode",
     lambda v: v in ("hide", "mark"),
     "Invalid tag_blacklist_mode"),
    ("viewer_rendering_intent",
     lambda v: v in ("relative", "perceptual"),
     "Invalid viewer_rendering_intent"),
    # Theme packs are data-only JSON; validate_theme_config reuses the
    # strict color grammar so a pack can never persist CSS text.
    ("theme_assignment",
     lambda v: _validate_theme_config({"theme_assignment": v}) is None,
     "Invalid theme_assignment"),
    ("theme_packs",
     lambda v: _validate_theme_config({"theme_packs": v}) is None,
     "Invalid theme_packs"),
    ("theme_packs_removed",
     lambda v: _validate_theme_config(
         {"theme_packs_removed": v}) is None,
     "Invalid theme_packs_removed"),
)

UI_CONFIG_KEYS = {key for key, _ok, _message in _CHECKS}


def validate_ui_config_changes(changes):
    """Return an error message, or None when the changes are acceptable."""
    if not isinstance(changes, dict):
        return "UI settings must be an object"
    for key, ok, message in _CHECKS:
        if key in changes and not ok(changes[key]):
            return message
    return None


def filter_ui_config_changes(changes):
    if not isinstance(changes, dict):
        return {}
    return {k: v for k, v in changes.items() if k in UI_CONFIG_KEYS}


def resolve_surface_style(config):
    if not isinstance(config, dict):
        return DEFAULT_SURFACE_STYLE
    style = config.get("surface_style", DEFAULT_SURFACE_STYLE)
    return style if style in SURFACE_STYLES else DEFAULT_SURFACE_STYLE


def repair_ui_config(config, defaults):
    """Repair wrong-typed known keys in a loaded config, in place.

    A hand-edited or legacy ui_config.json can carry e.g. wallpapers=null
    or theme_mode=7; validation only guarded POSTs, so the bad value was
    served on every load and broke the UI each time. Invalid known keys
    fall back to their default (or are dropped when there is none);
    gallery_roots must be a list of strings. Returns True if changed.
    """
    changed = False
    for key in list(config):
        if key == "gallery_roots":
            roots = config[key]
            if not isinstance(roots, list) or not all(
                    isinstance(r, str) for r in roots):
                config[key] = []
                changed = True
            continue
        if key not in UI_CONFIG_KEYS:
            continue
        if validate_ui_config_changes({key: config[key]}) is not None:
            if key in defaults:
                config[key] = defaults[key]
            else:
                del config[key]
            changed = True
    return changed
