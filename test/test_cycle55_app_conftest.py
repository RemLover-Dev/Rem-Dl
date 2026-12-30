"""Cycle 55: kind-scoped single-use picks, picker timeout/cancel,
folder browse validation, api-settings env-secret non-persistence,
ui_config load repair + key-length cap."""
import io
import subprocess

import pytest

pytestmark = pytest.mark.usefixtures("bypass_access_guard")

import Rems_Dl
from core.ui_config import repair_ui_config, validate_ui_config_changes

H = {"User-Agent": "RemsDlDesktopApp/1.0"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr("Rems_Dl.BASE_DIR", str(tmp_path))
    Rems_Dl._wp_recent_picks.clear()
    Rems_Dl.app.config["TESTING"] = True
    with Rems_Dl.app.test_client() as c:
        yield c
    Rems_Dl._wp_recent_picks.clear()


def _png(tmp_path):
    from PIL import Image
    src = tmp_path / "picked.png"
    buf = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buf, format="PNG")
    src.write_bytes(buf.getvalue())
    return src


def test_pick_is_single_use(client, tmp_path):
    src = _png(tmp_path)
    Rems_Dl._remember_wp_pick(str(src), "images")
    assert client.post("/api/upload_wallpaper",
                       data={"path": str(src)}, headers=H).status_code == 200
    # replay within the TTL must fail: the pick was burned
    assert client.post("/api/upload_wallpaper",
                       data={"path": str(src)}, headers=H).status_code == 403


def test_pick_kind_mismatch_rejected(client, tmp_path):
    src = _png(tmp_path)
    Rems_Dl._remember_wp_pick(str(src), "cookies")
    assert client.post("/api/upload_wallpaper",
                       data={"path": str(src)}, headers=H).status_code == 403
    # and an image pick cannot be spent on the cookie import
    cookie = tmp_path / "c.txt"
    cookie.write_text("auth_token=x; ct0=y")
    Rems_Dl._remember_wp_pick(str(cookie), "images")
    assert client.post("/api/import-x-cookies",
                       data={"path": str(cookie)}, headers=H).status_code == 403


class _StubSettings:
    def __init__(self, data):
        self.data = dict(data)
        self.saved = []

    def load_api_settings(self):
        return dict(self.data)

    def save_api_settings(self, d):
        self.saved.append(dict(d))
        self.data.update(d)


def test_api_settings_never_persists_unposted_or_masked_secrets(client, monkeypatch):
    # gelbooru key exists only via runtime env (load merges env over file);
    # a save that posts something else must not write it to .env
    stub = _StubSettings({"gelbooru_api_key": "env-only-secret",
                          "danbooru_api_key": "file-secret",
                          "x_username": "rem", "x_cookies": ""})
    monkeypatch.setattr(Rems_Dl, "settings", stub)
    r = client.post("/api/api-settings",
                    json={"x_username": "rem2",
                          "danbooru_api_key": Rems_Dl._SETTINGS_MASK},
                    headers=H)
    assert r.status_code == 200
    assert stub.saved == [{"x_username": "rem2"}]
    assert stub.data["gelbooru_api_key"] == "env-only-secret"
    assert stub.data["danbooru_api_key"] == "file-secret"


def test_api_settings_mask_prefix_is_a_new_value(client, monkeypatch):
    stub = _StubSettings({"gelbooru_api_key": "old", "x_cookies": "",
                          "x_username": ""})
    monkeypatch.setattr(Rems_Dl, "settings", stub)
    typed = Rems_Dl._SETTINGS_MASK + "extra"
    client.post("/api/api-settings", json={"gelbooru_api_key": typed}, headers=H)
    assert stub.data["gelbooru_api_key"] == typed


def test_ui_config_repair_wrong_types():
    config = {"theme_mode": 7, "wallpapers": None, "colors": {"dark": {"a": 1}},
              "blur_ratings": 5, "gallery_roots": "/tmp", "unknown_key": [1]}
    defaults = {"theme_mode": "dark", "wallpapers": {"Main": {}},
                "colors": {"dark": {}}}
    assert repair_ui_config(config, defaults) is True
    assert config["theme_mode"] == "dark"
    assert config["wallpapers"] == {"Main": {}}
    assert config["colors"] == {"dark": {}}
    assert "blur_ratings" not in config
    assert config["gallery_roots"] == []
    assert config["unknown_key"] == [1]  # untouched


def test_ui_config_key_length_cap():
    assert validate_ui_config_changes(
        {"colors": {"dark": {"x" * 129: "#fff"}}}) is not None
    assert validate_ui_config_changes(
        {"colors": {"dark": {"x" * 128: "#fff"}}}) is None


def test_folder_browse_rejects_picked_file(client, tmp_path, monkeypatch):
    picked = tmp_path / "not-a-dir.txt"
    picked.write_text("x")
    monkeypatch.setattr(Rems_Dl, "_local_desktop_request", lambda: True)
    monkeypatch.setattr(Rems_Dl, "_pick_folder_desktop", lambda start: str(picked))
    before = Rems_Dl.MASTER_FOLDER
    r = client.post("/api/folder/browse", headers=H)
    assert r.status_code == 400
    assert Rems_Dl.MASTER_FOLDER == before


def test_jxl_picker_timeout_and_cancel_no_second_dialog(monkeypatch):
    calls = []

    def timeout_run(cmd, **kw):
        calls.append(cmd[0])
        raise subprocess.TimeoutExpired(cmd, 300)

    monkeypatch.setattr(Rems_Dl.subprocess, "run", timeout_run)
    monkeypatch.setattr(Rems_Dl.sys, "platform", "linux")
    assert Rems_Dl._pick_jxl_image() is None
    assert calls == ["kdialog"]  # zenity never popped

    calls.clear()

    class R:
        returncode = 1
        stdout = "partial"
        stderr = ""

    monkeypatch.setattr(Rems_Dl.subprocess, "run",
                        lambda cmd, **kw: (calls.append(cmd[0]), R())[1])
    assert Rems_Dl._pick_jxl_image() is None
    assert calls == ["kdialog"]
