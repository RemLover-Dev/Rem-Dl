"""Theme packs: data-only JSON themes mapped onto the existing CSS vars.

A pack names a handful of base colors; every hover/active/soft/focus/glow
state is derived here from the accent (the ImageGlass/Breeze model), never
hand-picked per theme. Theme JSON is data only: color values are parsed
against a strict grammar (hex or rgb()/rgba() with numeric channels) and
re-serialized by us, so url()/expression()/var()/script text can never
reach a CSS custom property through a pack.

The built-in default packs describe the shipped palette exactly; applying
one clears pack overrides and leaves the legacy color palette in charge,
so the default look is preserved byte-for-byte.
"""
import json
import re

FORMAT = "remdl-theme"
FORMAT_VERSION = 1

BASE_KEYS = ("accent", "accent2", "background", "surface", "text",
             "muted", "border")
REQUIRED_KEYS = ("accent", "background", "surface", "text")
TOP_KEYS = {"format", "id", "name", "author", "version", "variant",
            "description", "colors"}
VARIANTS = ("dark", "light")
MAX_CUSTOM_THEMES = 32
MAX_THEME_BYTES = 64 * 1024

_HEX_RE = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\Z")
_RGB_RE = re.compile(
    r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*"
    r"(?:,\s*(0|1|0?\.\d+)\s*)?\)\Z")
_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}\Z")
# Precompiled per variant: the pattern must never be built from the
# (user-supplied) variant string.
_ID_SUFFIX_RE = {
    "dark": re.compile(r"-dark(-\d+)?\Z"),
    "light": re.compile(r"-light(-\d+)?\Z"),
}
_VERSION_SUFFIX_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-")


def _valid_version(version):
    """1-4 dot-separated numeric parts, optional -/+ suffix.

    Parsed by hand with a hard length cap instead of a regex: the
    nested-quantifier pattern this replaces backtracked polynomially
    on long digit strings (version had no length bound)."""
    if not isinstance(version, str) or not version or len(version) > 32:
        return False
    core = version
    cut = min((i for i in (version.find("-"), version.find("+"))
               if i >= 0), default=-1)
    if cut >= 0:
        core, suffix = version[:cut], version[cut + 1:]
        if not suffix or any(c not in _VERSION_SUFFIX_CHARS
                              for c in suffix):
            return False
    parts = core.split(".")
    return 1 <= len(parts) <= 4 and all(
        part.isascii() and part.isdigit() and len(part) <= 9
        for part in parts)


def parse_color(value):
    """Strict color parse -> (r, g, b, alpha) ints/float, or None.

    Only #rgb/#rrggbb/#rrggbbaa and rgb()/rgba() with plain numeric
    channels. Named colors, hsl(), color-mix(), var(), url() and any
    other CSS text are rejected, not sanitized into shape."""
    if not isinstance(value, str) or len(value) > 32:
        return None
    value = value.strip()
    if _HEX_RE.match(value):
        h = value[1:]
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
        a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
        return (r, g, b, a)
    m = _RGB_RE.match(value)
    if m:
        r, g, b = (int(m.group(i)) for i in (1, 2, 3))
        if max(r, g, b) > 255:
            return None
        a = float(m.group(4)) if m.group(4) is not None else 1.0
        if value.startswith("rgb(") and m.group(4) is not None:
            return None
        return (r, g, b, a)
    return None


def serialize_color(rgba):
    r, g, b, a = rgba
    import math
    a = max(0.0, min(1.0, a)) if isinstance(a, (int, float)) \
        and math.isfinite(a) else 1.0
    r, g, b = (max(0, min(255, round(c))) for c in (r, g, b))
    if a >= 0.999:
        return f"#{r:02x}{g:02x}{b:02x}"
    return f"rgba({r}, {g}, {b}, {round(max(0.0, a), 3)})"


def _mix(c1, c2, t):
    """Blend c1 toward c2 by t (0..1); alpha from c1 unless c2 fades it."""
    return tuple(c1[i] + (c2[i] - c1[i]) * t for i in range(3)) + \
        (c1[3] + (c2[3] - c1[3]) * t,)


def _with_alpha(c, a):
    return (c[0], c[1], c[2], a)


def _luminance(c):
    def lin(v):
        v = v / 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2])


