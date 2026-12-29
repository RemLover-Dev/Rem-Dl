"""Cycle 43: privacy redaction gaps, ui_config types, web_security hardening,
tools safety, rating-wrapper dedup pins."""
import json
import os
from pathlib import Path

import pytest
from werkzeug.test import Client
from werkzeug.wrappers import Response

from core.privacy import redact
from core.ui_config import validate_ui_config_changes
from core.web_security import AccessGuard

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "cycle43-test-token-with-plenty-of-variety-0123456789"


def _app(environ, start_response):
    start_response("200 OK", [("Content-Type", "text/plain"),
                              ("Content-Security-Policy", "default-src 'none'; sandbox")])
    return [b"ok"]


# --- privacy ---------------------------------------------------------------

@pytest.mark.parametrize("leaky", [
    "http://localhost:5000/#rems-token=SECRET123",
    "GET /x?api-key=abc123 HTTP/1.1",
    "client_secret=xyz789",
    "{'password': 'hunter2'}",
    "x-api-key: abc123",
    'Authorization: Digest username="u", response="abc123"',
    "token=abc123",
    "?session=abc123",
    '{"password": "a\\"SECRET"}',
])
def test_redact_closes_leak_paths(leaky):
    out = redact(leaky)
    for secret in ("SECRET123", "abc123", "xyz789", "hunter2", "SECRET"):
        assert secret not in out


def test_redact_sanka_env_token(monkeypatch):
    monkeypatch.setenv("SANKA_ACCESS_TOKEN", "sanka-secret-value")
    assert "sanka-secret-value" not in redact("using sanka-secret-value now")


def test_redact_leaves_normal_lines():
    assert redact("downloaded 12 files in 3s") == "downloaded 12 files in 3s"


# --- ui_config -------------------------------------------------------------

@pytest.mark.parametrize("changes", [
    {"wallpapers": None}, {"theme_mode": "neon"}, {"colors": [1]},
    {"viewer_zoom_pct": "abc"}, {"viewer_zoom_pct": 0},
    {"fullscreen_key": 42}, {"mute_auth_warnings": "yes"},
    {"blur_ratings": ["e"]}, {"gallery_blur_nsfw": "maybe"},
])
def test_ui_config_rejects_bad_types(changes):
    assert validate_ui_config_changes(changes) is not None


def test_ui_config_accepts_real_shapes():
    assert validate_ui_config_changes({
        "theme_mode": "dark", "wallpapers": {"gallery": {"dark": "a.jpg"}},
        "colors": {"dark": {"--bg": "#fff"}}, "viewer_zoom_pct": 15,
        "fullscreen_key": "F11", "mute_auth_warnings": False,
        "blur_ratings": "e q", "gallery_blur_nsfw": "true",
    }) is None


# --- web_security ----------------------------------------------------------

def test_env_token_entropy_floor(monkeypatch):
    monkeypatch.setenv("REMS_ACCESS_TOKEN", "a" * 40)
    with pytest.raises(ValueError):
        AccessGuard(_app)


def test_numeric_token_never_authenticates():
    guard = AccessGuard(_app, token="12345678901234567890123456789012")
    client = Client(guard, Response)
    r = client.post("/auth", data=json.dumps({"token": 12345678901234567890123456789012}),
                    content_type="application/json")
    assert r.status_code == 401


def test_cross_site_navigation_reaches_login_but_fetch_blocked():
    guard = AccessGuard(_app, token=TOKEN)
    client = Client(guard, Response)
    nav = client.get("/", headers={"Sec-Fetch-Site": "cross-site",
                                   "Sec-Fetch-Mode": "navigate",
                                   "Sec-Fetch-Dest": "document"})
    assert nav.status_code == 200
    fetch = client.get("/api/x", headers={"Sec-Fetch-Site": "cross-site",
                                          "Sec-Fetch-Mode": "cors",
                                          "Sec-Fetch-Dest": "empty"})
    assert fetch.status_code == 403


def test_app_csp_not_duplicated():
    guard = AccessGuard(_app, token=TOKEN)
    client = Client(guard, Response)
    r = client.get("/api/x", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.headers.getlist("Content-Security-Policy") == ["default-src 'none'; sandbox"]


def test_origin_scheme_downgrade_and_cross_alias_rejected(monkeypatch):
    monkeypatch.setenv("REMS_ALLOWED_HOSTS", "example.com,other.example")
    guard = AccessGuard(_app, token=TOKEN)
    client = Client(guard, Response)
    auth = {"Authorization": f"Bearer {TOKEN}"}
    down = client.get("/api/x", headers={**auth, "Host": "example.com",
                                         "Origin": "http://example.com"},
                      environ_overrides={"wsgi.url_scheme": "https"})
    assert down.status_code == 403
    alias = client.get("/api/x", headers={**auth, "Host": "example.com",
                                          "Origin": "https://other.example"})
    assert alias.status_code == 403
    same = client.get("/api/x", headers={**auth, "Host": "example.com",
                                         "Origin": "https://example.com:8443"})
    assert same.status_code == 200


# --- tools / JS pins -------------------------------------------------------

def test_backfill_union_and_argparse():
    src = (ROOT / "tools/backfill_tags.py").read_text(encoding="utf-8")
    assert "union_tags(gal_tags, file_tags)" in src
    assert "argparse" in src and '"--dry" in argv' not in src
    assert "save_gallery_partial" in src and "shared.save_gallery(gallery)" not in src


def test_check_environment_webview_optional():
    src = (ROOT / "tools/check_environment.py").read_text(encoding="utf-8")
    assert "OPTIONAL MISSING (browser-tab fallback)" in src
    assert "gallery_dl" in src and "css/shell.css" in src


def test_rating_wrappers_deduped():
    src = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
    assert "MULTI_RATING_MENUS" in src
    for gone in ("onGelRatingChange", "onWatcherRatingChange", "onDanRatingChange"):
        assert gone not in src
    ux = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")
    assert "navFilter.value.trim()" in ux
