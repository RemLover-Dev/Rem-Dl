"""Cycle 60: SSRF localhost/inet_aton forms, redirect credential scope,
privacy colon forms, settings bounds."""
import pytest

from core import shared
from core.database import SettingsManager
from core.privacy import redact


@pytest.mark.parametrize("url", [
    "http://localhost/admin", "http://foo.localhost/admin",
    "http://2130706433/admin", "http://0x7f000001/admin",
    "http://0177.0.0.1/admin",
])
def test_ssrf_localhost_forms_blocked_behind_proxy(url):
    with pytest.raises(ValueError):
        shared.validate_public_url(url, resolve=False)


def test_ssrf_empty_dns_fails_closed(monkeypatch):
    import socket
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [])
    with pytest.raises(ValueError):
        shared.validate_public_url("http://example.com/")


def test_redirect_strips_credentials_on_downgrade_and_port():
    h = {"Authorization": "Bearer x", "Cookie": "s=1", "X-Api-Key": "k",
         "Accept": "text/html"}
    out = shared._strip_cross_host_auth(h, "https://a.example/x",
                                        "http://a.example/x")
    assert out == {"Accept": "text/html"}
    out = shared._strip_cross_host_auth(h, "https://a.example/x",
                                        "https://a.example:8443/x")
    assert "Authorization" not in out
    out = shared._strip_cross_host_auth(h, "https://a.example/x",
                                        "https://a.example/y")
    assert out["Authorization"] == "Bearer x"


def test_blocked_redirect_closes_response():
    class Resp:
        status_code = 302
        headers = {"Location": "http://127.0.0.1/secret"}
        closed = False
        def close(self):
            self.closed = True
    resp = Resp()
    with pytest.raises(ValueError):
        shared.get_following_validated_redirects(
            lambda url, **kw: resp, "https://example.com/", resolve=False)
    assert resp.closed


def test_privacy_colon_and_numeric_forms():
    assert "hunter2" not in redact("password: hunter2")
    assert "abc12345" not in redact("api_key: abc12345")
    assert "xyz" not in redact("refresh-token: xyz")
    assert "12345678" not in redact('{"token": 12345678}')
    assert "abc123" not in redact("sessionid=abc123")
    assert redact("rating: safe") == "rating: safe"


def test_settings_bounds_and_bool():
    sm = SettingsManager.__new__(SettingsManager)
    assert sm._coerce("verify_tls", 2) == (False, None)
    assert sm._coerce("verify_tls", 1) == (True, True)
    assert sm._coerce("anti_ban_pause", float("inf")) == (False, None)
    assert sm._coerce("api_timeout", 10**12)[1] == 3600
    assert sm._coerce("download_retries", 10**9)[1] == 100


def test_redact_cookie_names():
    assert "abc123" not in redact("PHPSESSID=abc123; other=1")
    assert "def456" not in redact("ct0=def456")
    assert "zzz" not in redact("https://x.example/?ct0=zzz&y=1")
    assert "ghi789" not in redact("auth_token=ghi789")
    assert redact("token_count=5") == "token_count=5"
    assert redact("rating: safe") == "rating: safe"


def test_print_redacted_scrubs_direct_print_paths(capsys):
    from core.privacy import print_redacted

    print_redacted("Pixiv auth error:", "PHPSESSID=abc123 ct0=def456")
    out = capsys.readouterr().out
    assert "abc123" not in out and "def456" not in out
    assert out.startswith("Pixiv auth error: PHPSESSID=[redacted]")