def contrast_ratio(c1, c2):
    l1, l2 = _luminance(c1), _luminance(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _pole(c):
    """Black or white, whichever reads on c."""
    black, white = (0, 0, 0, 1.0), (255, 255, 255, 1.0)
    return black if contrast_ratio(c, black) >= contrast_ratio(c, white) \
        else white


def slugify(name, variant):
    slug = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")
    slug = (slug or "theme")[:48].strip("-") or "theme"
    return f"{slug}-{variant}"


def unique_theme_id(base_id, taken):
    """base_id, or base_id-2, -3, ... — the first id not in taken.

    Distinct names slugify to the same id ("Mine!" / "Mine?", or a
    custom "Rem Pink" vs the built-in); without disambiguation the
    later pack shadowed the earlier one and deleting either deleted
    both."""
    if base_id not in taken:
        return base_id
    n = 2
    while f"{base_id}-{n}" in taken:
        n += 1
    return f"{base_id}-{n}"


def validate_theme(obj):
    """(normalized_theme | None, errors, warnings).

    Errors are hard failures with the offending path named; contrast and
    variant/luminance mismatches are warnings (the pack still imports,
    the user is told). Unknown keys are errors, not silently dropped:
    a pack that thinks it set something we ignore is a broken pack."""
    errors, warnings = [], []
    if not isinstance(obj, dict):
        return None, ["theme must be a JSON object"], warnings
    for key in sorted(set(obj) - TOP_KEYS):
        errors.append(f"unknown key: {key}")
    if obj.get("format", FORMAT) != FORMAT:
        errors.append(f"format must be {FORMAT!r}")
    name = obj.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 80 \
            or any(ord(c) < 32 or ord(c) == 127 for c in name):
        errors.append("name must be a non-empty string (max 80 chars)")
        name = ""
    author = obj.get("author", "")
    if not isinstance(author, str) or len(author) > 80:
        errors.append("author must be a string (max 80 chars)")
        author = ""
    description = obj.get("description", "")
    if not isinstance(description, str) or len(description) > 240:
        errors.append("description must be a string (max 240 chars)")
        description = ""
    version = obj.get("version", "1.0.0")
    if not _valid_version(version):
        errors.append("version must look like 1.0.0")
        version = "1.0.0"
    variant = obj.get("variant")
    if variant not in VARIANTS:
        errors.append("variant must be 'dark' or 'light'")
        variant = "dark"
    # An explicit id (written back on import/export so a disambiguated
    # pack keeps its identity) must be a plain slug for this variant.
    explicit_id = obj.get("id")
    if explicit_id is not None and (
            not isinstance(explicit_id, str)
            or not _ID_RE.match(explicit_id)
            or not _ID_SUFFIX_RE[variant].search(explicit_id)):
        errors.append("id must be a slug ending in the variant")
        explicit_id = None
    colors_in = obj.get("colors")
    if not isinstance(colors_in, dict):
        errors.append("colors must be an object")
        colors_in = {}
    for key in sorted(set(colors_in) - set(BASE_KEYS)):
        errors.append(f"unknown color key: colors.{key}")
    parsed = {}
    for key in BASE_KEYS:
        if key not in colors_in:
            if key in REQUIRED_KEYS:
                errors.append(f"missing required color: colors.{key}")
            continue
        rgba = parse_color(colors_in[key])
        if rgba is None:
            errors.append(
                f"colors.{key} is not a plain hex/rgb color: "
                f"{str(colors_in[key])[:40]!r}")
        else:
            parsed[key] = rgba
    if errors:
        return None, errors, warnings
    # Optional bases derive from the required ones.
    parsed.setdefault("accent2", parsed["accent"])
    parsed.setdefault("muted", _mix(parsed["text"], parsed["background"], 0.45))
    parsed.setdefault("border", _with_alpha(parsed["text"], 0.2))
    bg_lum = _luminance(parsed["background"])
    if variant == "dark" and bg_lum > 0.35:
        warnings.append("variant is dark but background is light")
    if variant == "light" and bg_lum < 0.2:
        warnings.append("variant is light but background is dark")
    for fg, bg, floor, label in (
            ("text", "background", 4.5, "text on background"),
            ("text", "surface", 4.5, "text on surface"),
            ("muted", "background", 3.0, "muted on background"),
            ("accent", "background", 3.0, "accent on background")):
        ratio = contrast_ratio(parsed[fg], parsed[bg])
        if ratio < floor:
            warnings.append(
                f"low contrast: {label} is {ratio:.2f}:1 "
                f"(aim for {floor}:1)")
    theme = {
        "format": FORMAT,
        "id": explicit_id or slugify(name, variant),
        "name": name.strip(),
        "author": author.strip(),
        "version": version,
        "variant": variant,
        "description": description.strip(),
        "colors": {k: serialize_color(parsed[k]) for k in BASE_KEYS},
    }
    return theme, [], warnings


def derive_css_vars(theme):
    """Base colors -> the app's CSS custom properties + derived states.

    Hover/active/soft/focus/glow all derive from accent by fixed steps
    (hover tint toward the pole, pressed further, soft/glow as alpha),
    matching the color-mix steps already used across shell.css."""
    c = {k: parse_color(v) for k, v in theme["colors"].items()}
    dark = theme["variant"] == "dark"
    pole = (255, 255, 255, 1.0) if dark else (0, 0, 0, 1.0)
    accent, accent2 = c["accent"], c["accent2"]
    hover = _mix(accent, pole, 0.16)
    active = _mix(accent, pole, 0.28) if dark else _mix(accent, pole, 0.18)
    vars_ = {
        "--title-color": serialize_color(accent),
        "--accent-color": serialize_color(accent2),
        "--text-color": serialize_color(c["text"]),
        "--tab-text": serialize_color(c["text"]),
        "--muted": serialize_color(c["muted"]),
        "--bg": serialize_color(c["background"]),
        "--surface": serialize_color(c["surface"]),
        "--surface-2": serialize_color(_mix(c["surface"], c["text"], 0.05)),
        "--surface-3": serialize_color(_mix(c["surface"], c["text"], 0.11)),
        "--border-color": serialize_color(c["border"]),
        "--line": serialize_color(_with_alpha(c["border"], min(c["border"][3], 0.14))
                                  if c["border"][3] < 1 else
                                  _mix(c["border"], c["background"], 0.55)),
        "--panel-bg": serialize_color(_with_alpha(c["surface"], 0.82)),
        "--input-bg": serialize_color(_with_alpha(
            _mix(c["background"], c["text"], 0.04), 0.7 if dark else 0.6)),
        "--tab-active-bg": serialize_color(_with_alpha(accent, 0.18)),
        "--btn-start-bg": serialize_color(accent),
        "--btn-start-text": serialize_color(_pole(accent)),
        "--btn-stop-bg": serialize_color(accent2),
        "--btn-stop-text": serialize_color(_pole(accent2)),
        # Derived accent states (new tokens; components adopt gradually).
        "--accent-hover": serialize_color(hover),
        "--accent-active": serialize_color(active),
        "--accent-soft": serialize_color(_with_alpha(accent, 0.14)),
        "--accent-pressed": serialize_color(_with_alpha(accent, 0.25)),
        "--focus-ring": serialize_color(accent),
        "--accent-glow": serialize_color(_with_alpha(accent, 0.35)),
    }
    # Gallery/letterbox are deliberately absent: they stay solid black
    # under every pack (shell.css pins #galleryGrid/.gallery-viewer).
    return vars_


def _builtin(id_, name, variant, colors, description=""):
    theme, errors, _ = validate_theme({
        "format": FORMAT, "name": name, "author": "Rem-Dl",
        "version": "1.0.0", "variant": variant,
        "description": description, "colors": colors})
    assert not errors, (id_, errors)
    theme["id"] = id_
    theme["builtin"] = True
    return theme


# Default packs mirror the shipped CSS/ui_config palette exactly.
BUILTIN_THEMES = [
    _builtin("rem-default-dark", "Rem Default", "dark", {
        "accent": "#00d2d3", "accent2": "#ff9ff3", "background": "#0b0e14",
        "surface": "#11151f", "text": "#ffffff", "muted": "#98a2b8",
        "border": "rgba(255, 255, 255, 0.2)"},
        "The shipped look; the color palette stays in charge."),
    _builtin("rem-default-light", "Rem Default", "light", {
        "accent": "#004d4d", "accent2": "#a0008a", "background": "#eef0f4",
        "surface": "#f7f8fa", "text": "#1a1a2e", "muted": "#5b6577",
        "border": "rgba(0, 0, 0, 0.15)"},
        "The shipped light look; the color palette stays in charge."),
    _builtin("rem-pink-dark", "Rem Pink", "dark", {
        "accent": "#ff5fa2", "accent2": "#ff9ff3", "background": "#120a12",
        "surface": "#1c111c", "text": "#fff5f9", "muted": "#c9a7ba",
        "border": "rgba(255, 159, 243, 0.22)"},
        "Pink accent on a plum-black shell."),
    _builtin("rem-pink-light", "Rem Pink", "light", {
        "accent": "#c2185b", "accent2": "#8e24aa", "background": "#fdf2f7",
        "surface": "#ffffff", "text": "#2b1220", "muted": "#7a5568",
        "border": "rgba(194, 24, 91, 0.18)"},
        "Pink accent, light shell."),
    _builtin("midnight-blue-dark", "Midnight Blue", "dark", {
        "accent": "#5aa9ff", "accent2": "#8be9fd", "background": "#0a0f1e",
        "surface": "#111a30", "text": "#eef4ff", "muted": "#93a7c9",
        "border": "rgba(138, 180, 255, 0.2)"}),
    _builtin("forest-dark", "Forest", "dark", {
        "accent": "#4ade80", "accent2": "#facc15", "background": "#0a120c",
        "surface": "#122016", "text": "#eef7ee", "muted": "#9db8a4",
        "border": "rgba(134, 239, 172, 0.18)"}),
    _builtin("amber-dark", "Amber", "dark", {
        "accent": "#f5a623", "accent2": "#ff7a59", "background": "#140e06",
        "surface": "#201607", "text": "#fff7e8", "muted": "#c4a97e",
        "border": "rgba(245, 166, 35, 0.2)"}),
    _builtin("high-contrast-dark", "High Contrast", "dark", {
        "accent": "#ffff00", "accent2": "#00ffff", "background": "#000000",
        "surface": "#0a0a0a", "text": "#ffffff", "muted": "#e8e8e8",
        "border": "#ffffff"}),
    _builtin("high-contrast-light", "High Contrast", "light", {
        "accent": "#0000cc", "accent2": "#990099", "background": "#ffffff",
        "surface": "#ffffff", "text": "#000000", "muted": "#222222",
        "border": "#000000"}),
    _builtin("paper-light", "Paper", "light", {
        "accent": "#b45309", "accent2": "#0f766e", "background": "#faf6ef",
        "surface": "#fffdf8", "text": "#292019", "muted": "#6f6154",
        "border": "rgba(41, 32, 25, 0.16)"}),
]
BUILTIN_BY_ID = {t["id"]: t for t in BUILTIN_THEMES}
DEFAULT_ASSIGNMENT = {"dark": "rem-default-dark", "light": "rem-default-light"}


def public_theme(theme):
    """Theme + derived vars for the API/UI (swatches + live apply)."""
    out = dict(theme)
    out["css_vars"] = derive_css_vars(theme)
    out["is_default"] = theme["id"] in DEFAULT_ASSIGNMENT.values()
    return out


def removed_theme_ids(config):
    """Ids the user removed (built-ins hide; customs delete outright)."""
    raw = config.get("theme_packs_removed") \
        if isinstance(config, dict) else None
    if not isinstance(raw, list):
        return []
    return [i for i in raw[:64]
            if isinstance(i, str) and _ID_RE.match(i)]


def visible_builtins(config):
    removed = set(removed_theme_ids(config))
    return [t for t in BUILTIN_THEMES if t["id"] not in removed]


def resolve_assignment(config):
    """{dark: theme, light: theme} from ui_config, defaults on any doubt."""
    custom = {}
    raw = config.get("theme_packs") if isinstance(config, dict) else None
    if isinstance(raw, list):
        # Built-in ids are taken first: a custom pack slugifying to
        # one gets a suffix instead of shadowing / being shadowed.
        taken = set(BUILTIN_BY_ID)
        for item in raw[:MAX_CUSTOM_THEMES]:
            theme, errors, _ = validate_theme(item) \
                if isinstance(item, dict) else (None, ["bad"], [])
            if theme and not errors:
                theme["builtin"] = False
                theme["id"] = unique_theme_id(theme["id"], taken)
                taken.add(theme["id"])
                custom[theme["id"]] = theme
    assignment = config.get("theme_assignment") \
        if isinstance(config, dict) else None
    if not isinstance(assignment, dict):
        assignment = {}
    removed = set(removed_theme_ids(config))
    resolved = {}
    for variant in VARIANTS:
        tid = assignment.get(variant, DEFAULT_ASSIGNMENT[variant])
        theme = BUILTIN_BY_ID.get(tid) or custom.get(tid)
        # Any pack may serve either slot (user picks D/L); a removed
        # or unknown pack falls back to that slot's default look.
        if theme is None or tid in removed:
            theme = BUILTIN_BY_ID[DEFAULT_ASSIGNMENT[variant]]
        resolved[variant] = theme
    return resolved, custom


def validate_theme_config(config):
    """ui_config gate for theme_packs/theme_assignment. Error str or None."""
    if "theme_assignment" in config:
        a = config["theme_assignment"]
        if not isinstance(a, dict) or set(a) - set(VARIANTS) or \
                any(not isinstance(v, str) or not _ID_RE.match(v)
                    for v in a.values()):
            return "Invalid theme_assignment"
    if "theme_packs_removed" in config:
        removed = config["theme_packs_removed"]
        if not isinstance(removed, list) or len(removed) > 64 or \
                any(not isinstance(v, str) or not _ID_RE.match(v)
                    for v in removed):
            return "Invalid theme_packs_removed"
    if "theme_packs" in config:
        packs = config["theme_packs"]
        if not isinstance(packs, list) or len(packs) > MAX_CUSTOM_THEMES:
            return "Invalid theme_packs"
        for item in packs:
            # The per-pack byte cap applies here too: writing packs
            # through ui_config must not bypass MAX_THEME_BYTES.
            try:
                size = len(json.dumps(item).encode("utf-8"))
            except (TypeError, ValueError):
                return "Invalid theme pack: not JSON data"
            if size > MAX_THEME_BYTES:
                return "Invalid theme pack: theme file too large"
            _theme, errors, _w = validate_theme(item)
            if errors:
                return f"Invalid theme pack: {errors[0]}"
    return None
