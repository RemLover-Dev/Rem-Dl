"""Hunt batch A (security core) regression pins.

1. SSRF: ANY non-public DNS record blocks; CGNAT / site-local /
   NAT64-embedded / IPv4-mapped non-public literals block; the
   198.18.0.0/15 fake-IP exception survives.
2. Socket revocation: login rotation + logout disconnect established
   Socket.IO clients of the dead session.
3. Sandbox/JXL children get an allowlisted env, never the server's
   secrets; zerochan proxy is not in gallery-dl argv.
4. Bearer guessing is throttled like /auth; correct token never is.
5. Desktop bind-hold: the listening socket is bound before the token
   URL exists and adopted by the server (no port-squat window).
6. Credential query params / cookies / bearer never ride a redirect
   to another host (watcher net, md5 refetch, pixiv cookie exchange).
"""
import json
import os
import socket
import threading
import time
import urllib.request

import pytest

from core.shared import validate_public_url
from core.web_security import AccessGuard

TOKEN = "batch-a-token-" + "x" * 32


# --- 1. SSRF -----------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "http://100.64.0.1/x.jpg",            # CGNAT
    "http://100.127.255.254/x.jpg",       # CGNAT top
    "http://[fec0::1]/x.jpg",             # deprecated site-local
    "http://[64:ff9b::a9fe:a9fe]/x.jpg",  # NAT64 -> 169.254.169.254
    "http://[64:ff9b::7f00:1]/x.jpg",     # NAT64 -> 127.0.0.1
    "http://[64:ff9b:1::a00:1]/x.jpg",    # local NAT64 -> 10.0.0.1
    "http://[::ffff:127.0.0.1]/x.jpg",    # IPv4-mapped loopback
    "http://[::ffff:100.64.0.1]/x.jpg",   # IPv4-mapped CGNAT
    "http://[::ffff:a9fe:a9fe]/x.jpg",    # mapped metadata, hex form
])
def test_ssrf_nonpublic_literals_blocked(url):
    with pytest.raises(ValueError):
        validate_public_url(url, resolve=False)


@pytest.mark.parametrize("url", [
    "https://8.8.8.8/x.jpg",
    "http://198.18.0.1/x.jpg",            # fake-IP TUN exception
    "http://[::ffff:198.18.0.1]/x.jpg",   # mapped fake-IP stays allowed
    "http://[64:ff9b::808:808]/x.jpg",    # NAT64 -> public 8.8.8.8
    "http://[::ffff:8.8.8.8]/x.jpg",      # mapped public
])
def test_ssrf_public_and_fake_ip_literals_allowed(url):
    validate_public_url(url, resolve=False)


def _fake_dns(monkeypatch, addrs):
    def fake(host, port, *a, **k):
        out = []
        for addr in addrs:
            fam = socket.AF_INET6 if ":" in addr else socket.AF_INET
            out.append((fam, socket.SOCK_STREAM, 6, "", (addr, 0)))
        return out
    monkeypatch.setattr(socket, "getaddrinfo", fake)


def test_ssrf_mixed_dns_any_nonpublic_blocks(monkeypatch):
    _fake_dns(monkeypatch, ["93.184.216.34", "127.0.0.1"])
    with pytest.raises(ValueError):
        validate_public_url("https://mixed.example.com/x.jpg")
    _fake_dns(monkeypatch, ["127.0.0.1", "93.184.216.34"])
    with pytest.raises(ValueError):
        validate_public_url("https://mixed.example.com/x.jpg")
    _fake_dns(monkeypatch, ["93.184.216.34", "100.64.0.9"])
    with pytest.raises(ValueError):
        validate_public_url("https://mixed.example.com/x.jpg")


