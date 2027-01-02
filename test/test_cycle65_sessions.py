"""Cycle 65: per-login sessions + logout revocation.

Cookie rotation (Hanekawa, 2026-12-30): every new login invalidates
all previous sessions; only the newest cookie works.
"""
import json

from core.web_security import AccessGuard

TOKEN = "x" * 40


def _app(environ, start_response):
    body = b"protected"
    start_response("200 OK", [("Content-Type", "text/plain"),
                              ("Content-Length", str(len(body)))])
    return [body]


def _call(guard, method, path, cookie=None, body=None, bearer=None):
    payload = json.dumps(body).encode() if body is not None else b""
    environ = {
        "REQUEST_METHOD": method, "PATH_INFO": path, "SCRIPT_NAME": "",
        "SERVER_NAME": "127.0.0.1", "SERVER_PORT": "5000",
        "HTTP_HOST": "127.0.0.1:5000", "wsgi.input": __import__("io").BytesIO(payload),
        "CONTENT_LENGTH": str(len(payload)), "CONTENT_TYPE": "application/json",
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
    set_cookie = [v for k, v in r["headers"] if k.lower() == "set-cookie"][0]
    return set_cookie.split(";", 1)[0].split("=", 1)[1]


def test_new_login_invalidates_previous_sessions():
    guard = AccessGuard(_app, token=TOKEN)
    one = _login(guard)
    assert _call(guard, "GET", "/api/x", cookie=one)["status"] == 200
    two = _login(guard)
    assert one != two
    # previous cookie dies immediately, newest works
    assert _call(guard, "GET", "/api/x", cookie=one)["status"] == 401
    assert _call(guard, "GET", "/api/x", cookie=two)["status"] == 200
    assert len(guard._sessions) == 1

    r = _call(guard, "POST", "/auth/logout", cookie=two)
    assert r["status"] == 204
    set_cookie = [v for k, v in r["headers"] if k.lower() == "set-cookie"][0]
    assert "Max-Age=0" in set_cookie
    # logged-out session is dead too
    assert _call(guard, "GET", "/api/x", cookie=two)["status"] == 401


def test_concurrent_logins_leave_exactly_one_valid():
    import threading
    guard = AccessGuard(_app, token=TOKEN)
    cookies = []
    threads = [threading.Thread(
        target=lambda: cookies.append(_login(guard))) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    valid = [c for c in cookies
             if _call(guard, "GET", "/api/x", cookie=c)["status"] == 200]
    assert len(valid) == 1
    assert len(guard._sessions) == 1


def test_logout_requires_auth():
    guard = AccessGuard(_app, token=TOKEN)
    assert _call(guard, "POST", "/auth/logout")["status"] == 401
    assert _call(guard, "POST", "/auth/logout",
                 cookie="bogus")["status"] == 401


def test_many_logins_keep_only_latest():
    guard = AccessGuard(_app, token=TOKEN)
    first = _login(guard)
    latest = first
    for _ in range(64):
        latest = _login(guard)
    assert len(guard._sessions) == 1
    assert _call(guard, "GET", "/api/x", cookie=first)["status"] == 401
    assert _call(guard, "GET", "/api/x", cookie=latest)["status"] == 200


def test_expired_session_rejected():
    guard = AccessGuard(_app, token=TOKEN)
    cookie = _login(guard)
    key = guard._session_key(cookie)
    guard._sessions[key] = 0
    assert _call(guard, "GET", "/api/x", cookie=cookie)["status"] == 401
    assert key not in guard._sessions
