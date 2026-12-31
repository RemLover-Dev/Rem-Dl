"""Pixiv following-feed watcher -> persistent notifications.

Feed-based only: one paginated call to the account's own Following
timeline (/v2/illust/follow), no per-artist polling. gallery-dl remains
the downloader; this only records what's new so the UI can notify.
"""

import threading
import time
from urllib.parse import parse_qs, unquote

import requests

from core import notifications

FOLLOW_ENDPOINT = "/v2/illust/follow"

# pixiv's own accounts (campaign/news posts in the following feed) — never notify
SKIP_ARTIST_NAMES = {"pixiv", "pixiv事務局"}

STATE = {
    "watching": False,
    "checking": False,
    "last_check": None,
    "last_new": 0,
    "error": "",
    "pending_toast": 0,  # new works found but not yet toasted by the UI
}

_check_lock = threading.Lock()   # held for a whole check (may sit in rate-limit waits)
_state_lock = threading.Lock()   # guards pending_toast/_starting — GET must never block
_wakeup = threading.Event()
_emit_fn = None
_get_config_fn = dict
_log_fn = None
_hint_logged = False

TOKEN_HINT = [
    "[Pixiv] Refresh token missing or invalid — get a new one (same flow as gallery-dl oauth:pixiv):",
    "1. Open Settings → Pixiv and click 'Get login URL' (https://app-api.pixiv.net/web/v1/login?client=pixiv-android + a code_challenge)",
    "2. Log in; F12 → Network → select the last 'callback?state=...' entry",
    '3. Copy its "code" query value (the whole callback URL works too), paste it into the field, click "Get token"',
    "The code expires ~30 seconds after login — paste it quickly.",
]


def _log_token_hint():
    """Tell the user exactly how to get a token — once per app run."""
    global _hint_logged
    if _hint_logged or not _log_fn:
        return
    _hint_logged = True
    for line in TOKEN_HINT:
        try:
            _log_fn(line)
        except Exception:
            pass


def load_items():
    return notifications.items("pixiv")


def _stamp_check(ts):
    STATE["last_check"] = ts
    try:
        notifications.stamp_check("pixiv", ts)
    except Exception:
        # run_check never raises: a stamp persist failure must not lose
        # the pending toast on the success path or escape the error
        # path. The in-memory STATE stamp still paces this process;
        # seconds_until_due reads the persisted one, so a failed stamp
        # means one extra check next interval, not a hammer.
        pass


def last_check_ts():
    return notifications.last_check("pixiv")


def seconds_until_due():
    interval = interval_minutes() * 60
    # clamp both ends: a future last_check (clock moved back) must not
    # push the next scan past one interval
    return min(interval, max(0, interval - (time.time() - last_check_ts())))


def unread_count(items=None):
    if items is None:
        items = load_items()
    return sum(1 for i in items if not i.get("read"))


def _id_str(v):
    return str(v) if isinstance(v, (int, str)) and not isinstance(v, bool) and v else ""


def _str(v):
    return v if isinstance(v, str) else ""


def entry_from_work(w):
    if not isinstance(w, dict):
        w = {}
    u = w.get("user")
    if not isinstance(u, dict):
        u = {}
    urls = w.get("image_urls")
    if not isinstance(urls, dict):
        urls = {}
    return {
        "work_id": _id_str(w.get("id")),
        "title": _str(w.get("title")),
        "artist_id": _id_str(u.get("id")),
        "artist_name": _str(u.get("name")),
        "thumb": _str(urls.get("square_medium")),
        # canonical rating for the card's blur mark; missing/invalid
        # x_restrict stays "" (unknown) and the card blurs fail-closed
        "rating": {0: "safe", 1: "questionable", 2: "explicit"}.get(
            w.get("x_restrict")
            if isinstance(w.get("x_restrict"), int)
            and not isinstance(w.get("x_restrict"), bool) else -1, ""),
        "create_date": _str(w.get("create_date")),
        "discovered_at": time.time(),
        "read": False,
    }


def known_ids():
    return notifications.known("pixiv")


def ingest(works):
    """works: raw illust dicts, newest first. Returns the new entries."""
    entries = []
    for w in works or []:
        e = entry_from_work(w)
        if e["artist_name"].strip().lower() in SKIP_ARTIST_NAMES:
            continue
        if e["work_id"]:
            e["external_id"] = e["work_id"]
            entries.append(e)
    return notifications.ingest("pixiv", entries)


def clear_items():
    """Drop all notifications but remember their ids, so the next scan
    doesn't re-notify the same works."""
    notifications.clear("pixiv")


def mark_read(ids=None):
    # dedup check + write span one lock inside notifications: an ingest()
    # landing in between must not be clobbered by a stale write-back
    return notifications.mark_read("pixiv", ids)


def interval_minutes():
    """Follows cadence: fixed 30 min (app-API rate limits)."""
    return 30


def _build_api(cfg):
    from workers.pixiv import PixivAppAPI  # local: pulls PIL and friends
    session = requests.Session()
    if cfg.get("use_proxy") and isinstance(cfg.get("proxy_url"), str) and cfg["proxy_url"]:
        p = cfg["proxy_url"]
        session.proxies = {"http": p, "https": p}
    session.verify = cfg.get("verify_tls", True)
    def log(*_a, **_k):
        pass
    return PixivAppAPI(session, log, cfg.get("refresh_token") or "")


