"""Configurable tag watchers -> shared notifications.

One centralized scheduler with a small bounded pool: each enabled, due
watcher runs check_watcher() -- a bounded, resumable newest-first scan of
a tag feed -- so one slow site cannot starve the rest. Every site is adapted behind its own module
(core/watchers/<site>.py exposing query/fetch/fields/LIMIT and an
optional keep(w, post) filter); the checkpoint/baseline engine here is
source-agnostic. Cursor-paged sites (X) expose fetch_pages(api_tag, w)
instead of fetch: it returns the whole new window in one call.

Checkpoint rules:
  * first check with results = baseline: only posts uploaded after the
    watcher was created/last reconfigured are notified, older ones are
    pre-existing noise (legacy watchers without baseline_at swallow all;
    sources without created_at swallow their baseline too);
  * last_seen_post_id only advances after a scan successfully reaches it
    (or exhausts the result set) -- a failed or capped check never skips
    posts silently;
  * a cap-hit keeps the checkpoint untouched, records an error, and
    resumes deeper via scan_pid on the next check.

Test seam: each adapter's fetch() is monkeypatchable directly
(monkeypatch.setattr(watchers.<site>, "fetch", fake)).
"""

import datetime
import math
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from core import notifications
from core.database import DATABASE_DIR, DatabaseManager, env_float, get_settings

WATCHERS_FILE = os.path.join(DATABASE_DIR, "watchers.json")
MAX_PAGES_PER_CHECK = 10   # bounded scan per check (resumable via scan_pid)
# ponytail: unreachable checkpoint after 100 pages -> re-baseline instead
# of paging through a site's whole history forever
MAX_CYCLE_PAGES = 100
# operator env, but a negative/NaN/inf pause would raise inside every
# multi-page check after page 0 and wedge the checkpoint
_pause = env_float("ANTI_BAN_PAUSE", 3.0)
ANTI_BAN_PAUSE = min(60.0, max(0.0, _pause)) if math.isfinite(_pause) else 3.0

from core.watchers import (  # noqa: E402
    anime_dl,
    danbooru,
    eshuushuu,
    gelbooru,
    gsbooru,
    konachan,
    pixiv,
    rule34,
    safebooru,
    sankaku,
    x_twitter,
    yande,
    zerochan,
)
from core.watchers.net import RATING_TOKENS  # noqa: E402

_ADAPTERS = {
    "gelbooru": gelbooru,
    "danbooru": danbooru,
    "safebooru": safebooru,
    "rule34": rule34,
    "konachan": konachan,
    "yande": yande,
    "sankaku": sankaku,
    "gsbooru": gsbooru,
    "zerochan": zerochan,
    "eshuushuu": eshuushuu,
    "anime_dl": anime_dl,
    "pixiv": pixiv,
    "x": x_twitter,
}
SOURCES = tuple(_ADAPTERS)
# sources whose adapter actually applies a rating filter; the rest
# (rule34/zerochan/eshuushuu/anime_dl/x) ignore ratings entirely, so
# accepting ratings for them silently notified explicit posts under
# a Safe-only selection
RATING_SOURCES = frozenset(
    {"gelbooru", "danbooru", "safebooru", "konachan", "yande",
     "sankaku", "gsbooru", "pixiv"})

_lock = threading.RLock()
_wakeup = threading.Event()
_STATE = {"running": False}
_emit_fn = None
_log_fn = None
_INFLIGHT = set()
_INFLIGHT_LOCK = threading.Lock()
_POOL = None
# wid -> epoch until which the scheduler must not resubmit. Set when a
# check's result could not be persisted (disk full, store locked): the
# stored last_checked_at never moved, so without this the watcher stays
# due and the loop resubmits it in a tight hammer against the site.
_FAIL_BACKOFF = {}


# ---------- store ----------

