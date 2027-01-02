"""Shared multi-source notification store.

One file for every source (pixiv, gelbooru, future workers): flat items
carrying {source, external_id, watcher_id, key, read, created_at, ...}
plus a seen-key set that stops re-notification after clear/eviction.

Dedup key is "{source}:{watcher_id}:{external_id}" — the same post may
legitimately match two independent watchers, each gets its own
notification and read state. The legacy single-source
pixiv_notifications.json is folded in once on first access.
"""

import copy
import os
import re
import threading
from typing import cast

from core.database import DATABASE_DIR, DatabaseManager

NOTIF_FILE = os.path.join(DATABASE_DIR, "notifications.json")
LEGACY_PIXIV_FILE = os.path.join(DATABASE_DIR, "pixiv_notifications.json")
MAX_ITEMS = 1000
# ponytail: seen only grows on clear, bounded — an evicted key could
# re-notify once, but only after MAX_ITEMS newer works arrive first
MAX_SEEN = 4000

_lock = threading.RLock()
_migration_done = False
# parsed-store cache: every UI poll used to re-read and re-parse the file
_cache: dict[str, object] = {"key": None, "raw": None}


def _stat_key():
    try:
        st = os.stat(NOTIF_FILE)
        # st_ino too: an atomic replace can land a same-size file with
        # the same mtime_ns (coarse timestamps), and (mtime, size)
        # alone would keep serving the stale parsed store
        return (NOTIF_FILE, st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return (NOTIF_FILE, None, None, None)

_HASH_RE = re.compile(r"[0-9a-f]{32}")

# downloader name -> notification source id (the watcher modules use the
# long names, the worker classes use the short tab names)
WORKER_SOURCES = {"kona": "konachan", "dan": "danbooru",
                  "safe": "safebooru", "zero": "zerochan"}


def source_for_worker(name):
    return WORKER_SOURCES.get(name, name)


def _key(source, external_id, watcher_id=""):
    return f"{source}:{watcher_id}:{external_id}"


def _save(raw):
    try:
        DatabaseManager.save_json(NOTIF_FILE, raw)
    except BaseException:
        # Callers mutate the cached dict in place before saving, so a
        # failed write leaves phantom state in the cache: the watcher
        # would dedup against items that never reached disk and its
        # checkpoint would advance past notifications lost on restart.
        # Drop the cache so the next load re-reads what is on disk.
        _cache["raw"] = None
        _cache["key"] = None
        raise
    _cache["raw"] = raw
    _cache["key"] = _stat_key()


def _load():
    """Read the store; fold the legacy pixiv file in on first access."""
    global _migration_done
    with _lock:
        key = _stat_key()
        if _cache["raw"] is not None and _cache["key"] == key:
            return cast(dict, _cache["raw"])
        raw = DatabaseManager.load_json(NOTIF_FILE)
        if not isinstance(raw, dict):
            raw = {}
        # normalize corrupt schema instead of raising on every poll:
        # malformed entries are quarantined (dropped), never brick the store
        items = raw.get("items")
        raw["items"] = [i for i in items if isinstance(i, dict)] \
            if isinstance(items, list) else []
        for i in raw["items"]:
            if not isinstance(i.get("metadata"), dict):
                i["metadata"] = {}
        seen = raw.get("seen")
        raw["seen"] = [k for k in seen if isinstance(k, str)] \
            if isinstance(seen, list) else []
        lc = raw.get("last_check")
        raw["last_check"] = {k: v for k, v in lc.items()
                             if isinstance(v, (int, float))} \
            if isinstance(lc, dict) else {}
        if not _migration_done:
            # only after success: a failed migration (e.g. its _save
            # raising) must retry on the next access, not be skipped
            # for the rest of the process
            _migrate_legacy_pixiv(raw)
            _migration_done = True
        _cache["raw"], _cache["key"] = raw, _stat_key()
        return raw


def _migrate_legacy_pixiv(raw):
    """Import the pre-multi-source pixiv file, then step aside (.migrated)."""
    if not os.path.exists(LEGACY_PIXIV_FILE):
        return
    legacy = DatabaseManager.load_json(LEGACY_PIXIV_FILE)
    if isinstance(legacy, dict):
        known_keys = {i.get("key") for i in raw["items"]} | set(raw["seen"])
        fresh = []
        for it in legacy.get("items") or []:
            if not isinstance(it, dict):
                continue
            wid = str(it.get("work_id") or "")
            if not wid:
                continue
            e = dict(it)
            if not isinstance(e.get("metadata"), dict):
                e["metadata"] = {}
            e["source"] = "pixiv"
            e["external_id"] = wid
            e["watcher_id"] = ""
            e["key"] = _key("pixiv", wid)
            if e["key"] in known_keys:
                continue
            known_keys.add(e["key"])
            fresh.append(e)
        seen = []
        for s_ in legacy.get("seen") or []:
            if isinstance(s_, (str, int)) and str(s_):
                k = _key("pixiv", str(s_))
                if k not in known_keys:
                    known_keys.add(k)
                    seen.append(k)
        if fresh:
            combined = fresh + raw["items"]
            # evicted by the cap must land in seen, else they re-notify
            seen = [i["key"] for i in combined[MAX_ITEMS:] if i.get("key")] + seen
            raw["items"] = combined[:MAX_ITEMS]
        if seen:
            raw["seen"] = (seen + raw["seen"])[:MAX_SEEN]
        lc = legacy.get("last_check")
        if isinstance(lc, (int, float)) and lc and "pixiv" not in raw["last_check"]:
            raw["last_check"]["pixiv"] = lc
        _save(raw)
    try:
        os.replace(LEGACY_PIXIV_FILE, LEGACY_PIXIV_FILE + ".migrated")
    except OSError:
        pass  # next start retries the import


def ingest(source, entries):
    """Add unseen entries (newest first). Each needs external_id; optional
    watcher_id scopes the dedup key. Dedup check + write run under one
    lock so a concurrent ingest/mark_read can never interleave.
    Returns the fresh entries with source/key set."""
    with _lock:
        raw = _load()
        known_keys = {i.get("key") for i in raw["items"]} | set(raw["seen"])
        fresh = []
        for entry in list(entries or [])[:MAX_ITEMS]:
            if not isinstance(entry, dict):
                continue
            eid = str(entry.get("external_id") or "")[:256]
            if not eid or ":" in str(source):
                continue  # colon in source would corrupt dedup keys
            k = _key(source, eid, entry.get("watcher_id") or "")
            if k in known_keys:
                continue
            known_keys.add(k)
            e = copy.deepcopy(entry)
            if not isinstance(e.get("metadata"), dict):
                e["metadata"] = {}
            e["source"] = source
            e["external_id"] = eid
            e["key"] = k
            fresh.append(e)
        if fresh:
            # newest-first store; bound size (ponytail: after MAX_ITEMS
            # newer works an old key can re-notify — harmless)
            combined = fresh + raw["items"]
            evicted = [i["key"] for i in combined[MAX_ITEMS:] if i.get("key")]
            raw["items"] = combined[:MAX_ITEMS]
            if evicted:  # remembered, so eviction cannot re-notify
                raw["seen"] = (evicted + raw["seen"])[:MAX_SEEN]
            _save(raw)
        return copy.deepcopy(fresh)


def items(source=None):
    with _lock:
        raw = _load()
        # copies: callers must not mutate the live cache
        if source is None:
            return copy.deepcopy(raw["items"])
        return copy.deepcopy([i for i in raw["items"]
                              if i.get("source") == source])


def seen_keys(source=None):
    with _lock:
        raw = _load()
        if source is None:
            return list(raw["seen"])
        prefix = source + ":"
        return [k for k in raw["seen"] if k.startswith(prefix)]


def known(source):
    """external_ids already seen by a source (items + cleared/remembered)."""
    with _lock:
        raw = _load()
        ids = {i["external_id"] for i in raw["items"]
               if i.get("source") == source and i.get("external_id")}
        prefix = source + ":"
        for k in raw["seen"]:
            if k.startswith(prefix) and k.count(":") >= 2:
                ids.add(k.split(":", 2)[2])
        return ids


def unread(source=None):
    return sum(1 for i in items(source) if not i.get("read"))


def unread_by_source():
    counts = {}
    for i in items():
        if not i.get("read"):
            s = i.get("source") or "?"
            counts[s] = counts.get(s, 0) + 1
    return counts


def summary(source=None):
    """One load + one pass for API reads: filtered items, global unread,
    per-source unread counts. items()+unread()+unread_by_source() on the
    same request would re-parse the whole store three times."""
    with _lock:
        raw = _load()
        out, unread_count, by = [], 0, {}
        for i in raw["items"]:
            if not i.get("read"):
                unread_count += 1
                s = i.get("source") or "?"
                by[s] = by.get(s, 0) + 1
            if source is None or i.get("source") == source:
                out.append(copy.deepcopy(i))
        return out, unread_count, by


def mark_read(source, keys=None):
    """keys=None → all of that source; otherwise matches item key or bare
    external_id (legacy callers pass work ids). Returns GLOBAL unread."""
    if isinstance(keys, str):
        keys = [keys]  # a bare key, never char-split into a set of letters
    if keys is not None and len(keys) == 0:
        # [] passed by mistake must not flip into "mark everything"
        return unread()
    with _lock:
        raw = _load()
        kset = set(keys) if keys else None
        changed = False
        for i in raw["items"]:
            if source != "all" and i.get("source") != source:
                continue
            if (kset is None or i.get("key") in kset
                    or i.get("external_id") in kset) and not i.get("read"):
                i["read"] = True
                changed = True
        if changed:  # polling mark_read must not rewrite the store each time
            _save(raw)
    return unread()


def _mentions(text, token):
    """token appears in text as a whole id, not inside a longer number."""
    return re.search(r"(?<![0-9a-z])" + re.escape(token) + r"(?![0-9a-z])", text) is not None


def _is_downloaded(item, text, digest):
    """Does this notification's post match the file just downloaded?

    text is the download URL + filename (lowercase); digest is the served
    md5. Booru URLs/filenames carry the site's own md5, pixiv-style URLs and
    filenames carry the work id — either one identifies the post."""
    md = item.get("metadata") or {}
    urls = " ".join(str(md.get(k) or "") for k in ("url", "file_url")).lower()
    urls += " " + str(item.get("thumb") or "").lower()
    for h in _HASH_RE.findall(urls):
        if h == digest or h in text:
            return True
    for pid in (str(item.get("external_id") or ""), str(md.get("post_id") or "")):
        # short numeric ids match unrelated path segments (years, sizes);
        # hash matching above still identifies those posts
        if len(pid) >= 4 and _mentions(text, pid.lower()):
            return True
    return False


def drop_downloaded(source, url="", filename="", file_hash=""):
    """Forget notifications whose post just landed on disk.

    Best-effort identity match (site hash in the URL/filename, or the post
    id for pixiv-style names); dropped keys move to `seen` so the next scan
    never re-notifies them. Returns the number of notifications removed."""
    text = " ".join(t for t in (url, filename) if t).lower()
    digest = (file_hash or "").lower()
    if not text and not digest:
        return 0
    with _lock:
        raw = _load()
        keep, dropped = [], []
        for i in raw["items"]:
            if i.get("source") == source and _is_downloaded(i, text, digest):
                dropped.append(i)
            else:
                keep.append(i)
        if not dropped:
            return 0
        raw["items"] = keep
        raw["seen"] = ([i["key"] for i in dropped if i.get("key")]
                       + raw["seen"])[:MAX_SEEN]
        _save(raw)
    return len(dropped)


def clear(source):
    """Drop a source's notifications but remember their keys, so the next
    scan doesn't re-notify them. source="all" clears every source."""
    with _lock:
        raw = _load()
        keep, moved = [], []
        for i in raw["items"]:
            if source == "all" or i.get("source") == source:
                if i.get("key"):
                    moved.append(i["key"])
            else:
                keep.append(i)
        if moved or len(keep) != len(raw["items"]):
            raw["items"] = keep
            raw["seen"] = (moved + raw["seen"])[:MAX_SEEN]
            _save(raw)


def last_check(source):
    with _lock:
        return _load()["last_check"].get(source, 0)


def stamp_check(source, ts):
    if isinstance(ts, bool) or not isinstance(ts, (int, float)) \
            or ts != ts or ts in (float("inf"), float("-inf")) or ts < 0:
        return
    """Source-level status stamp (pixiv's due-timer). NOT a watcher
    checkpoint — watchers own last_seen_post_id in watchers.json."""
    with _lock:
        raw = _load()
        raw["last_check"][source] = ts
        _save(raw)
