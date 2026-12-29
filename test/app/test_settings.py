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