def _num(v, default=0.0):
    try:
        out = float(v)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _load():
    """Load + repair the store shape. Valid JSON with the wrong shape
    (hand-edit, legacy migration, partial restore) must not kill the
    scheduler thread or 500 the CRUD routes: non-list/non-dict entries
    are dropped and numeric runtime fields are coerced/clamped."""
    with _lock:
        raw = DatabaseManager.load_json(WATCHERS_FILE)
        if not isinstance(raw, dict):
            raw = {}
        ws = raw.get("watchers")
        clean = []
        for w in ws if isinstance(ws, list) else []:
            if not isinstance(w, dict) or not isinstance(w.get("watcher_id"), str) \
                    or not w["watcher_id"]:
                continue
            w = dict(w)
            w["interval_minutes"] = max(5, min(1440, int(_num(w.get("interval_minutes"), 5)) or 5))
            # A future stamp (clock skew, hand-edit) would park the
            # watcher until that date; the clamp is in-memory only, so
            # clamping to now would move with every reload and never
            # come due. Clamp to due-now instead.
            last = max(0.0, _num(w.get("last_checked_at")))
            if last > time.time():
                last = time.time() - w["interval_minutes"] * 60
            w["last_checked_at"] = last
            w["scan_pid"] = max(0, int(_num(w.get("scan_pid"))))
            if w.get("baseline_at") is not None:
                baseline = _num(w.get("baseline_at"))
                # future baseline: unknown creation time, swallow-all
                w["baseline_at"] = baseline if 0 < baseline <= time.time() else None
            if w.get("last_seen_post_id") is not None:
                w["last_seen_post_id"] = str(w["last_seen_post_id"])
            if w.get("scan_newest_id") is not None:
                w["scan_newest_id"] = str(w["scan_newest_id"])
            w["tags"] = [t for t in w["tags"] if isinstance(t, str)] \
                if isinstance(w.get("tags"), list) else []
            w["ratings"] = [r for r in w["ratings"] if isinstance(r, str)] \
                if isinstance(w.get("ratings"), list) else []
            if isinstance(w.get("enabled"), str):
                w["enabled"] = w["enabled"].strip().lower() in ("1", "true", "yes", "on")
            clean.append(w)
        raw["watchers"] = clean
        return raw


def _save(raw):
    DatabaseManager.save_json(WATCHERS_FILE, raw)


def list_watchers(source=None):
    with _lock:
        ws = _load()["watchers"]
        return [dict(w) for w in ws if source is None or w.get("source") == source]


def _set_runtime(wid, fields, snapshot=None):
    """Persist checkpoint/scan/status fields without racing CRUD.

    snapshot: the watcher copy check_watcher ran with. When a CRUD update
    re-baselined the watcher mid-check (tags/ratings changed -> stored
    initialized dumped back to False), the snapshot's checkpoint/cursor
    verdicts belong to the OLD query — writing them would resurrect the old
    cursor and re-flood old posts under the new tags. The write is skipped
    instead; the next cycle runs on the fresh baseline."""
    with _lock:
        raw = _load()
        for w in raw["watchers"]:
            if w["watcher_id"] == wid:
                if snapshot is not None and (
                        # disabled mid-check: suppressing the ingest
                        # but advancing the checkpoint would skip
                        # these posts for good on re-enable
                        not w.get("enabled")
                        or (snapshot.get("initialized") and not w.get("initialized"))
                        # reconfigured mid-check (incl. during baseline):
                        # baseline_at/tags/ratings moved under us, so this
                        # verdict belongs to the old query
                        or int(_num(snapshot.get("config_rev")))
                        != int(_num(w.get("config_rev")))):
                    return None
                w.update(fields)
                _save(raw)
                return dict(w)
    return None


def _clean(data):
    """Validate + normalize patch fields. Returns (cleaned, error)."""
    if not isinstance(data, dict):
        return None, "JSON object required"
    out = {}
    if "tags" in data:
        raw_tags = data.get("tags")
        if not isinstance(raw_tags, list) or not all(isinstance(t, str) for t in raw_tags):
            return None, "tags must be a list of strings"
        tags = [t.strip().lower() for t in raw_tags if t.strip()]
        if not tags:
            return None, "at least one tag is required"
        if len(tags) > 50 or any(len(t) > 200 for t in tags):
            return None, "too many tags (max 50, 200 chars each)"
        out["tags"] = tags
    if "ratings" in data:
        raw_ratings = data.get("ratings")
        if not isinstance(raw_ratings, list) or not all(isinstance(r, str) for r in raw_ratings):
            return None, "ratings must be a list of strings"
        ratings = list(dict.fromkeys(r.strip() for r in raw_ratings if r.strip()))
        bad = [r for r in ratings if r not in RATING_TOKENS]
        if bad:
            return None, f"unknown rating: {bad[0]}"
        out["ratings"] = ratings
    if "interval_minutes" in data:
        try:
            iv = int(data["interval_minutes"])
        except (TypeError, ValueError, OverflowError):
            return None, "interval must be a number of minutes"
        out["interval_minutes"] = max(5, min(1440, iv))
    if "enabled" in data:
        if not isinstance(data["enabled"], bool):
            return None, "enabled must be true or false"
        out["enabled"] = data["enabled"]
    return out, None


