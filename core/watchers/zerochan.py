"""Zerochan watcher adapter: ?json API over curl_cffi/chrome131.
No created_at in the listing -> the baseline swallows everything.

When Zerochan credentials are set in Settings the watcher logs in
first (same ref/name/password/login form gallery-dl uses), so the
listing sees the account-visible posts the anonymous API hides —
matching the download worker, which prefers gallery-dl logged in
for exactly that reason. Credentials are never logged."""

import json
import urllib.parse

LIMIT = 200
BASE = "https://www.zerochan.net"
NAME = "Zerochan"


def query(tags, _ratings):
    # AND via spaces inside one group; the site search has no negation —
    # dashed tokens are dropped (limitation, not filtered client-side)
    tag = " ".join(str(t) for t in tags
                   if str(t).strip() and not str(t).startswith("-"))
    return urllib.parse.quote_plus(tag.strip())


def _login(session, settings):
    """Best-effort account login; anonymous listing on any failure.

    POST without following redirects so credentials never ride a
    redirect to another host; the session jar keeps the Set-Cookie
    account cookies (z_id/z_hash) for the listing request."""
    user = str(settings.get("zerochan_login") or "").strip()
    password = str(settings.get("zerochan_password") or "").strip()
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
    s = curl_requests.Session(impersonate="chrome131")
    if st.get("use_proxy") and st.get("proxy_url"):
        setattr(s, "proxies", {"http": st.get("proxy_url"), "https": st.get("proxy_url")})
    _login(s, st)
    url = f"{BASE}/{encoded_tag}?json=1&l={LIMIT}&p={pid + 1}"
    resp = s.get(url, timeout=30, allow_redirects=True,
                 headers={"Referer": "https://www.zerochan.net/",
                          "Accept": "application/json",
                          # a browser UA gets the "Checking browser..."
                          # interstitial; zerochan allows gallery-dl clients
                          "User-Agent": "gallery-dl"},
                 verify=bool(st.get("verify_tls", True)))
    text = resp.text or ""
    if not text or (resp.status_code != 200 and '"items"' not in text):
        raise RuntimeError(f"HTTP {resp.status_code}")
    try:
        data = json.loads(text)
    except ValueError:
        # the template sometimes answers 500 with the real object wrapped in
        # junk ("{\r\n{...items...}\r\n</ul>"); re-anchor and stop at its end
        pos = text.find('"items"')
        if pos < 0:
            raise
        data = json.JSONDecoder().raw_decode("{" + text[pos:])[0]
    items = data.get("items") if isinstance(data, dict) else None
    return [p for p in items if isinstance(p, dict)] \
        if isinstance(items, list) else []


def fields(p):
    return (p.get("thumbnail") or p.get("thumb") or "",
            "", p.get("file_url") or p.get("full") or "")
