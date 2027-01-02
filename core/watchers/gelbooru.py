"""Gelbooru watcher adapter: dapi json."""

from core.watchers.net import api_settings, dict_rows, get, std_fields
from workers.gelbooru import RATING_CODE_MAP, build_query
from core.fastjson import response_json

API = "https://gelbooru.com/index.php"
LIMIT = 100
NAME = "Gelbooru"


def query(tags, ratings):
    # dapi has no comma-OR for ratings; the negation trick ORs them
    return build_query(" ".join(str(t) for t in tags if str(t).strip()),
                       " ".join(str(r) for r in (ratings or [])))[0]


def keep(w, p):
    ratings = [str(r) for r in (w.get("ratings") or []) if str(r).strip()]
    if not ratings:
        return True
    _tag, allowed, _disp = build_query("", " ".join(ratings))
    # build_query fails closed on unrecognized tokens (allowed holds
    # the invalid sentinel); a missing/unknown post rating is not in
    # allowed either, so it never passes an active filter. Accept the
    # letter form too — dapi variants answer both.
    post = str(p.get("rating") or "").strip().lower()
    post = RATING_CODE_MAP.get(post, post)
    return post in allowed


def fetch(api_tag, pid):
    """One gelbooru page (0-based pid)."""
    params = {"page": "dapi", "s": "post", "q": "index", "tags": api_tag,
              "pid": pid, "limit": LIMIT, "json": 1}
    cfg = api_settings()
    api_key = cfg.get("gelbooru_api_key") or ""
    user_id = cfg.get("gelbooru_user_id") or ""
    if api_key and user_id:
        params["api_key"] = api_key
        params["user_id"] = user_id
    resp = get(API, params=params)
    if resp.status_code in (401, 403, 429):
        raise RuntimeError(f"HTTP {resp.status_code}")
    resp.raise_for_status()
    data = response_json(resp)
    posts = data.get("post") if isinstance(data, dict) else None
    # gelbooru returns a bare dict for a single-result page
    return dict_rows(posts if isinstance(posts, list) else [posts])


fields = std_fields