def create(data):
    if not isinstance(data, dict):
        return None, "JSON object required"
    source = str(data.get("source") or "")
    if source not in SOURCES:
        return None, f"unsupported source: {source or '?'}"
    fields, err = _clean(data)
    if err or fields is None:
        return None, err
    if fields.get("ratings") and source not in RATING_SOURCES:
        return None, f"ratings are not supported by {source}"
    if not fields.get("tags"):
        return None, "at least one tag is required"
    w = {
        "watcher_id": "w_" + uuid.uuid4().hex[:8],
        "source": source,
        "tags": fields["tags"],
        "ratings": fields.get("ratings") or [],
        "interval_minutes": fields.get("interval_minutes") or 5,
        "enabled": fields.get("enabled", True),
        "initialized": False,
        "baseline_at": time.time(),
        "last_seen_post_id": None,
        "last_checked_at": 0,
        "scan_pid": 0,
        "scan_newest_id": None,
        "error": "",
    }
    with _lock:
        raw = _load()
        raw["watchers"].append(w)
        _save(raw)
    _wakeup.set()
    return dict(w), None


def update(wid, data):
    fields, err = _clean(data)
    if err or fields is None:
        return None, err
    with _lock:
        raw = _load()
        w = next((x for x in raw["watchers"] if x["watcher_id"] == wid), None)
        if w is None:
            return None, "watcher not found"
        if fields.get("ratings") and w.get("source") not in RATING_SOURCES:
            return None, f"ratings are not supported by {w.get('source')}"
        config_changed = any(k in fields and fields[k] != w.get(k)
                             for k in ("tags", "ratings"))
        if "enabled" in fields and fields["enabled"] != bool(w.get("enabled")):
            # invalidate any in-flight snapshot: a check that started
            # before the toggle must not notify/persist after it,
            # even if the watcher is toggled back on mid-check
            w["config_rev"] = int(_num(w.get("config_rev"))) + 1
        w.update(fields)
        if config_changed:
            # a different result set needs a fresh baseline: no flood of
            # old posts, no stale checkpoint from the old query
            w.update({"initialized": False, "last_seen_post_id": None,
                      "baseline_at": time.time(), "last_checked_at": 0,
                      "config_rev": int(_num(w.get("config_rev"))) + 1,
                      "scan_pid": 0, "scan_newest_id": None, "error": ""})
        _save(raw)
        out = dict(w)
    with _INFLIGHT_LOCK:
        _FAIL_BACKOFF.pop(wid, None)  # reconfigured: run on the new terms
    _wakeup.set()
    return out, None


def remove(wid):
    with _lock:
        raw = _load()
        keep = [w for w in raw["watchers"] if w["watcher_id"] != wid]
        if len(keep) == len(raw["watchers"]):
            return False
        raw["watchers"] = keep
        _save(raw)
    with _INFLIGHT_LOCK:
        _FAIL_BACKOFF.pop(wid, None)
    _wakeup.set()
    return True




# ---------- shared check engine ----------

def _source(src):
    """Per-site adapter module. Unknown source is an error, never a
    silent query against a different site under the wrong name."""
    mod = _ADAPTERS.get(src)
    if mod is None:
        raise ValueError(f"unsupported watcher source: {src!r}")
    return mod


