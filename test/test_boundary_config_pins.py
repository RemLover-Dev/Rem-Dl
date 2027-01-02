"""Boundary/config pins: boolean parsing, proxy-credential redaction, CSP.

Regression class: silent degradation at config boundaries — a typo in
VERIFY_TLS disabling TLS verification, proxy credentials reaching logs,
and a blob worker dead under CSP falling back to the main thread.
"""
import pytest

from core.database import SettingsManager, env_bool, parse_bool
from core.privacy import redact


# --- parse_bool / env_bool -------------------------------------------------

@pytest.mark.parametrize("spelling", ["1", "true", "TRUE", " yes ", "on"])
def test_parse_bool_true_spellings(spelling):
    assert parse_bool(spelling, False) is True


@pytest.mark.parametrize("spelling", ["0", "false", "FALSE", " no ", "off"])
def test_parse_bool_false_spellings(spelling):
    assert parse_bool(spelling, True) is False


@pytest.mark.parametrize("junk", ["treu", "junk", "", "  ", None, 2, object()])
def test_parse_bool_junk_falls_back_to_default(junk):
    # The VERIFY_TLS trap: junk must mean "default" (verify), never False.
    assert parse_bool(junk, True) is True
    assert parse_bool(junk, False) is False


def test_parse_bool_passes_bools_through():
    assert parse_bool(True, False) is True
    assert parse_bool(False, True) is False


def test_env_bool_junk_uses_default_and_warns(monkeypatch, caplog):
    monkeypatch.setenv("VERIFY_TLS", "treu")
    with caplog.at_level("WARNING", logger="RemsDl.Database"):
        assert env_bool("VERIFY_TLS", True) is True
    assert "VERIFY_TLS" in caplog.text


def test_env_bool_unset_and_empty_use_default(monkeypatch):
    monkeypatch.delenv("VERIFY_TLS", raising=False)
    assert env_bool("VERIFY_TLS", True) is True
    monkeypatch.setenv("VERIFY_TLS", "")
    assert env_bool("VERIFY_TLS", True) is True


def test_settings_verify_tls_typo_keeps_verification_on(tmp_path, monkeypatch):
    monkeypatch.setenv("VERIFY_TLS", "treu")
    assert SettingsManager(str(tmp_path)).get("verify_tls") is True
    monkeypatch.setenv("VERIFY_TLS", "false")
    assert SettingsManager(str(tmp_path)).get("verify_tls") is False


def test_settings_update_refuses_junk_bool(tmp_path):
    manager = SettingsManager(str(tmp_path))
    assert manager.get("verify_tls") is True
    manager.update({"verify_tls": "junk"})
    assert manager.get("verify_tls") is True  # refused, not stored as False
    manager.update({"verify_tls": "off"})
    assert manager.get("verify_tls") is False


# --- proxy credential redaction ---------------------------------------------

@pytest.mark.parametrize("url", [
    "http://user:secret@proxy.example:8080",
    "https://user:secret@proxy.example:8443",
    "socks5://user:secret@proxy.example:1080",
    "socks5h://user:secret@proxy.example:1080",
])
def test_redact_strips_proxy_userinfo_any_scheme(url):
    out = redact(f"Proxy: {url}")
    assert "secret" not in out
    assert "user" not in out
    assert "proxy.example" in out  # host stays, for debuggability


def test_redact_leaves_credential_free_proxy_alone():
    assert redact("Proxy: http://127.0.0.1:10808") == \
        "Proxy: http://127.0.0.1:10808"


# --- CSP worker-src ----------------------------------------------------------

def test_csp_allows_blob_workers():
    werkzeug = pytest.importorskip("werkzeug")
    from werkzeug.test import Client
    from werkzeug.wrappers import Response

    from core.web_security import AccessGuard

    def app(environ, start_response):
        body = b"protected"
        start_response("200 OK", [("Content-Type", "text/plain"),
                                  ("Content-Length", str(len(body)))])
        return [body]

    token = "x" * 40
    client = Client(AccessGuard(app, token=token), Response)
    r = client.get("/api/private",
                   headers={"Authorization": f"Bearer {token}"})
    csp = r.headers.get("Content-Security-Policy", "")
    # blob Lanczos worker must not be dead under CSP (main-thread fallback)
    assert "worker-src 'self' blob:" in csp
    # nothing else loosened
    assert "default-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "'unsafe-eval'" not in csp
