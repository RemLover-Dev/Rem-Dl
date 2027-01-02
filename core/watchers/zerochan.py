"""Zerochan watcher adapter: ?json API over curl_cffi/chrome131.
No created_at in the listing -> the baseline swallows everything.

When Zerochan credentials are set in Settings the watcher logs in
first (same ref/name/password/login form gallery-dl uses), so the
listing sees the account-visible posts the anonymous API hides —
matching the download worker, which prefers gallery-dl logged in
for exactly that reason. Credentials are never logged."""

import urllib.parse

from core import fastjson as json
from core.watchers.net import api_settings

LIMIT = 200
BASE = "https://www.zerochan.net"
NAME = "Zerochan"


def query(tags, _ratings):
    # AND via spaces inside one group; the site search has no negation —
    # dashed tokens are dropped (limitation, not filtered client-side)
    tag = " ".join(str(t) for t in tags
                   if str(t).strip() and not str(t).startswith("-"))
    return urllib.parse.quote_plus(tag.strip())


def _credentials(settings):
    return (str(settings.get("zerochan_login") or "").strip(),
            str(settings.get("zerochan_password") or "").strip())


def _login(session, settings):
    """Account login; True only when the account session is live.

    POST without following redirects so credentials never ride a
    redirect to another host; the session jar keeps the Set-Cookie
    account cookies (z_id/z_hash) for the listing request. False with
    no credentials configured means "anonymous by choice"; False with
    credentials set is a failure the caller must not paper over."""
    user, password = _credentials(settings)
    if not (user and password):
        return False
    try:
        resp = session.post(
            f"{BASE}/login",
            data={"ref": "/", "name": user, "password": password,
                  "login": "Login"},
            timeout=30, allow_redirects=False,
            headers={"Referer": f"{BASE}/login", "Origin": BASE},
            verify=bool(settings.get("verify_tls", True)))
        location = ""
        try:
            location = str(resp.headers.get("Location", "") or "")
        except Exception:
            pass
        return resp.status_code in (301, 302, 303, 307, 308) \
            and "/login" not in location
    except Exception:
        return False


def fetch(encoded_tag, pid):
    """One page (p is 1-based; pid stays 0-based)."""
    from curl_cffi import requests as curl_requests

    from core.database import get_settings
    st = get_settings()
    # credentials live in the API settings (.env), not SettingsManager
    # .config — passing `st` itself meant _login never saw them and
    # every listing silently ran anonymous
    cfg = dict(api_settings())
    cfg["verify_tls"] = st.get("verify_tls", True)
    s = curl_requests.Session(impersonate="chrome131")
    try:
        if st.get("use_proxy") and st.get("proxy_url"):
            setattr(s, "proxies", {"http": st.get("proxy_url"), "https": st.get("proxy_url")})
        if all(_credentials(cfg)) and not _login(s, cfg):
            # credentials are set but the account session is not live:
            # an anonymous listing would miss account-only posts while
            # the checkpoint advances past them, losing them for good
            raise RuntimeError(
                "Zerochan login failed — check credentials in Settings")
        url = f"{BASE}/{encoded_tag}?json=1&l={LIMIT}&p={pid + 1}"
        resp = s.get(url, timeout=30, allow_redirects=True,
                     headers={"Referer": "https://www.zerochan.net/",
                              "Accept": "application/json",
                              # a browser UA gets the "Checking browser..."
                              # interstitial; zerochan allows gallery-dl clients
                              "User-Agent": "gallery-dl"},
                     verify=bool(cfg["verify_tls"]))
        raw = getattr(resp, "content", None)
        if raw is None:
            raw = (resp.text or "").encode("utf-8", "ignore")
        if not raw or (resp.status_code != 200 and b'"items"' not in raw):
            raise RuntimeError(f"HTTP {resp.status_code}")
        try:
            data = json.loads(raw)
        except ValueError:
            # the template sometimes answers 500 with the real object wrapped in
            # junk ("{\r\n{...items...}\r\n</ul>"); re-anchor and stop at its end
            text = raw.decode("utf-8", "ignore")
            pos = text.find('"items"')
            if pos < 0:
                raise
            data = json.JSONDecoder().raw_decode("{" + text[pos:])[0]
        items = data.get("items") if isinstance(data, dict) else None
        return [p for p in items if isinstance(p, dict)] \
            if isinstance(items, list) else []
    finally:
        try:
            s.close()
        except Exception:
            pass


def fields(p):
    return (p.get("thumbnail") or p.get("thumb") or "",
            "", p.get("file_url") or p.get("full") or "")