def _ts_flex(v):
    """created_at in any site's format -> epoch (0 if unparseable)."""
    if v is None:
        return 0.0
    if isinstance(v, (int, float)):
        # inf would pin the baseline cutoff in the future forever and
        # nan poisons every comparison; both are "unparseable" here,
        # same as the numeric-string branch below already treats them
        epoch = float(v)
        return epoch if math.isfinite(epoch) else 0.0
    s = str(v).strip()
    try:
        epoch = float(s)  # numeric-string epoch
        return epoch if math.isfinite(epoch) else 0.0
    except ValueError:
        pass
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:  # sites emit UTC; local-time reading shifts baseline
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except ValueError:
        pass
    try:
        return datetime.datetime.strptime(
            s, "%a %b %d %H:%M:%S %z %Y").timestamp()
    except ValueError:
        return 0.0


def _collect(posts, checkpoint, fresh, keep):
    """Append until the checkpoint id appears (feed is newest-first)."""
    for p in posts:
        if not isinstance(p, dict) or p.get("id") is None:
            continue  # id-less posts can never checkpoint or dedup
        if str(p.get("id")) == checkpoint:
            return fresh, True
        try:
            if keep and not keep(p):
                continue
        except Exception:
            continue  # one malformed post must not wedge the watcher
        fresh.append(p)
    return fresh, False


def _entries(w, posts):
    title = " \u2022 ".join(w.get("tags") or [])[:120]
    fields = _source(w.get("source")).fields
    out = []
    for p in posts:
        if not isinstance(p, dict) or p.get("id") is None:
            continue
        try:
            thumb, rating, url = fields(p)
        except Exception:
            continue
        out.append({
            "external_id": str(p.get("id")),
            "watcher_id": w["watcher_id"],
            "created_at": time.time(),
            "read": False,
            "title": title,
            # cheap thumb: the site's own preview, never the full-res file
            "thumb": str(thumb)[:2000] if thumb else thumb,
            "rating": rating,
            "metadata": {"tags": w.get("tags") or [],
                         "ratings": w.get("ratings") or [],
                         "post_id": str(p.get("id")),
                         "url": str(url)[:2000] if url else url},
        })
    return out


def _still_current(w):
    """False when the watcher was disabled/reconfigured/deleted
    mid-check: its results belong to the old state and must not be
    ingested or announced."""
    cur = next((x for x in list_watchers() if x["watcher_id"] == w["watcher_id"]), None)
    return (cur is not None and bool(cur.get("enabled"))
            and int(_num(cur.get("config_rev"))) == int(_num(w.get("config_rev"))))


def _backoff(w):
    """Park this watcher in memory after a persist failure."""
    wid = w.get("watcher_id") if isinstance(w, dict) else None
    if not isinstance(wid, str) or not wid:
        return
    interval = max(5, min(1440, int(_num(w.get("interval_minutes"), 5)) or 5))
    with _INFLIGHT_LOCK:
        _FAIL_BACKOFF[wid] = time.time() + min(interval * 60, 900)


def check_watcher(w):
    """One watcher check. Never raises; returns {new, error}."""
    if not isinstance(w, dict) or not isinstance(w.get("watcher_id"), str) \
            or not w["watcher_id"]:
        return {"new": 0, "error": "watcher has no id"}
    try:
        result = _check_watcher(w)
    except Exception as exc:
        # Escaped the engine's own handler — in practice a persist
        # failure on a success path. The stored stamp never moved, so
        # back off in memory instead of resubmitting every tick.
        _backoff(w)
        return {"new": 0, "error": f"watcher check failed: {exc}"[:300]}
    if not result.get("error") or result.get("healthy"):
        # a healthy-but-capped check persisted fine; leaving the old
        # backoff parked it past its interval for no reason
        with _INFLIGHT_LOCK:
            _FAIL_BACKOFF.pop(w["watcher_id"], None)
    return result


