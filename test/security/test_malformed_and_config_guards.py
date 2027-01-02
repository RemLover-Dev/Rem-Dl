"""Malformed-body handling (400, never 500), ui_config allowlist, and the
extension-install env gate — regressions from the WAPT/red-team findings."""
import json

import pytest

pytestmark = pytest.mark.usefixtures("bypass_access_guard")

import Rems_Dl
from core.database import DatabaseManager, SettingsManager


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(Rems_Dl, "settings", SettingsManager(str(tmp_path)))
    Rems_Dl.app.config["TESTING"] = True
    with Rems_Dl.app.test_client() as c:
        yield c


def test_config_invalid_json_is_400(client):
    r = client.post("/api/config", data="{not json", content_type="application/json")
    assert r.status_code == 400


def test_config_non_dict_bodies_are_400(client):
    for body in (["x"], "hello", 123):
        r = client.post("/api/config", data=json.dumps(body), content_type="application/json")
        assert r.status_code == 400, body


def test_watchers_tags_must_be_a_list_of_strings(client):
    r = client.post("/api/watchers", json={"source": "gelbooru", "tags": "evilprobe_single"})
    assert r.status_code == 400
    r = client.post("/api/watchers", json={"source": "gelbooru", "tags": 123})
    assert r.status_code == 400
    r = client.post("/api/watchers", json={"source": "gelbooru", "tags": [123]})
    assert r.status_code == 400


def test_watchers_create_still_works(client):
    r = client.post("/api/watchers", json={"source": "gelbooru", "tags": ["rem_tag"]})
    assert r.status_code == 200
    wid = r.get_json()["watcher"]["watcher_id"]
    assert client.delete(f"/api/watchers/{wid}").status_code == 200


def test_gallery_delete_non_dict_is_400(client):
    r = client.post("/api/gallery/delete", data=json.dumps(["x"]), content_type="application/json")
    assert r.status_code == 400
    r = client.post("/api/gallery/delete", data="{nope", content_type="application/json")
    assert r.status_code == 400


def test_pixiv_exchange_non_string_code_is_400_not_500(client):
    r = client.post("/api/pixiv/exchange-cookie", json={"code": 123})
    assert r.status_code == 400
    r = client.post("/api/pixiv/exchange-cookie", data=json.dumps([1, 2]),
                    content_type="application/json")
    assert r.status_code == 400


def test_ui_config_drops_gallery_roots_and_unknown_keys(client):
    DatabaseManager.update_ui_config({"gallery_roots": ["/keep"]})
    try:
        r = client.post("/api/ui_config", json={
            "gallery_roots": ["/etc"], "evil_probe_key": 123, "theme_mode": "light"})
        assert r.status_code == 200
        got = client.get("/api/ui_config").get_json()
        assert got["gallery_roots"] == ["/keep"]  # plant attempt ignored
        assert "evil_probe_key" not in got
        assert got["theme_mode"] == "light"  # allowlisted keys still save
    finally:
        # session-shared ui_config file: never leak probe state on failure
        DatabaseManager.update_ui_config({"gallery_roots": [], "theme_mode": "dark"})


def test_extension_install_github_requires_opt_in_env(client, monkeypatch):
    monkeypatch.delenv("REMS_ALLOW_LOCAL_EXT", raising=False)
    r = client.post("/api/extensions/install", json={"repo": "owner/repo"})
    assert r.status_code == 403


def test_extension_install_github_allowed_with_env(client, monkeypatch):
    monkeypatch.setenv("REMS_ALLOW_LOCAL_EXT", "1")
    calls = []

    def fake_install(repo, ext_id=None):
        calls.append((repo, ext_id))
        return True, "ok"

    monkeypatch.setattr("core.extension_downloader.install_from_github", fake_install)
    r = client.post("/api/extensions/install", json={"repo": "owner/repo"})
    assert r.status_code == 200
    assert r.get_json()["success"] is True
    assert calls == [("owner/repo", None)]


def test_extension_install_missing_input_is_400(client, monkeypatch):
    monkeypatch.delenv("REMS_ALLOW_LOCAL_EXT", raising=False)
    r = client.post("/api/extensions/install", json={})
    assert r.status_code == 400


def test_live_tag_suggest_refuses_non_allowlisted_hosts():
    calls = []

    class _Session:
        def get(self, url, **kw):
            calls.append(url)
            raise AssertionError("must not be called for refused hosts")

    assert Rems_Dl._live_tag_suggest(_Session(), "https://evil.example/autocomplete.php") == []
    assert Rems_Dl._live_tag_suggest(_Session(), "http://safebooru.org/autocomplete.php") == []
    assert calls == []


def test_jxl_error_message_allowlist():
    from core.jxl.routes import _jxl_error_message

    known = "A JPEG XL job is already running"
    assert _jxl_error_message(RuntimeError(known), "fallback") == known
    leaky = OSError("Permission denied: /home/rem/secret/path.png")
    assert _jxl_error_message(leaky, "fallback") == "fallback"
    # service raise text and route allowlist stay in sync (pillow-jxl-plugin)
    codec = ("JPEG XL codec is missing. Install pillow-jxl-plugin in the "
             "environment running Rems-Dl, then restart.")
    assert _jxl_error_message(ValueError(codec), "fallback") == codec


def test_log_safe_strips_newlines():
    from core.extensions import _log_safe

    assert _log_safe("a\nFAKE LOG\r\nb") == "a FAKE LOG b"


def test_extension_install_local_path_requires_opt_in_env(client, monkeypatch):
    """EVERY install path is opt-in, not just the GitHub repo branch."""
    monkeypatch.delenv("REMS_ALLOW_LOCAL_EXT", raising=False)
    r = client.post("/api/extensions/install",
                    json={"local_path": "/tmp/evil-ext", "id": "evil"})
    assert r.status_code == 403


def test_extension_check_update_requires_opt_in_env(client, monkeypatch):
    monkeypatch.delenv("REMS_ALLOW_LOCAL_EXT", raising=False)
    r = client.post("/api/extensions/check_update",
                    json={"id": "ext", "repo": "owner/repo"})
    assert r.status_code == 403
    # malformed shape still 400 before the gate
    assert client.post("/api/extensions/check_update",
                       json={"id": 123}).status_code == 400


def test_static_route_refuses_symlink_escape(client, tmp_path, monkeypatch):
    static = tmp_path / "web"
    static.mkdir()
    (static / "real.txt").write_text("ok")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")
    try:
        (static / "link.txt").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    monkeypatch.setattr(Rems_Dl, "STATIC_FOLDER", str(static))
    assert client.get("/real.txt").status_code == 200
    assert client.get("/link.txt").status_code == 404
