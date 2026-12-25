"""UI config validation, extracted from the /api/ui_config route.

The frontend POSTs the whole loaded config back, so unknown keys are
dropped silently (never persisted) instead of rejecting the save.
gallery_roots is deliberately NOT allowlisted: it is managed only by
/api/gallery/roots, whose confinement checks this route would bypass.
"""

PERFORMANCE_MODES = ("lite", "full")
SURFACE_STYLES = ("frost", "glass", "solid")
DEFAULT_SURFACE_STYLE = "frost"

UI_CONFIG_KEYS = {
    "theme_mode", "performance_mode", "surface_style", "mute_auth_warnings",
    "wallpapers", "colors", "blur_ratings", "gallery_blur_nsfw",
    "viewer_zoom_pct", "fullscreen_key",
}


def validate_ui_config_changes(changes):
    """Return an error message, or None when the changes are acceptable."""
    if not isinstance(changes, dict):
        return "UI settings must be an object"
    if "performance_mode" in changes and changes["performance_mode"] not in PERFORMANCE_MODES:
        return "Invalid visual effects mode"
    if "surface_style" in changes and changes["surface_style"] not in SURFACE_STYLES:
        return "Invalid surface style"
    return None


def filter_ui_config_changes(changes):
    return {k: v for k, v in changes.items() if k in UI_CONFIG_KEYS}


def resolve_surface_style(config):
    style = (config or {}).get("surface_style", DEFAULT_SURFACE_STYLE)
    return style if style in SURFACE_STYLES else DEFAULT_SURFACE_STYLE