def _check_watcher(w):
    wid = w.get("watcher_id")
    src = w.get("source")
    # The snapshot may have sat in the pool queue (or the manual-run
    # list) while the user disabled/deleted/reconfigured the watcher:
    # revalidate against the store before fetching anything. A
    # snapshot with no stored record (direct internal call) keeps
    # the old path; _still_current still gates its ingest.
    _stored = next((x for x in list_watchers()
                    if x["watcher_id"] == wid), None)
    if _stored is not None and (not _stored.get("enabled")
            or int(_num(_stored.get("config_rev")))
            != int(_num(w.get("config_rev")))):
        return {"new": 0, "error": ""}
    mod = None
    try:
        mod = _source(src)
        if w.get("ratings") and src not in RATING_SOURCES:
            # stored before the create/update guard (or hand-edited):
            # the adapter would ignore the filter, so fail the check
            # instead of notifying unfiltered
            raise ValueError(
                "ratings are not supported by this source; "
                "clear the rating selection")
        api_tag = mod.query(w.get("tags") or [], w.get("ratings") or [])
        keep_fn = getattr(mod, "keep", None)
        # adapter contract is keep(watcher, post) -- it may read the
        # watcher's tags/ratings, so bind the watcher here
        keep = (lambda p: keep_fn(w, p)) if keep_fn else None
        limit = mod.LIMIT
        pid = int(w.get("scan_pid") or 0)
        checkpoint = w.get("last_seen_post_id")
        cycle_newest = w.get("scan_newest_id")
        if pid > 0 and not cycle_newest:
            # legacy resumed state (scan_pid persisted before
            # scan_newest_id existed, or hand-edited): the top of
            # the feed was never recorded, so finishing this scan
            # would fall back to the old checkpoint and force a
            # full rescan every cycle. Restart from page 0 so
            # cycle_newest is captured; dedup prevents re-notify.
            pid = 0
        fresh = []
        reached = exhausted = False
        pages_done = 0

        if pid == 0:
            fetch_pages = getattr(mod, "fetch_pages", None)
            if fetch_pages:
                # cursor-paged sites (X): the adapter returns the new
                # window at once, so there is no page cursor to resume.
                # The adapter bounds its own walk (MAX_WINDOW) and fails
                # an over-cap check rather than truncating, since cutting
                # here would advance the checkpoint past posts that were
                # never notified
                posts = fetch_pages(api_tag, w) or []
                pages_done = MAX_PAGES_PER_CHECK
            else:
                # a site ignoring `limit` must not blow up memory: the
                # page bound is ours to enforce, not the adapter's promise
                posts = (mod.fetch(api_tag, 0) or [])[:limit]
                pages_done = 1
            posts = [p for p in posts if isinstance(p, dict) and p.get("id") is not None]
            if not posts:
                _set_runtime(wid, {"last_checked_at": time.time(), "error": ""},
                             snapshot=w)
                return {"new": 0, "error": ""}
            if not w.get("initialized"):
                # baseline: only notify posts uploaded after baseline_at
                # (creation / last reconfig); older ones are pre-existing
                # noise. Legacy watchers without baseline_at = unknown
                # creation time -> conservative swallow-all.
                # ponytail: window = newest page only; a busier
                # tag offline longer loses the tail -- paginate the
                # baseline if that ever bites
                cutoff = _num(w.get("baseline_at"))
                fresh = []
                for p in posts:
                    try:
                        if 0 < cutoff <= _ts_flex(p.get("created_at")) and (not keep or keep(p)):
                            fresh.append(p)
                    except Exception:
                        continue
                new_entries = (notifications.ingest(w["source"],
                                                    _entries(w, fresh))
                               if fresh and _still_current(w) else [])
                _set_runtime(wid, {"initialized": True,
                                   "last_seen_post_id": str(posts[0]["id"]),
                                   "last_checked_at": time.time(), "error": ""},
                             snapshot=w)
                return {"new": len(new_entries), "error": ""}
            cycle_newest = str(posts[0]["id"])
            if fetch_pages:
                # window overlaps the checkpoint (X starts before it):
                # collect up to the checkpoint like paged sources, or
                # baseline-swallowed posts re-notify as "new"
                fresh, _reached = _collect(posts, checkpoint, fresh, keep)
                reached = True
            else:
                fresh, reached = _collect(posts, checkpoint, fresh, keep)
            pid = 1

        while not reached and not exhausted and pages_done < MAX_PAGES_PER_CHECK:
            time.sleep(ANTI_BAN_PAUSE)
            posts = (mod.fetch(api_tag, pid) or [])[:limit]
            pages_done += 1
            if not posts:
                exhausted = True
                break
            pid += 1
            fresh, reached = _collect(posts, checkpoint, fresh, keep)

        if reached or exhausted:
            # only here, after successful fetches, does the checkpoint move
            new_entries = (notifications.ingest(w["source"], _entries(w, fresh))
                           if _still_current(w) else [])
            _set_runtime(wid, {"last_seen_post_id": cycle_newest or checkpoint,
                               "initialized": True, "scan_pid": 0,
                               "scan_newest_id": None,
                               "last_checked_at": time.time(), "error": ""},
                         snapshot=w)
            return {"new": len(new_entries), "error": ""}

        # cap hit: collected posts are notified (dedup makes re-notify
        # impossible); checkpoint stays put so nothing below is skipped
        new_entries = (notifications.ingest(w["source"], _entries(w, fresh))
                       if _still_current(w) else [])
        if pid > MAX_CYCLE_PAGES:
            err = (f"checkpoint unreachable after {pid * limit} posts "
                   "- re-baselined")
            _set_runtime(wid, {"last_seen_post_id": cycle_newest or checkpoint,
                               "initialized": True, "scan_pid": 0,
                               "scan_newest_id": None,
                               "last_checked_at": time.time(), "error": err},
                         snapshot=w)
            # healthy: state persisted fine, the error is informational
            return {"new": len(new_entries), "error": err, "healthy": True}
        err = f"Too many new posts; watcher capped at {MAX_PAGES_PER_CHECK * limit} results"
        # one write per check: scan_newest_id rides along so a resumed
        # cycle still knows the top of the feed it is paging toward
        _set_runtime(wid, {"scan_pid": pid, "scan_newest_id": cycle_newest,
                           "last_checked_at": time.time(), "error": err},
                     snapshot=w)
        # healthy-but-capped: persisted and resumable, not a failure
        return {"new": len(new_entries), "error": err, "healthy": True}
    except Exception as e:  # watcher failures must never take anything down
        # name the site with its display capitalization ("Danbooru: HTTP 403")
        name = getattr(mod, "NAME", None)
        if not isinstance(name, str) or not name:
            name = str(src).title()
        # requests errors embed the full URL+query — api_key/login/
        # password_hash must never reach disk, the API, or the log
        err = re.sub(r"([?&](?:api_key|login|password_hash|user_id|key|token)=)[^&\s'\"]+",
                     r"\1<redacted>", str(e))
        if not err.lower().startswith(name.lower()):
            err = f"{name}: {err}"
        err = err[:300]
        try:
            _set_runtime(wid, {"last_checked_at": time.time(), "error": err},
                         snapshot=w)
        except Exception:
            # never-raise contract, even when the store write fails —
            # and the unmoved stamp must not resubmit in a tight loop
            _backoff(w)
        return {"new": 0, "error": err}


