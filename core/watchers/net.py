"""Shared plumbing for watcher source adapters. Engine imports adapters;
adapters must never import back (no circulars) — engine bits they need
come through here."""

from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import requests

from core.database import get_settings

RATING_TOKENS = {"rating:g", "rating:s", "rating:q", "rating:e"}

# danbooru's Cloudflare blocks python-requests' default UA (403), and its
# own API asks for an identifying agent — send what the downloader sends
DEFAULT_HEADERS = {
    "User-Agent": "Rems_Dl/6.0 (by RemLover on GitHub)",
    "Accept": "application/json",
}

# Query params that carry credentials (danbooru login/api_key, gelbooru
# api_key/user_id, konachan login/password_hash). requests re-sends the
# full URL on redirect, so a cross-host redirect would hand these to
# the other host; they are stripped when the origin changes.
_CRED_PARAMS = frozenset({
    "api_key", "login", "password_hash", "password", "user_id",
    "key", "token", "access_token", "auth",
})
_CRED_HEADERS = frozenset({"authorization", "cookie", "x-api-key"})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def api_settings():
    """Current API credentials. Reads .env too, so keys saved from the
    Settings UI are used even when os.environ was never updated."""
    return get_settings().load_api_settings()


def _headers(kw):
    merged = dict(DEFAULT_HEADERS)
    merged.update(kw.pop("headers", None) or {})
    return merged


def _origin(url):
    """(scheme, host, port), or None when the URL is unparseable — a
    redirect Location with a bad port ('example.com:99999', ':abc') or
    broken IPv6 literal makes urlsplit/.port raise ValueError, which
    used to crash the watcher instead of just not following the hop."""
    try:
        u = urlsplit(str(url))
        port = u.port or (443 if u.scheme == "https" else 80)
    except ValueError:
        return None
    return (u.scheme.lower(), (u.hostname or "").lower(), port)


def _strip_cred_query(url):
    u = urlsplit(str(url))
    kept = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True)
            if k.lower() not in _CRED_PARAMS]
    return urlunsplit((u.scheme, u.netloc, u.path, urlencode(kept), ""))


def _request(method, url, kw):
    """requests call with manual redirect following.

    Library-followed redirects re-send credential query params and
    manually-set Authorization/Cookie headers to whatever host the
    Location names. Here every hop is explicit: same-origin hops keep
    everything, cross-origin hops lose credential params/headers, a
    cross-origin redirect of a request WITH a body (sankaku login
    POST) is not followed at all, and non-http(s) targets are refused.
    """
    timeout = kw.pop("timeout", 30)
    kw.setdefault("verify", bool(get_settings().get("verify_tls", True)))
    kw.pop("allow_redirects", None)
    headers = _headers(kw)
    current = str(url)
    for _ in range(6):
        resp = getattr(requests, method.lower())(current, headers=headers,
                                timeout=timeout, allow_redirects=False, **kw)
        location = resp.headers.get("Location") \
            if resp.status_code in _REDIRECT_STATUSES else None
        if not location:
            return resp
        try:
            target = urljoin(current, location)
            scheme = urlsplit(target).scheme
        except ValueError:
            return resp  # unparseable Location (bad IPv6): not followable
        if scheme not in ("http", "https"):
            return resp
        target_origin = _origin(target)
        if target_origin is None:
            return resp  # bad port etc.: not followable
        cross_origin = _origin(current) != target_origin
        has_body = any(kw.get(k) is not None
                       for k in ("data", "json", "files"))
        if cross_origin and has_body and method.upper() not in ("GET", "HEAD"):
            return resp  # never re-post credentials to another host
        if cross_origin:
            target = _strip_cred_query(target)
            headers = {k: v for k, v in headers.items()
                       if k.lower() not in _CRED_HEADERS}
            kw.pop("auth", None)  # requests would rebuild Authorization
        # params belong to the first request only; the Location URL
        # carries its own query from here (requests does the same)
        kw.pop("params", None)
        if resp.status_code == 303 or (
                resp.status_code in (301, 302)
                and method.upper() not in ("GET", "HEAD")):
            method = "GET"
            for k in ("data", "json", "files"):
                kw.pop(k, None)
            headers = {k: v for k, v in headers.items()
                       if k.lower() not in ("content-length",
                                            "content-type")}
        try:
            resp.close()
        except Exception:
            pass
        current = target
    return resp


def get(url, **kw):
    return _request("GET", url, kw)


def post(url, **kw):
    return _request("POST", url, kw)


def dict_rows(data):
    """Adapter fetch contract: a list of post dicts. Error payloads
    (dicts), bare strings and junk rows become []/dropped instead of
    wedging the engine on posts[0]["id"]."""
    if not isinstance(data, list):
        return []
    return [p for p in data if isinstance(p, dict)]


def std_fields(p):
    """dapi / moebooru / sankaku post -> (thumb, rating, url)."""
    return (p.get("preview_url") or p.get("sample_url") or "",
            p.get("rating", ""), p.get("file_url") or "")
