from core.ui_config import (
    filter_ui_config_changes,
    resolve_surface_style,
    validate_ui_config_changes,
)


def test_surface_style_accepts_frost_glass_solid():
    for style in ("frost", "glass", "solid"):
        assert validate_ui_config_changes({"surface_style": style}) is None


def test_console_opacity_range():
    assert validate_ui_config_changes({"console_opacity": 62}) is None
    assert validate_ui_config_changes({"console_opacity": 10}) is None
    assert validate_ui_config_changes({"console_opacity": 100}) is None
    assert validate_ui_config_changes({"console_opacity": 9}) is not None
    assert validate_ui_config_changes({"console_opacity": 101}) is not None
    assert validate_ui_config_changes({"console_opacity": True}) is not None


def test_console_blur_range():
    assert validate_ui_config_changes({"console_blur": 0}) is None
    assert validate_ui_config_changes({"console_blur": 12}) is None
    assert validate_ui_config_changes({"console_blur": 30}) is None
    assert validate_ui_config_changes({"console_blur": -1}) is not None
    assert validate_ui_config_changes({"console_blur": 31}) is not None
    assert validate_ui_config_changes({"console_blur": True}) is not None


def test_surface_style_rejects_unknown():
    assert validate_ui_config_changes({"surface_style": "neon"}) == "Invalid surface style"


def test_non_object_rejected():
    assert validate_ui_config_changes(None) == "UI settings must be an object"
    assert validate_ui_config_changes([1]) == "UI settings must be an object"


def test_filter_drops_unknown_and_gallery_roots():
    changes = {"surface_style": "glass", "gallery_roots": ["/etc"], "evil": 1}
    assert filter_ui_config_changes(changes) == {"surface_style": "glass"}


def test_resolve_surface_style_defaults_to_frost():
    assert resolve_surface_style({}) == "frost"
    assert resolve_surface_style({"surface_style": "bogus"}) == "frost"
    assert resolve_surface_style({"surface_style": "solid"}) == "solid"
    assert resolve_surface_style(None) == "frost"


def test_ui_config_leaf_values_are_shape_checked():
    from core.ui_config import validate_ui_config_changes as validate
    # shapes the frontend actually sends, incl. Reset Colors rgba()
    assert validate({"colors": {"dark": {"title": "#00d2d3",
                                         "tab_hover_bg": "rgba(255, 255, 255, 0.15)"}}}) is None
    assert validate({"wallpapers": {"gallery": {"dark": "wp1.jpg"}}}) is None
    assert validate({"blur_ratings": "questionable explicit"}) is None
    assert validate({"blur_ratings": ""}) is None
    assert validate({"fullscreen_key": " "}) is None  # space is a real e.key
    # injection / traversal / junk shapes
    assert validate({"colors": {"dark": {"title": "red; } body { display:none"}}})
    assert validate({"colors": {"dark": {"title": "url(javascript:x)"}}})
    assert validate({"wallpapers": {"gallery": {"dark": "../secret.png"}}})
    assert validate({"wallpapers": {"gallery": {"dark": "a/b.png"}}})
    assert validate({"blur_ratings": "explicit everything"})
    assert validate({"fullscreen_key": ""})
    assert validate({"fullscreen_key": "F11\x00"})


def test_flat_wallpapers_and_colors_rejected():
    # the UI reads wallpapers[tab][mode] and colors[theme][key]; a flat
    # shape used to pass validation, persist, and silently break the UI
    from core.ui_config import validate_ui_config_changes as validate
    assert validate({"wallpapers": {"dark": "a.jpg"}}) == "Invalid wallpapers"
    assert validate({"wallpapers": {"Main": "a.jpg"}}) == "Invalid wallpapers"
    assert validate({"colors": {"title": "#ffffff"}}) == "Invalid colors"
    assert validate({"colors": {"dark": "#ffffff"}}) == "Invalid colors"
    # nested and empty shapes the frontend actually sends still pass
    assert validate({"wallpapers": {}}) is None
    assert validate({"wallpapers": {"Main": {}}}) is None
    assert validate({"colors": {"dark": {}}}) is None
    # single-letter blur codes the JS now maps stay valid server-side
    assert validate({"blur_ratings": "g s q e"}) is None


def test_wallpaper_filename_rejects_url_css_metachars():
    # the name is joined into a served URL and a url('...') CSS string
    for bad in ("a#b.jpg", "a?b.jpg", "a'b.jpg", 'a"b.jpg',
                "a%b.jpg", "a(b).jpg", "a/b.jpg"):
        changes = {"wallpapers": {"Main": {"dark": bad}}}
        assert validate_ui_config_changes(changes) == "Invalid wallpapers", bad
    ok = {"wallpapers": {"Main": {"dark": "Rem_Main_d.jpg"}}}
    assert validate_ui_config_changes(ok) is None


def test_viewer_post_sharpen_bool_only():
    assert validate_ui_config_changes({"viewer_post_sharpen": True}) is None
    assert validate_ui_config_changes({"viewer_post_sharpen": False}) is None
    assert validate_ui_config_changes({"viewer_post_sharpen": "true"}) == \
        "Invalid viewer_post_sharpen"
    assert filter_ui_config_changes({"viewer_post_sharpen": True}) == \
        {"viewer_post_sharpen": True}



def test_ui_config_keys_derived_from_checks():
    # allowlist and validators are one table: every allowlisted key
    # validates, and filtering keeps exactly the allowlisted keys
    from core.ui_config import _CHECKS, UI_CONFIG_KEYS

    assert UI_CONFIG_KEYS == {key for key, _ok, _msg in _CHECKS}
    assert len(UI_CONFIG_KEYS) == len(_CHECKS)  # no duplicated key rows
    assert "gallery_roots" not in UI_CONFIG_KEYS
