"""Regression tests for the WSGI access boundary (no bypass fixture)."""
import json
import os

import pytest

werkzeug = pytest.importorskip("werkzeug")
from werkzeug.test import Client
from werkzeug.wrappers import Response

from core.web_security import AccessGuard


def _app(environ, start_response):
    body = b"protected"
    start_response("200 OK", [("Content-Type", "text/plain"), ("Content-Length", str(len(body)))])
    return [body]


def _client(token="T" * 40, hosts=None):
    # a developer shell's operator env must not widen the guard under test
    for var in ("REMS_ALLOWED_HOSTS", "REMS_BASE_PATH", "REMS_ACCESS_TOKEN"):
        os.environ.pop(var, None)
    guard = AccessGuard(_app, token=token, hosts=hosts)
    return guard, Client(guard, Response)


def test_missing_and_invalid_credentials_are_rejected_without_caching():
    guard, client = _client()
    response = client.get("/api/private")
    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"

    response = client.get("/api/private", headers={"Authorization": "Bearer wrong"})
    assert response.status_code == 401


def test_valid_bearer_token_reaches_application():
    token = "T" * 40
    _, client = _client(token=token)
    response = client.get("/api/private", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.data == b"protected"


def test_auth_exchange_sets_httponly_strict_cookie_and_no_store():
    token = "T" * 40
    _, client = _client(token=token)
    response = client.post("/auth", data=json.dumps({"token": token}),
                           content_type="application/json")
    assert response.status_code == 204
    cookie = response.headers.get("Set-Cookie", "")
    assert "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie
    assert response.headers["Cache-Control"] == "no-store"


def test_auth_rejects_oversized_body():
    _, client = _client()
    response = client.post("/auth", data=b"x" * 4097,
                           content_type="application/json")
    assert response.status_code == 413


def test_untrusted_host_origin_and_cross_site_requests_are_rejected():
    _, client = _client()
    token = "T" * 40
    headers = {"Authorization": f"Bearer {token}"}

    assert client.get("/api/private", headers={**headers, "Host": "attacker.invalid"}).status_code == 403
    assert client.get("/api/private", headers={**headers, "Origin": "https://attacker.invalid"}).status_code == 403
    assert client.get("/api/private", headers={**headers, "Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_auth_works_behind_tls_terminating_proxy():
    """The app sees http while the browser origin is https — same site.

    This was the 'valid token rejected' bug when running headless behind a
    reverse proxy: every login POST got 403 and the page said invalid token.
    """
    token = "T" * 40
    _, client = _client(token=token, hosts={"example.com"})

    r = client.post("/auth", data=json.dumps({"token": token}),
                    content_type="application/json",
                    headers={"Host": "example.com", "Origin": "https://example.com"})
    assert r.status_code == 204
    assert "Secure" in r.headers.get("Set-Cookie", "")

    # a different site with the same scheme is still cross-site
    r = client.post("/auth", data=json.dumps({"token": token}),
                    content_type="application/json",
                    headers={"Host": "example.com", "Origin": "https://evil.example"})
    assert r.status_code == 403


def test_loopback_is_not_a_credential_even_in_desktop_mode():
    """127.0.0.1 is host-wide (every local user, and any same-host proxy).

    The desktop window logs in with the token in its launch URL, so loopback
    must never skip the token — that was a full API + extension-install RCE
    for any local account.
    """
    token = "T" * 40
    for headless in (False, True):
        guard = AccessGuard(_app, token=token, headless=headless)
        client = Client(guard, Response)
        r = client.get("/api/private", environ_overrides={"REMOTE_ADDR": "127.0.0.1"})
        assert r.status_code == 401
        r = client.get("/api/private", headers={"Authorization": f"Bearer {token}"},
                       environ_overrides={"REMOTE_ADDR": "127.0.0.1"})
        assert r.status_code == 200


def test_backoff_never_blocks_a_correct_token():
    """Five bad guesses must not lock out a caller with the right token.

    Behind a reverse proxy every client shares one remote_addr, so an
    attacker's misses used to 429 the legitimate login forever.
    """
    token = "T" * 40
    guard = AccessGuard(_app, token=token)
    client = Client(guard, Response)
    loopback = {"REMOTE_ADDR": "127.0.0.1"}
    for _ in range(5):
        r = client.post("/auth", data=json.dumps({"token": "wrong"}),
                        content_type="application/json", environ_overrides=loopback)
        assert r.status_code == 401
    # the 6th rapid miss hits the backoff window: 429 + Retry-After
    r = client.post("/auth", data=json.dumps({"token": "wrong"}),
                    content_type="application/json", environ_overrides=loopback)
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) >= 1
    r = client.post("/auth", data=json.dumps({"token": token}),
                    content_type="application/json", environ_overrides=loopback)
    assert r.status_code == 204
    # success resets the counter: the next miss is a plain 401 again
    r = client.post("/auth", data=json.dumps({"token": "wrong"}),
                    content_type="application/json", environ_overrides=loopback)
    assert r.status_code == 401


def test_generated_token_is_marked_but_explicit_token_is_not(monkeypatch):
    monkeypatch.delenv("REMS_ACCESS_TOKEN", raising=False)
    generated = AccessGuard(_app)
    assert generated.token_generated is True
    assert len(generated.token) >= 32

    explicit = AccessGuard(_app, token="X" * 40)
    assert explicit.token_generated is False


def test_csp_restricts_to_self_with_inline_compat():
    token = "T" * 40
    _, client = _client(token=token)
    r = client.get("/api/private", headers={"Authorization": f"Bearer {token}"})
    csp = r.headers.get("Content-Security-Policy", "")
    assert "default-src 'self'" in csp
    assert "script-src 'self' 'wasm-unsafe-eval' 'sha256-" in csp  # login script by hash only
    assert "'unsafe-inline'" not in csp.split("style-src")[0]  # cycle 23: handlers delegated
    assert "frame-ancestors 'none'" in csp
    assert "img-src 'self' data: blob:" in csp
    assert "'unsafe-eval'" not in csp  # browsers stay strict


def test_csp_allows_eval_only_for_desktop_pywebview():
    # pywebview's _createApi bootstrap evals JS; without 'unsafe-eval' the
    # desktop window's API bridge dies (EvalError in the console).
    token = "T" * 40
    _, client = _client(token=token)
    r = client.get("/api/private", headers={
        "Authorization": f"Bearer {token}",
        "User-Agent": "RemsDlDesktopApp/1.0",
    })
    assert "'unsafe-eval'" in r.headers.get("Content-Security-Policy", "")

    # the UA alone proves nothing: unauthenticated desktop UA stays strict
    r = client.get("/api/private", headers={"User-Agent": "RemsDlDesktopApp/1.0"})
    assert r.status_code == 401
    assert "'unsafe-eval'" not in r.headers.get("Content-Security-Policy", "")


def test_gallery_media_error_responses_are_not_cached():
    token = "T" * 40

    def _missing_app(environ, start_response):
        start_response("404 Not Found", [("Content-Type", "text/plain")])
        return [b"Image was deleted"]

    guard = AccessGuard(_missing_app, token=token)
    client = Client(guard, Response)
    r = client.get("/api/gallery/file/x.jpg", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 404
    assert r.headers.get("Cache-Control") == "private, no-cache"


def test_gallery_media_success_keeps_route_cache_header():
    token = "T" * 40

    def _media_app(environ, start_response):
        start_response("200 OK", [("Content-Type", "image/jpeg"),
                                  ("Cache-Control", "private, max-age=60")])
        return [b"\xff\xd8"]

    guard = AccessGuard(_media_app, token=token)
    client = Client(guard, Response)
    r = client.get("/api/gallery/file/x.jpg", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert r.headers.get("Cache-Control") == "private, max-age=60"


def test_issued_cookie_authenticates_and_tampered_cookie_does_not():
    """The cookie /auth issues must actually log the browser in.

    Asserting only that Set-Cookie exists let a broken cookie comparison
    loop browser login forever while bearer tests stayed green.
    """
    token = "T" * 40
    guard, client = _client(token=token)
    r = client.post("/auth", data=json.dumps({"token": token}),
                    content_type="application/json")
    assert r.status_code == 204
    cookie = r.headers["Set-Cookie"].split(";")[0]
    name, _, value = cookie.partition("=")
    assert value and value != token  # cookie is not the raw token

    # fresh Client per request: the issuing client's cookie jar would
    # merge the good cookie into the tampered-cookie request below, and a
    # manual Cookie header is overridden by the (empty) jar
    fresh = Client(guard, Response)
    fresh.set_cookie(name, value)
    r = fresh.get("/api/private")
    assert r.status_code == 200
    assert r.data == b"protected"

    tampered = value[:-1] + ("0" if value[-1] != "0" else "1")
    fresh = Client(guard, Response)
    fresh.set_cookie(name, tampered)
    r = fresh.get("/api/private")
    assert r.status_code == 401
    assert Client(guard, Response).get("/api/private").status_code == 401