# ---------- scheduler ----------

_manual_lock = threading.Lock()  # one manual run at a time


def check_now(source=None):
    """Manual 'Check now' from the UI: run the source's enabled watchers
    right away, bypassing due timers (each stamps its own
    last_checked_at, so the interval resets like a scheduled check).
    Returns False if a manual run is already going."""
    if not _manual_lock.acquire(blocking=False):
        return False

    def _run():
        try:
            for w in list_watchers(source):
                if not w.get("enabled"):
                    continue
                wid = w.get("watcher_id")
                if not _claim(wid):
                    continue
                try:
                    res = check_watcher(w)
                except Exception as exc:  # one watcher must not skip the rest
                    _log(f"[{w.get('source')}] check failed: {exc}")
                    _release(wid)
                    continue
                try:
                    if res.get("error"):
                        _log(f"[{w['source']}] {res['error']}")
                    if res.get("new") and _still_current(w):
                        _emit(w, res["new"])
                finally:
                    _release(wid)
        finally:
            _manual_lock.release()

    try:
        threading.Thread(target=_run, daemon=True).start()
    except BaseException:
        _manual_lock.release()
        raise
    return True


def _due_at(w):
    if not isinstance(w, dict):
        return 0.0
    interval = max(5, min(1440, int(_num(w.get("interval_minutes"), 5)) or 5))
    due = max(0.0, _num(w.get("last_checked_at"))) + interval * 60
    wid = w.get("watcher_id")
    with _INFLIGHT_LOCK:
        backoff_until = _FAIL_BACKOFF.get(wid, 0.0) if isinstance(wid, str) else 0.0
    return max(due, backoff_until)


