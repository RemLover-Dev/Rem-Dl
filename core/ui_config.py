"""UI config validation, extracted from the /api/ui_config route.

The frontend POSTs partial patches, so unknown keys are dropped silently
(never persisted) instead of rejecting the save; known keys are
type-checked so a malformed value cannot persist and break the UI on
every load (e.g. wallpapers=null crashed Object.keys in script.js).
gallery_roots is deliberately NOT allowlisted: it is managed only by
/api/gallery/roots, whose confinement checks this route would bypass.
"""

PERFORMANCE_MODES = ("lite", "full")
SURFACE_STYLES = ("frost", "glass", "solid")
THEME_MODES = ("dark", "light", "system")
DEFAULT_SURFACE_STYLE = "frost"

UI_CONFIG_KEYS = {
    "theme_mode", "performance_mode", "surface_style", "mute_auth_warnings",
    "wallpapers", "colors", "blur_ratings", "gallery_blur_nsfw",
    "viewer_zoom_pct", "fullscreen_key",
}


def _is_str_dict(value, depth=1):
    if not isinstance(value, dict) or len(value) > 64:
        return False
    for k, v in value.items():
        if not isinstance(k, str) or len(k) > 128:
            return False
        if depth and isinstance(v, dict):
            if not _is_str_dict(v, depth - 1):
                return False
        elif not isinstance(v, str) or len(v) > 512:
            return False
    return True


def validate_ui_config_changes(changes):
    """Return an error message, or None when the changes are acceptable."""
    if not isinstance(changes, dict):
        return "UI settings must be an object"
    checks = (
        ("performance_mode", lambda v: v in PERFORMANCE_MODES,
         "Invalid visual effects mode"),
        ("surface_style", lambda v: v in SURFACE_STYLES, "Invalid surface style"),
        ("theme_mode", lambda v: v in THEME_MODES, "Invalid theme mode"),
        ("mute_auth_warnings", lambda v: isinstance(v, bool),
         "Invalid mute_auth_warnings"),
        ("wallpapers", _is_str_dict, "Invalid wallpapers"),
        ("colors", _is_str_dict, "Invalid colors"),
        ("blur_ratings", lambda v: isinstance(v, str) and len(v) <= 128,
         "Invalid blur_ratings"),
        ("gallery_blur_nsfw",
         lambda v: v in ("true", "false") or isinstance(v, bool),
         "Invalid gallery_blur_nsfw"),
        ("viewer_zoom_pct",
         lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
         and 0 < v <= 100,
         "Invalid viewer_zoom_pct"),
        ("fullscreen_key", lambda v: isinstance(v, str) and len(v) <= 32,
         "Invalid fullscreen_key"),
    )
    for key, ok, message in checks:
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
