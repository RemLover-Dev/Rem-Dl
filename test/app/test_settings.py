import os
import shutil
import tempfile

import pytest

from core.database import SettingsManager


class TestSettingsManager:
    @pytest.fixture
    def settings_env(self):
        # Create a temporary directory for tests
        test_dir = tempfile.mkdtemp()
        manager = SettingsManager(test_dir)
        yield manager
        # Clean up
        shutil.rmtree(test_dir)

    def test_default_config_loading(self, settings_env):
        assert settings_env.get("api_timeout") == 10
        assert settings_env.get("retry_wait") == 5
        assert settings_env.get("anti_ban_pause") == 3.0
        assert settings_env.get("download_retries") == 3

    def test_rate_limit_defaults_to_four(self, tmp_path, monkeypatch):
        # each ISP has a different cap — user-editable, default 4 req/s
        monkeypatch.delenv("REQ_RATE_LIMIT", raising=False)
        assert SettingsManager(str(tmp_path)).get("req_rate_limit") == 4

    def test_rate_limit_updates_live_and_persists(self, settings_env, monkeypatch):
        monkeypatch.setenv("REQ_RATE_LIMIT", "4")
        settings_env.update({"req_rate_limit": "7"})
        settings_env.save_config()
        # applied live (no restart) and written to .env for the next boot
        assert os.environ["REQ_RATE_LIMIT"] == "7"
        with open(settings_env._env_path(), encoding="utf-8") as f:
            assert "REQ_RATE_LIMIT='7'" in f.read()

    def test_update_config(self, settings_env):
        settings_env.update({"api_timeout": 20})
        assert settings_env.get("api_timeout") == 20
        # Check it didn't update something else
        assert settings_env.get("retry_wait") == 5

    def test_save_and_load_api_settings(self, settings_env):
        api_data = {
            "rule34_api_key": "test_r34_key",
            "gelbooru_api_key": "test_gel_key",
            "pixiv_refresh_token": "test_pixiv_token",
            "gsbooru_api_key": "test_gs_key"
        }
        
        # Save settings
        settings_env.save_api_settings(api_data)
        
        # Load settings and verify
        loaded = settings_env.load_api_settings()
        assert loaded.get("rule34_api_key") == "test_r34_key"
        assert loaded.get("gelbooru_api_key") == "test_gel_key"
        assert loaded.get("pixiv_refresh_token") == "test_pixiv_token"
        assert loaded.get("gsbooru_api_key") == "test_gs_key"

    def test_secrets_persist_in_env_file_and_env_wins(self, settings_env):
        # keys must survive an app restart -> written to .env
        settings_env.save_api_settings({"rule34_api_key": "sekrit",
                                        "konachan_login": "alice",
                                        "pixiv_cookie": "legacy-cookie"})
        with open(settings_env._env_path(), encoding="utf-8") as f:
            content = f.read()
        assert "RULE34_API_KEY='sekrit'" in content
        assert "PIXIV_COOKIE='legacy-cookie'" in content
        assert "KONACHAN_USERNAME='alice'" in content
        # runtime env wins over file values
        os.environ["KONACHAN_USERNAME"] = "envuser"
        try:
            assert settings_env.load_api_settings()["konachan_login"] == "envuser"
        finally:
            del os.environ["KONACHAN_USERNAME"]


def test_jxl_settings_defaults(tmp_path):
    monkey = __import__("pytest").MonkeyPatch()
    monkey.delenv("AUTO_CONVERT_JXL", raising=False)
    monkey.delenv("JXL_EFFORT", raising=False)
    manager = SettingsManager(str(tmp_path))
    assert manager.get("auto_convert_jxl") is False
    assert manager.get("jxl_effort") == 5
    monkey.undo()


def test_jxl_effort_coerced_on_update(tmp_path):
    manager = SettingsManager(str(tmp_path))
    manager.update({"jxl_effort": "77"})
    assert manager.get("jxl_effort") == 9
    manager.update({"jxl_effort": "abc"})
    assert manager.get("jxl_effort") == 9
    manager.update({"jxl_effort": 1})
    assert manager.get("jxl_effort") == 1
    manager.update({"jxl_effort": "3"})
    assert manager.get("jxl_effort") == 3


def test_jxl_settings_saved_to_env(tmp_path):
    manager = SettingsManager(str(tmp_path))
    manager.update({"auto_convert_jxl": True, "jxl_effort": 7})
    manager.save_config()
    text = open(manager._env_path(), encoding="utf-8").read()  # conftest redirects .env to a session dir
    assert "AUTO_CONVERT_JXL='true'" in text
    assert "JXL_EFFORT='7'" in text


def test_malformed_numeric_env_falls_back_to_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("API_TIMEOUT", "ten")
    monkeypatch.setenv("RETRY_WAIT", "soon")
    monkeypatch.setenv("ANTI_BAN_PAUSE", "eventually")
    monkeypatch.setenv("DOWNLOAD_RETRIES", "")
    monkeypatch.setenv("REQ_RATE_LIMIT", "fast")
    monkeypatch.setenv("JXL_EFFORT", "max")
    manager = SettingsManager(str(tmp_path))
    assert manager.get("api_timeout") == 10
    assert manager.get("retry_wait") == 5
    assert manager.get("anti_ban_pause") == 3.0
    assert manager.get("download_retries") == 3
    assert manager.get("req_rate_limit") == 4
    assert manager.get("jxl_effort") == 5


