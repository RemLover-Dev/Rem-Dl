"""Sankaku watcher adapter: sankakuapi.com /posts (Bearer token, or
SANKA_LOGIN/SANKA_PASSWORD login)."""

import os
import threading
import time

from core.watchers.moe import fields, keep, query

__all__ = ["fields", "keep", "query"]  # re-exported: watchers engine + tests call <mod>.query(...)
from core.watchers.net import api_settings, dict_rows, get, post
from core.fastjson import response_json

LIMIT = 40
API = "https://sankakuapi.com"
NAME = "Sankaku"

# login token cache: _headers() runs per page, and re-authing on every
# page of a multi-page check hammered the auth endpoint (and could
# trip its rate limit mid-check). Keyed by the credentials themselves
# so a Settings change re-auths; TTL from expires_in when offered.
# The key is the credential tuple, compared in-process only:
# hashing a password with a fast hash for a cache key is exactly the
# weak-sensitive-data-hashing pattern, and nothing here is persisted.
_token_lock = threading.Lock()
_token_cache = {"key": None, "token": "", "until": 0.0}


def _login_token(login, pw, force=False, stale=None):
    key = (login, pw)
    with _token_lock:
        if (force and stale is not None and _token_cache["key"] == key
                and time.time() < _token_cache["until"]
                and (_token_cache["token"] != stale
                     or not _token_cache["token"])):
            # Another watcher already re-authed (or already failed:
            # the negative cache) for the token this caller found
            # dead. Without this, N watchers hitting 401 on the same
            # revoked token each force a fresh login POST in turn —
            # the lock serialized the stampede, it did not stop it.
            return _token_cache["token"]
        if (not force and _token_cache["key"] == key
                and time.time() < _token_cache["until"]):
            # a cached "" is a recent login failure (negative cache
            # below): bad credentials must not re-POST both auth
            # endpoints on every page of a check. force=True (the
            # 401/403 re-auth path) always bypasses.
            return _token_cache["token"]
        token, ttl = "", 1800.0
        for url in (f"{API}/auth/token",
                    "https://login.sankakucomplex.com/auth/token"):
            try:
                r = post(url, json={"login": login, "password": pw})
                if r.ok:
                    data = response_json(r) or {}
                    token = data.get("token") or data.get("access_token") or ""
                    if token:
                        try:
                            ttl = max(60.0, min(3600.0,
                                                float(data.get("expires_in")) - 60))
                        except (TypeError, ValueError):
                            pass
                        break
            except Exception:
                pass
        _token_cache.update(key=key, token=token,
                            until=time.time() + (ttl if token else 60.0))
        return token


def _headers(force=False, stale=None):
    h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
         "Accept": "application/json",
         "Referer": "https://www.sankakucomplex.com/"}
    token = os.getenv("SANKA_ACCESS_TOKEN", "")
    if not token:
        cfg = api_settings()
        login = cfg.get("sanka_login") or ""
        pw = cfg.get("sanka_password") or ""
        if login and pw:
            token = _login_token(login, pw, force=force, stale=stale)
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def fetch(api_tag, pid):
    """One page (1-based; pid stays 0-based)."""
    headers = _headers()
    resp = get(f"{API}/posts",
               params={"limit": LIMIT, "page": pid + 1, "tags": api_tag},
               headers=headers)
    if resp.status_code in (401, 403) and not os.getenv("SANKA_ACCESS_TOKEN"):
        # cached login token may have been revoked early: re-auth
        # once, naming the dead token so concurrent watchers share
        # the one re-auth instead of stampeding the login endpoint
        stale = headers.get("Authorization", "").removeprefix("Bearer ")
        resp = get(f"{API}/posts",
                   params={"limit": LIMIT, "page": pid + 1, "tags": api_tag},
                   headers=_headers(force=True, stale=stale))
    if resp.status_code in (401, 403, 429):
        raise RuntimeError(f"HTTP {resp.status_code}")
    resp.raise_for_status()
    return dict_rows(response_json(resp))
