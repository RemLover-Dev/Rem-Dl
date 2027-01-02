"""Safebooru watcher adapter: same dapi json as gelbooru (rating
metatags work via the same negation trick)."""

from core.watchers.gelbooru import keep as _gel_keep, query

__all__ = ["keep", "query"]  # re-exported: watchers engine + tests call <mod>.query(...)
from core.watchers.net import dict_rows, get, std_fields
from core.fastjson import response_json

API = "https://safebooru.org/index.php"
LIMIT = 100
NAME = "Safebooru"


def fetch(api_tag, pid):
    """One safebooru page (0-based pid)."""
    params = {"page": "dapi", "s": "post", "q": "index", "tags": api_tag,
              "pid": pid, "limit": LIMIT, "json": 1}
    resp = get(API, params=params, headers={"User-Agent": "Mozilla/5.0"})
    if resp.status_code in (401, 403, 429):
        raise RuntimeError(f"HTTP {resp.status_code}")
    resp.raise_for_status()
    # safebooru answers a bare list; gelbooru wraps it in {"post": [...]}
    data = response_json(resp)
    if isinstance(data, dict):
        data = data.get("post")
    return dict_rows(data if isinstance(data, list) else [data])


fields = std_fields


_SAFE = ("g", "s", "general", "safe")


def keep(w, p):
    # safebooru is a safe-only source: a post whose rating is missing
    # or not known-safe is an anomaly, never a notification — even
    # with no watcher rating filter set
    if str(p.get("rating") or "").strip().lower() not in _SAFE:
        return False
    return _gel_keep(w, p)