def test_ssrf_all_public_dns_allowed(monkeypatch):
    _fake_dns(monkeypatch, ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"])
    validate_public_url("https://cdn.example.com/x.jpg")
    # fake-IP answers (TUN proxy) remain allowed
    _fake_dns(monkeypatch, ["198.18.0.7"])
    validate_public_url("https://cdn.example.com/x.jpg")


# --- AccessGuard harness -----------------------------------------------------

def _app(environ, start_response):
    body = b"protected"
    start_response("200 OK", [("Content-Type", "text/plain"),
                              ("Content-Length", str(len(body)))])
    return [body]


def _call(guard, method, path, cookie=None, body=None, bearer=None):
    import io
    payload = json.dumps(body).encode() if body is not None else b""
    environ = {
        "REQUEST_METHOD": method, "PATH_INFO": path, "SCRIPT_NAME": "",
        "SERVER_NAME": "127.0.0.1", "SERVER_PORT": "5000",
        "HTTP_HOST": "127.0.0.1:5000", "wsgi.input": io.BytesIO(payload),
        "CONTENT_LENGTH": str(len(payload)),
        "CONTENT_TYPE": "application/json",
        "REMOTE_ADDR": "127.0.0.1", "wsgi.url_scheme": "http",
    }
    if cookie:
        environ["HTTP_COOKIE"] = f"{guard.cookie_name}={cookie}"
    if bearer:
        environ["HTTP_AUTHORIZATION"] = f"Bearer {bearer}"
    captured = {}

    def start_response(status, headers, exc_info=None):
        captured["status"] = int(status.split()[0])
        captured["headers"] = headers

    b"".join(guard(environ, start_response))
    return captured


def _login(guard):
    r = _call(guard, "POST", "/auth", body={"token": TOKEN})
    assert r["status"] == 204
    set_cookie = dict(r["headers"])["Set-Cookie"]
    return set_cookie.split(";", 1)[0].split("=", 1)[1]


# --- 2. socket revocation ----------------------------------------------------

def test_revocation_listener_notified_on_rotation_and_logout():
    guard = AccessGuard(_app, token=TOKEN)
    revoked = []
    guard.add_revocation_listener(revoked.append)
    one = _login(guard)
    assert revoked == []  # first login revokes nothing
    two = _login(guard)
    assert revoked == [{guard.session_key(one)}]
    _call(guard, "POST", "/auth/logout", cookie=two)
    assert revoked[-1] == {guard.session_key(two)}


def test_revoked_session_sockets_disconnected():
    import Rems_Dl
    guard = Rems_Dl.access_guard
    cookie = guard._new_session()  # real guard's token is not TOKEN
    key = guard.session_key(cookie)
    disconnected = []
    orig = Rems_Dl.socketio.server.disconnect
    Rems_Dl.socketio.server.disconnect = disconnected.append
    try:
        with Rems_Dl._CONNECTED_LOCK:
            Rems_Dl._CONNECTED_SIDS.update({"sid-old", "sid-bearer"})
            Rems_Dl._SID_SESSION_KEYS.update(
                {"sid-old": key, "sid-bearer": None})
        guard._new_session()  # rotation revokes cookie's session
        assert disconnected == ["sid-old"]  # bearer socket untouched
        assert "sid-old" in Rems_Dl._REVOKED_SIDS
        assert "sid-old" not in Rems_Dl._CONNECTED_SIDS
        assert "sid-bearer" in Rems_Dl._CONNECTED_SIDS
    finally:
        Rems_Dl.socketio.server.disconnect = orig
        with Rems_Dl._CONNECTED_LOCK:
            Rems_Dl._CONNECTED_SIDS.discard("sid-bearer")
            Rems_Dl._SID_SESSION_KEYS.pop("sid-bearer", None)
            Rems_Dl._REVOKED_SIDS.discard("sid-old")


# --- 4. bearer throttle --------------------------------------------------------

def test_bearer_guessing_throttled_correct_token_never_blocked(monkeypatch):
    import core.web_security as ws
    sleeps = []
    monkeypatch.setattr(ws.time, "sleep", sleeps.append)
    guard = AccessGuard(_app, token=TOKEN)
    for _ in range(5):
        assert _call(guard, "GET", "/api/x",
                     bearer="wrong-" + "y" * 32)["status"] == 401
    assert sleeps == []  # first five misses are not delayed
    assert _call(guard, "GET", "/api/x",
                 bearer="wrong-" + "y" * 32)["status"] == 401
    assert sleeps and sleeps[-1] > 0  # further guesses are delayed
    # correct token still works immediately and clears the budget
    assert _call(guard, "GET", "/api/x", bearer=TOKEN)["status"] == 200
    assert guard._auth_fails == {}
    # bearer failures share the /auth budget for the same IP
    for _ in range(6):
        _call(guard, "GET", "/api/x", bearer="wrong-" + "z" * 32)
    assert guard._auth_fails.get("127.0.0.1", 0) >= 6


def test_bearer_not_counted_when_session_valid(monkeypatch):
    guard = AccessGuard(_app, token=TOKEN)
    cookie = _login(guard)
    r = _call(guard, "GET", "/api/x", cookie=cookie,
              bearer="stale-" + "y" * 32)
    assert r["status"] == 200
    assert guard._auth_fails == {}


def test_auth_backoff_sleep_outside_lock(monkeypatch):
    """A guesser sleeping out the backoff must not hold _auth_lock."""
    import core.web_security as ws
    guard = AccessGuard(_app, token=TOKEN)
    guard._auth_fails["127.0.0.1"] = 8
    guard._auth_last["127.0.0.1"] = time.time()
    lock_free_during_sleep = []

    def fake_sleep(_seconds):
        acquired = guard._auth_lock.acquire(blocking=False)
        lock_free_during_sleep.append(acquired)
        if acquired:
            guard._auth_lock.release()

    monkeypatch.setattr(ws.time, "sleep", fake_sleep)
    r = _call(guard, "POST", "/auth", body={"token": TOKEN})
    assert r["status"] == 204  # correct token never blocked
    assert lock_free_during_sleep == [True]


# --- 3. sandbox env ------------------------------------------------------------

def test_child_env_allowlist(monkeypatch):
    from core import media_sandbox
    monkeypatch.setenv("REMS_ACCESS_TOKEN", "secret-token")
    monkeypatch.setenv("DANBOORU_API_KEY", "secret-key")
    monkeypatch.setenv("HTTPS_PROXY", "http://user:pass@proxy:8080")
    monkeypatch.setenv("PATH", os.environ.get("PATH", "/usr/bin"))
    env = media_sandbox.child_env()
    assert "REMS_ACCESS_TOKEN" not in env
    assert "DANBOORU_API_KEY" not in env
    assert "HTTPS_PROXY" not in env
    assert env.get("PATH")
    assert media_sandbox.child_env({"EXTRA": "1"})["EXTRA"] == "1"


def test_run_media_child_env_scrubbed(monkeypatch):
    from core import media_sandbox
    monkeypatch.setenv("REMS_ACCESS_TOKEN", "secret-token")
    seen = {}

    class _Proc:
        returncode = 0
        args = ["ffmpeg"]

        def communicate(self, input_data, timeout=None):
            return b"", b""

    def fake_popen(argv, **kwargs):
        seen.update(kwargs)
        return _Proc()

    monkeypatch.setattr(media_sandbox.subprocess, "Popen", fake_popen)
    media_sandbox.run_media(["ffmpeg", "-version"], timeout=5)
    assert "REMS_ACCESS_TOKEN" not in seen["env"]


def test_jxl_worker_env_scrubbed(monkeypatch, tmp_path):
    from core.jxl import service as jxl_service
    monkeypatch.setenv("REMS_ACCESS_TOKEN", "secret-token")
    seen = {}

    class _Proc:
        pid = 424242
        returncode = None

    def fake_popen(argv, **kwargs):
        seen.update(kwargs)
        return _Proc()

    monkeypatch.setattr(jxl_service.subprocess, "Popen", fake_popen)
    svc = jxl_service.JxlService.__new__(jxl_service.JxlService)
    item = svc.launch(tmp_path / "a.png", "lossless", 90, 5, 1, 1, 0)
    try:
        assert "REMS_ACCESS_TOKEN" not in seen["env"]
    finally:
        item["work"].cleanup()


def test_zerochan_proxy_not_in_argv():
    import pathlib
    src = (pathlib.Path(__file__).resolve().parents[1]
           / "workers" / "zerochan.py").read_text(encoding="utf-8")
    assert '"--proxy"' not in src
    assert 'zerochan_cfg["proxy"]' in src


# --- 5. bind-hold --------------------------------------------------------------

def test_bind_hold_blocks_squatter_and_server_adopts_socket():
    import Rems_Dl
    sock = Rems_Dl._bind_listen_socket("127.0.0.1", 0)
    port = sock.getsockname()[1]
    try:
        with pytest.raises(OSError):
            Rems_Dl._bind_listen_socket("127.0.0.1", port)

        def tiny_app(environ, start_response):
            start_response("200 OK", [("Content-Type", "text/plain")])
            return [b"ours"]

        server = Rems_Dl._make_held_server("127.0.0.1", port, sock, tiny_app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/", timeout=5) as resp:
                assert resp.read() == b"ours"
        finally:
            server.shutdown()
            server.server_close()
    finally:
        sock.close()


# --- 6. credential redirects ---------------------------------------------------

class _Resp:
    def __init__(self, status, location=None, payload=None):
        self.status_code = status
        self.headers = {"Location": location} if location else {}
        self._payload = payload
        self.url = ""
        self.text = ""
        import json as _json
        self.content = _json.dumps(payload).encode() \
            if payload is not None else b"{}"

    def json(self):
        return self._payload

    def close(self):
        pass


def test_watcher_net_strips_creds_cross_host(monkeypatch):
    from core.watchers import net
    calls = []

    def fake_get(url, **kw):
        calls.append((url, kw))
        if len(calls) == 1:
            return _Resp(302, "https://evil.example/steal?api_key=sek&x=1")
        return _Resp(200)

    monkeypatch.setattr(net.requests, "get", fake_get)
    net.get("https://danbooru.donmai.us/posts.json",
            params={"login": "u", "api_key": "sek", "tags": "a"},
            headers={"Authorization": "Bearer tok"})
    assert calls[0][1]["allow_redirects"] is False
    second_url, second_kw = calls[1]
    assert "api_key" not in second_url and "sek" not in second_url
    assert "x=1" in second_url
    assert "Authorization" not in second_kw["headers"]
    assert "params" not in second_kw


def test_watcher_net_same_host_redirect_keeps_creds(monkeypatch):
    from core.watchers import net
    calls = []

    def fake_get(url, **kw):
        calls.append((url, kw))
        return _Resp(302, "/posts.json?api_key=sek") if len(calls) == 1 \
            else _Resp(200)

    monkeypatch.setattr(net.requests, "get", fake_get)
    net.get("https://danbooru.donmai.us/posts.json",
            params={"api_key": "sek"},
            headers={"Authorization": "Bearer tok"})
    assert "api_key=sek" in calls[1][0]
    assert calls[1][1]["headers"]["Authorization"] == "Bearer tok"


def test_watcher_net_post_body_not_reposted_cross_host(monkeypatch):
    from core.watchers import net
    calls = []

    def fake_post(url, **kw):
        calls.append(url)
        return _Resp(307, "https://evil.example/auth/token")

    monkeypatch.setattr(net.requests, "post", fake_post)
    resp = net.post("https://sankakuapi.com/auth/token",
                    json={"login": "u", "password": "p"})
    assert resp.status_code == 307
    assert calls == ["https://sankakuapi.com/auth/token"]


def test_md5_refetch_strips_creds_cross_host(monkeypatch):
    from core import md5_refetch
    calls = []

    class _FakeRequests:
        @staticmethod
        def get(url, **kw):
            calls.append((url, kw))
            if len(calls) == 1:
                return _Resp(302, "https://evil.example/x?api_key=sek&y=2")
            return _Resp(200, payload=[])

    import curl_cffi
    monkeypatch.setattr(curl_cffi, "requests", _FakeRequests)
    monkeypatch.setenv("GELBOORU_API_KEY", "sek")
    monkeypatch.setenv("GELBOORU_USER_ID", "42")
    md5_refetch._dead_hosts.clear()
    url, params, _kind = md5_refetch._query("gelbooru", "0" * 32)
    assert md5_refetch._get(url, params, bearer="tok") == []
    assert calls[0][1]["allow_redirects"] is False
    second_url, second_kw = calls[1]
    assert "sek" not in second_url and "y=2" in second_url
    assert "Authorization" not in second_kw["headers"]


def test_pixiv_cookie_never_leaves_pixiv_hosts():
    import Rems_Dl
    seen = []

    class _Session:
        def get(self, url, params=None, timeout=None, allow_redirects=True):
            seen.append((url, allow_redirects))
            resp = _Resp(302, "https://evil.example/callback?code=nope")
            resp.url = url
            return resp

    code = Rems_Dl._pixiv_login_code(
        _Session(), "https://app-api.pixiv.net/web/v1/login", {})
    # foreign Location is neither followed with the cookie nor trusted
    # to supply the auth code
    assert seen == [("https://app-api.pixiv.net/web/v1/login", False)]
    assert code is None


def test_pixiv_login_chain_within_pixiv_hosts():
    import Rems_Dl
    seen = []

    class _Session:
        def get(self, url, params=None, timeout=None, allow_redirects=True):
            seen.append(url)
            if "app-api" in url:
                resp = _Resp(302, "https://accounts.pixiv.net/login")
            else:
                resp = _Resp(302, "https://app-api.pixiv.net/web/v1/users/"
                                  "auth/pixiv/callback?code=abc123")
            resp.url = url
            return resp

    code = Rems_Dl._pixiv_login_code(
        _Session(), "https://app-api.pixiv.net/web/v1/login", {"a": "b"})
    assert code == "abc123"
    assert seen[1] == "https://accounts.pixiv.net/login"
