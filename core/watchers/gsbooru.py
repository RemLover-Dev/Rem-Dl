"""Gsbooru watcher adapter: /api/posts with Bearer key (GSBOORU_API_KEY
env; generate one in gsbooru account settings)."""

from core.watchers.net import api_settings, dict_rows, get
from core.fastjson import response_json

LIMIT = 100
NAME = "Gsbooru"
API = "https://gsbooru.org/api/posts"
# rating is an integer {0: g, 1: s, 2: q, 3: e} (e empty live)
RATING_BY_INT = {0: "g", 1: "s", 2: "q", 3: "e"}


def _desired(ratings):
    return {str(r).strip().lower().rsplit(":", maxsplit=1)[-1]
            for r in (ratings or [])
            if str(r).strip().lower().rsplit(":", maxsplit=1)[-1]
            in ("g", "s", "q", "e")}


def query(tags, ratings):
    # tags param has no '-' exclusion (live-verified) — dashed tokens
    # become a local keep() filter; the rating param ORs comma lists and
    # all three codes == the whole site, same as no param. "e" has no
    # server code (empty live): sending only the g/s/q subset would
    # exclude explicit server-side, so an e-inclusive selection fetches
    # unfiltered and keep() applies the whole set locally — dropping e
    # here turned NSFW-only into all ratings.
    tag = " ".join(str(t) for t in tags
                   if str(t).strip() and not str(t).startswith("-"))
    desired = _desired(ratings)
    if "e" in desired:
        return tag, ""
    codes = sorted(desired)
    return tag, (",".join(codes) if codes and len(codes) < 3 else "")


_WORD_TO_LETTER = {"general": "g", "safe": "g", "sensitive": "s",
                   "questionable": "q", "explicit": "e"}


def keep(w, p):
    ratings = [r for r in (w.get("ratings") or []) if str(r).strip()]
    desired = _desired(ratings)
    if ratings and len(desired) != len(
            {str(r).strip().lower() for r in ratings}):
        return False  # unrecognized rating token: fail closed
    if desired:
        r = p.get("rating")
        if isinstance(r, bool):
            letter = ""
        elif isinstance(r, int) or (isinstance(r, str) and r.isdigit()):
            letter = RATING_BY_INT.get(int(r), "")
        else:
            letter = _WORD_TO_LETTER.get(str(r or "").strip().lower(),
                                         str(r or "").strip().lower())
        if letter not in desired:
            return False
    ex = {str(t)[1:] for t in (w.get("tags") or [])
          if str(t).startswith("-") and len(str(t)) > 1}
    if not ex:
        return True
    names = {t for t in str(p.get("tag_string") or "").split() if t}
    return not ex & names


def fetch(api_tag, pid):
    """One page (1-based; pid stays 0-based)."""
    tag, rating_param = api_tag
    key = api_settings().get("gsbooru_api_key") or ""
    if not key:
        raise RuntimeError("GSBOORU_API_KEY missing in Settings or .env")
    params = {"tags": tag, "page": pid + 1, "limit": LIMIT}
    if rating_param:
        params["rating"] = rating_param
    resp = get(API, params=params, headers={"Authorization": f"Bearer {key}"})
    if resp.status_code in (401, 403, 429):
        raise RuntimeError(f"HTTP {resp.status_code}")
    resp.raise_for_status()
    data = response_json(resp)
    return dict_rows(data.get("posts") if isinstance(data, dict) else None)


def fields(p):
    r = p.get("rating")
    if isinstance(r, bool):
        r = ""
    elif isinstance(r, int) or (isinstance(r, str) and r.isdigit()):
        r = RATING_BY_INT.get(int(r), "")
    else:
        # word ratings ("explicit") must surface as the same letter
        # keep() filters on, or notification rating checks misread them
        word = str(r or "").strip().lower()
        r = _WORD_TO_LETTER.get(word, word)
    # the API exposes no preview — the full file doubles as the thumb
    return (p.get("file_url") or "", r or "", p.get("file_url") or "")