def due_watchers(now=None):
    """Enabled watchers whose interval has elapsed. Pure — testable."""
    now = time.time() if now is None else now
    return [w for w in list_watchers()
            if w.get("enabled") and now >= _due_at(w)]


def _in_flight(wid):
    with _INFLIGHT_LOCK:
        return wid in _INFLIGHT


def _claim(wid):
    """Reserve a watcher for one check. Shared by the pool and manual runs."""
    if not isinstance(wid, str) or not wid:
        return False
    with _INFLIGHT_LOCK:
        if wid in _INFLIGHT:
            return False
        _INFLIGHT.add(wid)
        return True


def _release(wid):
    with _INFLIGHT_LOCK:
        _INFLIGHT.discard(wid)
    _wakeup.set()


def _idle_due(now=None):
    """Due watchers that are not already being checked."""
    return [w for w in due_watchers(now) if not _in_flight(w.get("watcher_id"))]


def _seconds_until_due():
    enabled = [w for w in list_watchers() if w.get("enabled")]
    if not enabled:
        return 60.0
    pending = [w for w in enabled if not _in_flight(w.get("watcher_id"))]
    if not pending:
        return 5.0  # everything due is running; a done-callback wakes us
    # cap the wait: a far-future stamp must not park the loop, and a
    # periodic recheck picks up store edits the wakeup missed
    return max(1.0, min(60.0, min(_due_at(w) for w in pending) - time.time()))


def _log(msg):
    if _log_fn:
        try:
            _log_fn(msg)
        except Exception:
            pass


def _emit(w, new_count):
    if not _emit_fn:
        return
    try:
        _, unread, by = notifications.summary()
        _emit_fn({"source": w["source"], "new": new_count,
                  "unread": unread, "unread_by_source": by})
    except Exception:
        pass


def _submit(w):
    """Run one check on the pool; never two checks for the same watcher."""
    wid = w.get("watcher_id")
    if not _claim(wid):
        return

    def run():
        try:
            prev_error = w.get("error") or ""
            res = check_watcher(w)
            if res.get("error") and res["error"] != prev_error:
                _log(f"[{w['source']}] {res['error']}")
            if res.get("new") and _still_current(w):
                _emit(w, res["new"])
        finally:
            _release(wid)

    try:
        if _POOL is None:
            raise RuntimeError("watcher pool not started")
        _POOL.submit(run)
    except Exception as exc:
        _release(wid)  # else the watcher stays claimed forever
        # Back off too: release sets the wakeup, and a still-due
        # watcher with a dead pool would spin the loop hot.
        _backoff(w)
        # one broken submit must not skip the other due watchers
        _log(f"watcher submit failed: {exc}")
        return False
    return True


def _loop():
    try:
        time.sleep(8)  # let the server + frontend come up first
        while True:
            try:
                for w in _idle_due():
                    _submit(w)
                timeout = _seconds_until_due()
            except Exception as exc:  # a bad record must not kill the scheduler
                _log(f"watcher scheduler: {exc}")
                timeout = 60.0
            _wakeup.wait(timeout=timeout)
            _wakeup.clear()
    finally:
        with _lock:
            _STATE["running"] = False


def _pool_size():
    """Watcher concurrency follows the user's Settings request limit."""
    try:
        return max(1, min(16, int(float(get_settings().get("req_rate_limit", 4)))))
    except (TypeError, ValueError, OverflowError):
        return 4


def start_scheduler(emit_fn, log_fn=None):
    global _emit_fn, _log_fn, _POOL
    _emit_fn = emit_fn
    _log_fn = log_fn
    with _lock:
        if _STATE["running"]:
            return
        _POOL = ThreadPoolExecutor(max_workers=_pool_size(), thread_name_prefix="rems-watcher")
        _STATE["running"] = True
    try:
        threading.Thread(target=_loop, daemon=True).start()
    except BaseException:
        with _lock:
            _STATE["running"] = False
            _POOL = None
        raise
