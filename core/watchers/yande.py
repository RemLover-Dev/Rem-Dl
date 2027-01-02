"""Yande.re watcher adapter: moebooru post.json (no auth)."""

from core.watchers.moe import fields, keep, query

__all__ = ["fields", "keep", "query"]  # re-exported: watchers engine + tests call <mod>.query(...)
from core.watchers.net import dict_rows, get
from core.fastjson import response_json

LIMIT = 100
NAME = "Yande.re"


def fetch(api_tag, pid):
    """One page (moebooru pages are 1-based; pid stays 0-based)."""
    resp = get("https://yande.re/post.json",
               params={"tags": api_tag, "page": pid + 1, "limit": LIMIT})
    if resp.status_code in (403, 429):
        raise RuntimeError(f"HTTP {resp.status_code}")
    resp.raise_for_status()
    return dict_rows(response_json(resp))