def test_update_rejects_junk_and_coerces_types(tmp_path):
    manager = SettingsManager(str(tmp_path))
    manager.update({"api_timeout": "ten", "retry_wait": None, "download_retries": True})
    assert manager.get("api_timeout") == 10  # unchanged, not "ten"
    assert manager.get("retry_wait") == 5
    assert manager.get("download_retries") == 3
    manager.update({"api_timeout": "25", "anti_ban_pause": "1.5", "verify_tls": "1"})
    assert manager.get("api_timeout") == 25
    assert manager.get("anti_ban_pause") == 1.5
    assert manager.get("verify_tls") is True


def test_tls_verification_is_on_by_default_and_opt_out(tmp_path, monkeypatch):
    monkeypatch.delenv("VERIFY_TLS", raising=False)
    assert SettingsManager(str(tmp_path)).get("verify_tls") is True
    for spelling in ("true", "1", "yes", "on"):
        monkeypatch.setenv("VERIFY_TLS", spelling)
        assert SettingsManager(str(tmp_path)).get("verify_tls") is True, spelling
    for spelling in ("false", "0", "no", "off"):
        monkeypatch.setenv("VERIFY_TLS", spelling)
        assert SettingsManager(str(tmp_path)).get("verify_tls") is False, spelling
    # junk is not an opt-out: a typo must never silently disable TLS checks
    monkeypatch.setenv("VERIFY_TLS", "junk")
    assert SettingsManager(str(tmp_path)).get("verify_tls") is True


# --- req_rate_limit: user pacing budget, fail-safe ---------------------------
# Semantics: default 4 req/s; any finite positive value the user sets is
# honored exactly (cap 10000). 0/negative/junk/non-finite are refused —
# never stored — because the pacing gate reads <= 0 as "no pacing" and
# a bad value must not silently disable it. There is no unlimited
# setting; the UI shows the stored value faithfully.

@pytest.mark.parametrize("value", [4, 2.5, 7, "2.5", 0.5])
def test_rate_limit_user_value_round_trips(tmp_path, monkeypatch, value):
    monkeypatch.setenv("REQ_RATE_LIMIT", "4")
    manager = SettingsManager(str(tmp_path))
    manager.update({"req_rate_limit": value})
    assert manager.get("req_rate_limit") == float(value)
    manager.save_config()
    # live env (the pacing gate reads it) + .env for the next boot
    assert float(os.environ["REQ_RATE_LIMIT"]) == float(value)
    with open(manager._env_path(), encoding="utf-8") as f:
        assert f"REQ_RATE_LIMIT='{manager.get('req_rate_limit')}'" in f.read()
    # reload from the saved environment
    assert SettingsManager(str(tmp_path)).get("req_rate_limit") == float(value)


@pytest.mark.parametrize("bad", ["junk", "", "nan", "inf", "-inf", 0, "0",
                                 -1, "-2.5", float("nan"), float("inf"),
                                 True, None, [4]])
def test_rate_limit_invalid_update_keeps_previous(tmp_path, monkeypatch, bad):
    monkeypatch.setenv("REQ_RATE_LIMIT", "4")
    manager = SettingsManager(str(tmp_path))
    manager.update({"req_rate_limit": 2.5})
    manager.update({"req_rate_limit": bad})
    assert manager.get("req_rate_limit") == 2.5
    manager.save_config()
    assert os.environ["REQ_RATE_LIMIT"] == "2.5"


@pytest.mark.parametrize("env", ["junk", "", "0", "-3", "nan", "inf", "-inf"])
def test_rate_limit_invalid_env_defaults_to_four(tmp_path, monkeypatch, env):
    monkeypatch.setenv("REQ_RATE_LIMIT", env)
    assert SettingsManager(str(tmp_path)).get("req_rate_limit") == 4


@pytest.mark.parametrize("env,expected", [("2.5", 2.5), ("7", 7),
                                          ("0.5", 0.5), ("20000", 10000)])
def test_rate_limit_env_value_honored_and_capped(tmp_path, monkeypatch,
                                                 env, expected):
    monkeypatch.setenv("REQ_RATE_LIMIT", env)
    assert SettingsManager(str(tmp_path)).get("req_rate_limit") == expected


def test_rate_limit_ui_wiring_shows_stored_value():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    html = (root / "web/index.html").read_text(encoding="utf-8")
    script = (root / "web/js/script.js").read_text(encoding="utf-8")
    # input aligned with the backend: positive, fractional allowed,
    # same 10000 cap, default 4
    assert 'id="reqRateLimit" value="4" min="0.1" max="10000" step="any"' in html
    # load must not hide a stored value behind `|| 4`
    assert "config.req_rate_limit || 4" not in script
    assert "Number(config.req_rate_limit)" in script
    # save validates instead of storing the raw input string
    assert 'globalNetConfig.req_rate_limit = document.getElementById("reqRateLimit").value' not in script
    assert "Number.isFinite(_rrl) && _rrl > 0" in script
    assert "Math.min(_rrl, 10000)" in script
