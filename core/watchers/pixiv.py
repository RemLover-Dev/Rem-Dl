"""Pixiv tag watcher: /v1/search/illust newest-first, same app-API token
as the follows notifier. Works carry create_date, so a fresh watcher
notifies posts made after it was created."""

import os
import threading

LIMIT = 30  # app-API search page size (offset = pid * LIMIT)
API = "/v1/search/illust"
NAME = "Pixiv"

# booru rating letter -> pixiv x_restrict (0 all-ages, 1 R-18, 2 R-18G);
# NSFW covers R18G because the shared rating box has no separate code
X_BY_CODE = {"g": {0}, "s": {0}, "q": {1}, "e": {1, 2}}

_api = None
_api_key = None
_api_lock = threading.RLock()  # fetch holds it across _get_api + _call


def query(tags, _ratings):
    # pixiv search is a plain AND of words; '-' has no meaning there
    words = [str(t).strip() for t in tags]
    return " ".join(t for t in words if t and not t.startswith("-"))


def _get_api():
    global _api, _api_key
    from core.database import get_settings
    from core.pixiv_notify import _build_api
    st = get_settings()
    cfg = {
        "use_proxy": st.get("use_proxy"),
        "proxy_url": st.get("proxy_url"),
        "verify_tls": st.get("verify_tls", True),
        "refresh_token": (st.load_api_settings().get("pixiv_refresh_token")
                          or os.getenv("PIXIV_REFRESH_TOKEN", "")),
    }
    if not cfg["refresh_token"]:
        raise RuntimeError("set a refresh token in Settings → Pixiv")
    # cache key covers every input _build_api bakes into the session:
    # keying on the token alone kept a stale proxy/TLS config alive
    # after the user changed it in Settings
    key = (cfg["refresh_token"], bool(cfg["use_proxy"]),
           cfg["proxy_url"] if cfg["use_proxy"] else None,
           bool(cfg["verify_tls"]))
    with _api_lock:
        if _api is None or _api_key != key:
            old = _api
            _api = _build_api(cfg)
            _api_key = key
            sess = getattr(old, "session", None)
            if sess is not None:
                try:
                    sess.close()
                except Exception:
                    pass
        return _api


def fetch(api_tag, pid):
    if not api_tag:
        raise RuntimeError("enter at least one tag")
    # one shared session across pool threads: serialize calls so a
    # token refresh inside _call cannot race another thread's request
    with _api_lock:
        data = _get_api()._call(API, {
            "word": api_tag,
            "sort": "date_desc",
            "search_target": "partial_match_for_tags",
            "offset": pid * LIMIT,
            "limit": LIMIT,
        })
    posts = data.get("illusts") if isinstance(data, dict) else None
    posts = [p for p in posts if isinstance(p, dict)] \
        if isinstance(posts, list) else []
    # the engine's baseline cutoff reads created_at, pixiv calls it create_date
    for p in posts:
        p["created_at"] = p.get("create_date") or ""
    return posts


def _restrict(p):
    """x_restrict as int 0/1/2, or None when missing/invalid. Missing
    used to read as 0 (all-ages), leaking unrated works into a
    Safe-only watcher; bool is not a rating either."""
    v = p.get("x_restrict")
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v if v in (0, 1, 2) else None
    if isinstance(v, str) and v.strip() in ("0", "1", "2"):
        return int(v.strip())
    return None


def keep(w, p):
    codes = {str(r).strip().lower().rsplit(":", maxsplit=1)[-1]
             for r in (w.get("ratings") or []) if str(r).strip()}
    if codes:
        # an unrecognized code contributes nothing (it used to default
        # to {0}/safe); codes with no known mapping match nothing
        allowed = set().union(*(X_BY_CODE.get(c, set()) for c in codes))
        restrict = _restrict(p)
        if restrict is None or restrict not in allowed:
            return False
    ex = {str(t)[1:].lower() for t in (w.get("tags") or [])
          if str(t).startswith("-") and len(str(t)) > 1}
    if ex:
        names = {str(t.get("name") if isinstance(t, dict) else t).lower()
                 for t in (p.get("tags") or [])}
        if ex & names:
            return False
    return True


def fields(p):
    urls = p.get("image_urls") if isinstance(p.get("image_urls"), dict) else {}
    meta = (p.get("meta_single_page")
            if isinstance(p.get("meta_single_page"), dict) else {})
    thumb = urls.get("square_medium") or urls.get("medium") or ""
    url = (meta.get("original_image_url") or urls.get("large")
           or urls.get("medium") or "")
    # rating letter for the notification card's blur mark; unknown
    # stays "" and the card blurs fail-closed
    letter = {0: "g", 1: "q", 2: "e"}.get(_restrict(p), "")
    return thumb, letter, url
