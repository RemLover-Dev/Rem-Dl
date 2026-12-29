"""Pixel-cap / in-process decode gate and partial settings-save merge.

Deep-read findings pinned here: display_thumb decoded untrusted images
in-process with no pixel cap when the sandboxed/ffmpeg paths failed
(JXL probe full-decodes in-process), and save_api_settings replaced
every credential with "" for fields absent from a partial payload.
"""
import os

import pytest

from core import display_thumb
from core.database import SettingsManager


# --- pixel cap -----------------------------------------------------------

def test_normal_image_allowed_inprocess(monkeypatch):
    monkeypatch.delenv("REM_DL_ALLOW_INPROCESS_DECODE", raising=False)
    assert display_thumb._inprocess_decode_allowed(6000, 4000)  # 24 MP
    assert display_thumb._inprocess_decode_allowed(16000, 10000)  # at cap


def test_over_cap_refused_without_optin(monkeypatch):
    monkeypatch.delenv("REM_DL_ALLOW_INPROCESS_DECODE", raising=False)
    assert not display_thumb._inprocess_decode_allowed(20000, 10000)  # 200 MP
    assert not display_thumb._inprocess_decode_allowed(100000, 100000)


def test_over_cap_allowed_with_explicit_optin(monkeypatch):
    monkeypatch.setenv("REM_DL_ALLOW_INPROCESS_DECODE", "1")
    assert display_thumb._inprocess_decode_allowed(20000, 10000)


def test_unknown_dims_fail_closed(monkeypatch):
    monkeypatch.delenv("REM_DL_ALLOW_INPROCESS_DECODE", raising=False)
    assert not display_thumb._inprocess_decode_allowed(0, 100)
    assert not display_thumb._inprocess_decode_allowed(None, 100)
    assert not display_thumb._inprocess_decode_allowed("x", "y")


def test_cap_matches_jxl_resources():
    from core.jxl.resources import MAX_PIXELS
    assert display_thumb.MAX_INPROCESS_PIXELS == MAX_PIXELS


# --- partial settings save ------------------------------------------------

@pytest.fixture()
def settings(tmp_path):
    return SettingsManager(str(tmp_path))


def test_partial_save_preserves_other_credentials(settings, monkeypatch):
    settings.save_api_settings({
        "rule34_api_key": "r34", "danbooru_api_key": "dan",
        "pixiv_refresh_token": "pix"})
    settings.save_api_settings({"rule34_api_key": "r34-new"})
    loaded = settings.load_api_settings()
    assert loaded["rule34_api_key"] == "r34-new"
    assert loaded["danbooru_api_key"] == "dan"
    assert loaded["pixiv_refresh_token"] == "pix"


def test_explicit_empty_clears_only_that_field(settings):
    settings.save_api_settings({"rule34_api_key": "r34", "x_username": "xu"})
    settings.save_api_settings({"rule34_api_key": ""})
    loaded = settings.load_api_settings()
    assert loaded["rule34_api_key"] == ""
    assert loaded["x_username"] == "xu"


def test_empty_payload_is_noop(settings):
    settings.save_api_settings({"gsbooru_api_key": "g"})
    settings.save_api_settings({})
    settings.save_api_settings(None)
    assert settings.load_api_settings()["gsbooru_api_key"] == "g"


def test_none_field_does_not_wipe(settings):
    settings.save_api_settings({"sanka_password": "pw"})
    settings.save_api_settings({"sanka_password": None})
    assert settings.load_api_settings()["sanka_password"] == "pw"


def test_jxl_native_decode_gate_wired():
    # Native JXL decode moved to core.jxl_fast since this cycle was
    # prepared; the cap must be checked there before Image.frombytes,
    # and display_thumb must pass it (sandboxed callers pass nothing).
    import inspect

    from core import jxl_fast

    assert "max_pixels" in inspect.signature(jxl_fast.decode_jxl_image).parameters
    src = inspect.getsource(jxl_fast.decode_jxl_image)
    assert src.index("JXL exceeds the in-process pixel cap") < src.index("Image.frombytes")
    assert "max_pixels=None if _inprocess_opt_in() else MAX_INPROCESS_PIXELS" in \
        inspect.getsource(display_thumb._jxl_display_image)
