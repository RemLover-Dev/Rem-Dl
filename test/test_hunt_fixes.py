"""Regression tests for the hunt findings (F1-F11, TLS excluded)."""
import json
import os

import pytest

werkzeug = pytest.importorskip("werkzeug")
from werkzeug.test import Client
from werkzeug.wrappers import Response

from core.shared import validate_public_url
from core.web_security import AccessGuard


def _app(environ, start_response):
    body = b"protected"
    start_response("200 OK", [("Content-Type", "text/plain"), ("Content-Length", str(len(body)))])
    return [body]


def _client(token="T" * 40):
    guard = AccessGuard(_app, token=token)
    return Client(guard, Response)


# --- F3: any-port localhost Origin is no longer trusted --------------------

def test_origin_from_other_local_port_rejected():
    token = "T" * 40
    client = _client(token)
    r = client.get("/api/private",
                   headers={"Authorization": f"Bearer {token}",
                            "Host": "127.0.0.1:5000",
                            "Origin": "http://127.0.0.1:9999"})
    assert r.status_code == 403
    # exact netloc still passes (desktop window / same-origin fetch)
    r = client.get("/api/private",
                   headers={"Authorization": f"Bearer {token}",
                            "Host": "127.0.0.1:5000",
                            "Origin": "http://127.0.0.1:5000"})
    assert r.status_code == 200


# --- F9: README example token denylisted ------------------------------------

def test_readme_example_token_rejected():
    with pytest.raises(ValueError):
        AccessGuard(_app, token="replace-with-a-random-32-plus-character-secret")


# --- F4: SSRF guard ----------------------------------------------------------

def test_validate_public_url_blocks_private_and_metadata():
    for url in ("http://169.254.169.254/latest/meta-data/",
                "http://127.0.0.1:8080/x.jpg",
                "http://10.0.0.5/x.jpg",
                "http://[::1]/x.jpg",
                "http://metadata.google.internal/computeMetadata/",
                "file:///etc/passwd"):
        with pytest.raises(ValueError):
            validate_public_url(url)


def test_validate_public_url_fails_closed_on_unresolvable_host(monkeypatch):
    # direct (resolve=True): DNS failure blocks; behind a proxy names
    # resolve remotely, so resolve=False must not gate on local DNS.
    # Stub DNS: live resolvers (wildcard/fake-IP) may answer .invalid,
    # which made this depend on the runner's resolver, not the guard.
    import socket
    def _gaierror(*args, **kwargs):
        raise socket.gaierror("stubbed DNS failure")
    monkeypatch.setattr(socket, "getaddrinfo", _gaierror)
    with pytest.raises(ValueError):
        validate_public_url("https://nonexistent.invalid.example/x.jpg")
    validate_public_url("https://nonexistent.invalid.example/x.jpg", resolve=False)


# --- F1: watcher chmods the pool DB ------------------------------------------

def test_watcher_chmods_pool_db(tmp_path, monkeypatch):
    import core.watchers.x_twitter as wx

    db = tmp_path / "x_accounts.db"
    db.write_bytes(b"x")
    calls = []
    monkeypatch.setattr(wx, "TWSCRAPE_DB", str(db))
    monkeypatch.setattr(wx.os, "chmod", lambda p, m: calls.append((p, m)))
    wx._chmod_pool_db()
    assert calls == [(str(db), 0o600)]


# --- F6: extension toggle gated ----------------------------------------------

@pytest.mark.usefixtures("bypass_access_guard")
def test_extension_toggle_enable_refused_without_env(monkeypatch):
    monkeypatch.delenv("REMS_ALLOW_LOCAL_EXT", raising=False)
    import Rems_Dl
    client = Rems_Dl.app.test_client()
    r = client.post("/api/extensions/toggle", json={"id": "whatever", "enabled": True})
    assert r.status_code == 403


# --- F10: .env newline injection rejected -------------------------------------

def test_env_newline_injection_rejected(tmp_path):
    from core.database import SettingsManager
    sm = SettingsManager(str(tmp_path))
    sm.config["proxy_url"] = "http://x\nINJECTED=1"
    with pytest.raises(ValueError):
        sm.save_config()


# --- F11/CodeQL: _decode_gate + _generate_thumb_bytes path trust --------------

def test_decode_gate_rejects_disallowed_path():
    import Rems_Dl
    with pytest.raises(OSError):
        Rems_Dl._decode_gate("/etc/passwd")


def test_generate_thumb_bytes_rejects_untrusted_path(tmp_path):
    import Rems_Dl
    outside = tmp_path / "x.jpg"
    outside.write_bytes(b"x")
    with pytest.raises(RuntimeError):
        Rems_Dl._generate_thumb_bytes(str(outside))
    with pytest.raises(RuntimeError):
        Rems_Dl._generate_thumb_bytes("")


# --- F5: protocol whitelist present at every ffmpeg/ffprobe sink -------------

def test_ffmpeg_sinks_use_protocol_whitelist():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    rems = open(os.path.join(root, "Rems_Dl.py"), encoding="utf-8").read()
    rems += open(os.path.join(root, "core", "display_thumb.py"), encoding="utf-8").read()
    assert rems.count('"-protocol_whitelist", "file,pipe"') >= 4
    prev = open(os.path.join(root, "core", "preview_cache.py"), encoding="utf-8").read()
    assert '"-protocol_whitelist", "file,fd"' in prev  # seekable fd input
    jxl = open(os.path.join(root, "core", "jxl", "highbit.py"), encoding="utf-8").read()
    assert "'-protocol_whitelist', 'file,pipe'" in jxl