def _fetch_works(api, known):
    """One following feed walk: pages until a known work shows up (feed is
    newest-first) or the page cap is hit (caps the first-ever run)."""
    works = []
    params = {"restrict": "all"}
    for _ in range(3):
        data = api._call(FOLLOW_ENDPOINT, params)
        if not isinstance(data, dict):
            break
        batch = data.get("illusts")
        if not isinstance(batch, list):
            break
        batch = [w for w in batch if isinstance(w, dict)]
        works.extend(batch)
        if any(_id_str(w.get("id")) in known for w in batch):
            break
        nxt = data.get("next_url")
        if not isinstance(nxt, str) or not nxt:
            break
        qs = parse_qs(nxt.rpartition("?")[2])
        params = {k: unquote(v[0]) for k, v in qs.items()}
    return works


def run_check():
    """Fetch the feed and ingest. Never raises; returns {new, error, busy?}."""
    if not _check_lock.acquire(blocking=False):
        return {"new": 0, "error": STATE["error"], "busy": True}
    STATE["checking"] = True
    try:
        try:
            cfg = _get_config_fn() or {}
            if not cfg.get("refresh_token"):
                STATE["error"] = "No Pixiv refresh token — set it in Settings → Pixiv"
                _log_token_hint()
                _stamp_check(time.time())
                return {"new": 0, "error": STATE["error"]}
            api = _build_api(cfg)
            try:
                fresh = ingest(_fetch_works(api, known_ids()))
            finally:
                # real PixivAppAPI holds a requests.Session; the test fake
                # is a bare object — close only when present
                sess = getattr(api, "session", None)
                if sess is not None:
                    try:
                        sess.close()
                    except Exception:
                        pass  # a close failure must not mask a good ingest
            STATE["error"] = ""
            STATE["last_new"] = len(fresh)
            _stamp_check(time.time())
            if fresh:
                with _state_lock:
                    STATE["pending_toast"] += len(fresh)
            return {"new": len(fresh), "error": ""}
        except Exception as e:  # watcher failures must never take anything down
            STATE["error"] = str(e)[:300]
            _stamp_check(time.time())
            return {"new": 0, "error": STATE["error"]}
    finally:
        STATE["checking"] = False
        _check_lock.release()


def take_pending_toast():
    with _state_lock:
        n = STATE["pending_toast"]
        STATE["pending_toast"] = 0
    return n


def _notify(new_count):
    """Toast path: socket emit is authoritative; pending_toast only survives
    as the page-load fallback when the emit had no one to talk to."""
    delivered = False
    # pending_toast already includes this batch (run_check adds before
    # _notify) plus any earlier batch whose emit reached nobody:
    # report the whole pending total, or the earlier count would be
    # cleared below without ever being toasted. max() covers a
    # page-load take_pending_toast() racing in between.
    with _state_lock:
        amount = max(STATE["pending_toast"], new_count)
    if new_count and _emit_fn:
        try:
            # socket emit never raises with zero clients, so "no
            # exception" proved nothing and the pending toast was
            # cleared into the void: the emit fn must report whether
            # anyone was actually connected to receive it
            delivered = bool(_emit_fn({
                "source": "pixiv",
                "new": amount,
                "unread": notifications.unread(),
                "unread_by_source": notifications.unread_by_source(),
            }))
        except Exception:
            pass
    if delivered:
        with _state_lock:
            # subtract only what was emitted: a batch landing during
            # the emit stays pending for its own toast
            STATE["pending_toast"] = max(
                0, STATE["pending_toast"] - amount)


def _watch_loop():
    try:
        time.sleep(8)  # let the server + frontend come up first
        while True:
            try:
                due = seconds_until_due()
                if due <= 0:
                    res = run_check()
                    if res.get("new"):
                        _notify(res["new"])
                    due = seconds_until_due()
            except Exception:
                due = interval_minutes() * 60  # never let the watcher die silently
            # sleep the remaining wall-clock interval (manual checks reset it)
            _wakeup.wait(timeout=max(1, due))
            _wakeup.clear()
    finally:
        with _state_lock:
            STATE["watching"] = False


_starting = False


def check_now():
    """Manual check from the UI. Returns False if one is already running."""
    global _starting
    with _state_lock:
        if STATE["checking"] or _starting:
            return False
        _starting = True

    def _run():
        global _starting
        try:
            res = run_check()
            if res.get("new"):
                _notify(res["new"])
        finally:
            with _state_lock:
                _starting = False

    try:
        threading.Thread(target=_run, daemon=True).start()
    except Exception:
        with _state_lock:
            _starting = False
        return False
    return True


def start_watcher(get_config, emit_fn, log_fn=None):
    global _get_config_fn, _emit_fn, _log_fn
    _get_config_fn = get_config
    _emit_fn = emit_fn
    _log_fn = log_fn
    with _state_lock:
        if STATE["watching"]:
            return
        STATE["watching"] = True
    try:
        threading.Thread(target=_watch_loop, daemon=True).start()
    except BaseException:
        with _state_lock:
            STATE["watching"] = False
        raise
