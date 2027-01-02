"""SSRF redirect re-validation + auth-header scoping pins.

Regression class: validating only the first hop (a public URL redirecting
to 169.254.169.254 fetched unchecked), skipping validation entirely when
a proxy was set (literal private IPs included), DNS failure failing open,
and session Bearer tokens riding along to API-supplied CDN hosts.
"""
import asyncio
import socket

import pytest

from core.shared import (
    get_following_validated_redirects,
    validate_public_url,
    validated_redirect_url,
    validated_session_get,
)


# --- validate_public_url ---------------------------------------------------

@pytest.mark.parametrize("url", [
    "http://127.0.0.1/x.jpg",
    "http://169.254.169.254/latest/meta-data/",
    "http://[::1]/x.jpg",
    "http://10.0.0.5/x.jpg",
    "https://metadata.google.internal/computeMetadata/v1/",
    "ftp://example.com/x.jpg",
    "https://user:pass@example.com/x.jpg",
])
def test_literal_and_metadata_blocked_even_without_resolve(url):
    # resolve=False is the behind-a-proxy path: literal checks still run.
    with pytest.raises(ValueError):
        validate_public_url(url, resolve=False)


def test_public_literal_and_unresolved_name_pass_without_resolve():
    validate_public_url("https://8.8.8.8/x.jpg", resolve=False)
    validate_public_url("https://cdn.example.com/x.jpg", resolve=False)


def test_dns_failure_fails_closed(monkeypatch):
    def boom(host, port):
        raise socket.gaierror("nope")
    monkeypatch.setattr(socket, "getaddrinfo", boom)
    with pytest.raises(ValueError):
        validate_public_url("https://cdn.example.com/x.jpg", resolve=True)
    # ...but behind a proxy the name resolves remotely: no local gate.
    validate_public_url("https://cdn.example.com/x.jpg", resolve=False)


def test_host_resolving_only_to_private_blocked(monkeypatch):
    monkeypatch.setattr(
        socket, "getaddrinfo",
        lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                             ("192.168.1.1", 0))])
    with pytest.raises(ValueError):
        validate_public_url("https://rebind.example.com/x.jpg")


# --- redirect validation ----------------------------------------------------

def test_redirect_to_metadata_blocked():
    with pytest.raises(ValueError):
        validated_redirect_url("https://cdn.example.com/x.jpg",
                               "http://169.254.169.254/latest/meta-data/",
                               resolve=False)


def test_relative_redirect_resolved_and_allowed():
    assert validated_redirect_url(
        "https://cdn.example.com/a/x.jpg", "/b/y.jpg",
        resolve=False) == "https://cdn.example.com/b/y.jpg"


class _Resp:
    def __init__(self, status, location=None):
        self.status_code = status
        self.headers = {"Location": location} if location else {}
        self.closed = False

    def close(self):
        self.closed = True


def test_sync_redirect_chain_validates_and_strips_cross_host_auth():
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, dict(kwargs.get("headers") or {}),
                      kwargs.get("allow_redirects")))
        if len(calls) == 1:
            return _Resp(302, "https://other.example.net/y.jpg")
        return _Resp(200)

    resp = get_following_validated_redirects(
        fake_get, "https://cdn.example.com/x.jpg", resolve=False,
        headers={"Authorization": "Bearer secret", "Referer": "https://r/"})
    assert resp.status_code == 200
    assert calls[0][2] is False  # manual following, never library-followed
    assert calls[1][0] == "https://other.example.net/y.jpg"
    assert "Authorization" not in calls[1][1]  # stripped cross-host
    assert calls[1][1]["Referer"] == "https://r/"


def test_sync_redirect_to_private_never_fetched():
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return _Resp(302, "http://127.0.0.1:8080/admin")

    with pytest.raises(ValueError):
        get_following_validated_redirects(
            fake_get, "https://cdn.example.com/x.jpg", resolve=False)
    assert calls == ["https://cdn.example.com/x.jpg"]


def test_sync_same_host_redirect_keeps_auth():
    seen = []

    def fake_get(url, **kwargs):
        seen.append(dict(kwargs.get("headers") or {}))
        return _Resp(302, "/y.jpg") if len(seen) == 1 else _Resp(200)

    get_following_validated_redirects(
        fake_get, "https://api.example.com/x", resolve=False,
        headers={"Authorization": "Bearer secret"})
    assert seen[1]["Authorization"] == "Bearer secret"


# --- async session variant ---------------------------------------------------

class _AsyncResp:
    def __init__(self, status, location=None):
        self.status = status
        self.headers = {"Location": location} if location else {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def test_async_redirect_to_private_blocked():
    calls = []

    class Session:
        def get(self, url, headers=None, timeout=None, allow_redirects=True):
            calls.append((url, allow_redirects))
            return _AsyncResp(302, "http://169.254.169.254/")

    async def run():
        async with validated_session_get(
                Session(), "https://cdn.example.com/x.jpg",
                resolve=False):
            pass

    with pytest.raises(ValueError):
        asyncio.run(run())
    assert calls == [("https://cdn.example.com/x.jpg", False)]


def test_async_redirect_chain_yields_final_response():
    class Session:
        def __init__(self):
            self.n = 0

        def get(self, url, headers=None, timeout=None, allow_redirects=True):
            self.n += 1
            if self.n == 1:
                return _AsyncResp(301, "https://cdn2.example.com/y.jpg")
            return _AsyncResp(200)

    async def run():
        async with validated_session_get(
                Session(), "https://cdn.example.com/x.jpg",
                resolve=False) as resp:
            return resp.status

    assert asyncio.run(run()) == 200


# --- auth scoping in workers (source pins) -----------------------------------

def _source(path):
    import pathlib
    return (pathlib.Path(__file__).resolve().parents[1] / path).read_text(
        encoding="utf-8")


def test_sankaku_bearer_not_on_session():
    src = _source("workers/sankaku.py")
    assert 'session.headers["Authorization"]' not in src
    assert "_auth_headers" in src


def test_pixiv_ugoira_strips_session_bearer_and_validates():
    src = _source("workers/pixiv.py")
    assert '"Authorization": None' in src
    assert "get_following_validated_redirects" in src


@pytest.mark.parametrize("path", [
    "workers/anime_dl.py", "workers/zerochan.py", "workers/x_twitter.py",
])
def test_download_overrides_route_through_guard(path):
    src = _source(path)
    assert ("get_following_validated_redirects" in src
            or "validated_session_get" in src)
