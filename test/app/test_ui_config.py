from core.ui_config import (
    filter_ui_config_changes,
    resolve_surface_style,
    validate_ui_config_changes,
)


def test_surface_style_accepts_frost_glass_solid():
    for style in ("frost", "glass", "solid"):
        assert validate_ui_config_changes({"surface_style": style}) is None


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
