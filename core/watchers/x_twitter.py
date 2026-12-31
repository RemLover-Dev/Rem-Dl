"""X (Twitter) account watcher: `from:<handle> filter:media` via twscrape.

Search pagination is an opaque cursor (no offset), so this adapter walks
the new window in one call and exposes fetch_pages instead of fetch;
the engine stores no page cursor for it. The window starts at the
checkpoint tweet's snowflake timestamp, so a failed check never skips
posts — but the walk is bounded like every other watcher's per-check
scan (see MAX_WINDOW): re-enabling after a long disable must not
materialize the account's whole history and flood/evict the shared
notification store.
"""

import asyncio
import os
import time

from workers.x_twitter import TWSCRAPE_DB, TWSCRAPE_DB_LOCK, XWorker


def _chmod_pool_db():
    """twscrape's account pool DB holds session cookies — keep it owner-only."""
    try:
        os.chmod(TWSCRAPE_DB, 0o600)
    except OSError:
        pass

LIMIT = 20  # engine cap math only; fetch_pages returns the bounded window
# per-check bound mirroring the engine's MAX_PAGES_PER_CHECK (10) pages
# for paged sources: 10 * LIMIT posts. Paged sources resume deeper via
# scan_pid; X has no resumable cursor, so an over-cap window fails the
# check (checkpoint untouched, error recorded) instead of truncating —
# truncating would advance the checkpoint past un-notified posts.
MAX_WINDOW = 10 * LIMIT
NAME = "X (Twitter)"
OVERLAP = 120  # seconds of slack on since_time; dedup drops the repeats
SNOWFLAKE_EPOCH_MS = 1288834974657


def _single_tag(tags):
    """The one account handle an X watcher watches. Extra tags used
    to be silently ignored, so a watcher configured with two handles
    only ever checked the first — fail loudly instead."""
    cleaned = [t for t in (tags or [])
               if isinstance(t, str) and t.strip()]
    if len(cleaned) > 1:
        raise RuntimeError(
            "X watcher takes one account handle — remove the extra tags")
    return cleaned[0] if cleaned else ""


def query(tags, _ratings):
    handle = XWorker.normalize_handle(_single_tag(tags))
    if not handle:
        raise RuntimeError("enter an account handle (e.g. @artist)")
    return f"from:{handle} filter:media -filter:retweets"


def _since(w):
    """Start of the new window: the checkpoint tweet's own timestamp (X ids
    are snowflakes). Falls back to the baseline for a first check."""
    try:
        cid = int(w.get("last_seen_post_id") or 0)
    except (TypeError, ValueError):
        cid = 0
    if cid > 0:
        return max(0, ((cid >> 22) + SNOWFLAKE_EPOCH_MS) // 1000 - OVERLAP)
    try:
        base = float(w.get("baseline_at") or w.get("last_checked_at") or 0)
    except (TypeError, ValueError):
        base = 0
    return int(base - OVERLAP) if base > 0 else int(time.time()) - 86400


def _post(t):
    photos = t.media.photos if t.media else []
    return {
        "id": str(t.id),
        "created_at": t.date.timestamp() if t.date else 0,
        "thumb": photos[0].url if photos else "",
        "photos": [p.url for p in photos],
    }


async def _walk(q, handle, since, cap=MAX_WINDOW + 1):
    try:
        from twscrape import API, AccountsPool
    except ImportError as exc:
        raise RuntimeError("twscrape is not installed — run: pip install twscrape") from exc
    from core.database import get_settings
    st = get_settings()
    cfg = st.load_api_settings()
    cookies = XWorker.load_cookie_string(cfg.get("x_cookies") or "")
    username = (cfg.get("x_username") or "").strip()
    if not cookies or not username:
        raise RuntimeError("set X cookies + username in Settings")
    pool = AccountsPool(db_file=TWSCRAPE_DB)
    _chmod_pool_db()
    await pool.add_account_cookies(username, cookies)
    proxy = st.get("proxy_url") if st.get("use_proxy") else None
    api = API(pool=pool, proxy=proxy or None)
    if not any(x["logged_in"] for x in await pool.accounts_info()):
        raise RuntimeError("no account could log in — fix cookies in Settings")
    out = []
    async for t in api.search(f"{q} since_time:{since}", limit=-1):
        if t.retweetedTweet is not None:
            continue
        if (t.user.username or "").lower() != handle.lower():
            continue
        out.append(t)
        if len(out) >= cap:
            # stop walking: the caller decides overflow vs baseline
            # truncation, but the whole history is never materialized
            break
    return out


def fetch_pages(api_tag, w):
    handle = XWorker.normalize_handle(_single_tag(w.get("tags")))
    initialized = bool(w.get("initialized"))
    # one extra post is the overflow sentinel for an initialized
    # watcher; a baseline (first) check only needs the newest window,
    # older posts are swallowed as pre-existing noise by the engine
    cap = MAX_WINDOW + 1 if initialized else MAX_WINDOW
    # Serialize on the shared twscrape pool DB: several X watchers
    # (pool threads) plus a download scan used to upsert the same
    # account row and search on it concurrently.
    with TWSCRAPE_DB_LOCK:
        tweets = asyncio.run(_walk(api_tag, handle, _since(w), cap))
    if initialized and len(tweets) > MAX_WINDOW:
        raise RuntimeError(
            f"too many new posts since the last check (over {MAX_WINDOW})"
            " — check skipped so notifications are not flooded; edit the"
            " watcher's tags/ratings to re-baseline it")
    return [_post(t) for t in tweets[:MAX_WINDOW]]


def fields(p):
    thumb = p.get("thumb") or ""
    if thumb and "?" not in thumb:
        thumb += "?name=360x360"
    photos = p.get("photos")
    url = photos[0] if isinstance(photos, list) and photos else ""
    if url:
        url = XWorker.orig_photo_url(url)[1]
    return thumb, "", url
