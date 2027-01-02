import asyncio
import contextlib
import errno
import hashlib
import itertools
import ipaddress
import math
from core import fastjson as json
import os
import re
import shutil
import threading
import time
import zlib

import aiohttp

from core.fastjson import dumps as _fast_dumps
from core.privacy import print_redacted
from core.runtime_paths import app_base_dir as _app_base_dir

BASE_DIR = _app_base_dir()
APP_NAME = "Rems Dl"
DOWNLOAD_DIR_NAME = "Rems Dl"
LEGACY_DOWNLOAD_DIR_NAME = "Rem God"
MASTER_FOLDER = os.path.join(BASE_DIR, DOWNLOAD_DIR_NAME)
# Auto-migrate legacy "Rem God" download folder to "Rems Dl" (one-time, safe).
if os.path.isdir(os.path.join(BASE_DIR, LEGACY_DOWNLOAD_DIR_NAME)) and not os.path.isdir(MASTER_FOLDER):
    try:
        os.rename(os.path.join(BASE_DIR, LEGACY_DOWNLOAD_DIR_NAME), MASTER_FOLDER)
    except Exception:
        pass
HISTORY_LOCK = threading.Lock()
STOP_EVENTS = {}


async def await_thread(fn, *args, **kwargs):
    """asyncio.to_thread that cancellation cannot orphan.

    Cancelling a task awaiting to_thread leaves the thread running:
    a STOP then raced the still-writing thread with cleanup (second
    write/close on the same .part, claim released while the claim
    thread later recorded it, dedup verdict landing after publish
    cleanup). Shield the thread, keep awaiting it through any number
    of cancellations, and only then re-raise CancelledError — so
    cleanup always runs after the single writer has finished."""
    task = asyncio.ensure_future(asyncio.to_thread(fn, *args, **kwargs))
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        # retrieve (and drop) the thread's outcome so it is not logged
        # as never-retrieved; cancellation is what the caller sees
        if not task.cancelled():
            task.exception()
        raise asyncio.CancelledError()
    return task.result()

# Generous per-file download ceiling: booru originals/videos stay far
# under this, but a hostile or broken CDN streaming forever must not
# fill the disk. (X stitching has its own tighter 80 MiB cap.)
MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024 * 1024
# A limit of 0 means unlimited (the UI's min); anything above this is a
# typo/junk value, not a real request.
MAX_LIMIT = 100_000


def clamp_limit(value, default):
    """Job limit: junk/negative -> the worker default (never 0, which
    means unlimited), huge -> MAX_LIMIT. 0 stays 0 (explicit unlimited)."""
    if isinstance(value, bool):
        return default
    try:
        amount = int(value) if isinstance(value, (int, float)) \
            else int(str(value).strip())
    except (ValueError, TypeError, OverflowError):
        return default
    if amount < 0:
        return default
    return min(amount, MAX_LIMIT)


def clamp_net_config(net_config):
    """Validate the numeric net_config knobs in place (bounds mirror
    SettingsManager): junk pause/retries from the socket must neither
    crash the worker (float('junk')) nor park it (pause=1e9, retries=1e9)."""
    if not isinstance(net_config, dict):
        return {}
    if "anti_ban_pause" not in net_config and "download_retries" not in net_config:
        return net_config
    pause = net_config.get("anti_ban_pause", 3.0)
    if isinstance(pause, bool):
        pause = 3.0
    else:
        try:
            pause = float(pause)
        except (TypeError, ValueError):
            pause = 3.0
        if not math.isfinite(pause):
            pause = 3.0
    if "anti_ban_pause" in net_config:
        net_config["anti_ban_pause"] = min(3600.0, max(0.0, pause))
    retries = net_config.get("download_retries", 3)
    if isinstance(retries, bool):
        retries = 3
    else:
        try:
            retries = int(str(retries).strip())
        except (TypeError, ValueError):
            retries = 3
    if "download_retries" in net_config:
        net_config["download_retries"] = min(100, max(1, retries))
    return net_config


def open_no_follow(path, mode="wb"):
    """Open a .part/.meta temp for writing without following a symlink.

    A planted symlink at the temp name would otherwise redirect the
    download/metadata bytes onto an arbitrary file. Unlink the link
    first (the target is never touched), then O_NOFOLLOW where the
    platform has it closes the re-plant race."""
    if os.path.islink(path):
        os.unlink(path)
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    flags |= os.O_APPEND if mode.startswith("a") else os.O_TRUNC
    return os.fdopen(os.open(path, flags, 0o600), mode)


def publish_no_clobber(part_path, filepath):
    """Publish a finished .part under its real name; False if that name
    already exists (a file that appeared after the enqueue check is
    never overwritten or deleted by us). Hard-link + unlink is atomic;
    filesystems without hard links fall back to O_EXCL create + copy."""
    try:
        os.link(part_path, filepath)
    except FileExistsError:
        return False
    except OSError as e:
        if e.errno not in (errno.EXDEV, errno.EPERM, errno.ENOTSUP,
                           getattr(errno, "EOPNOTSUPP", errno.ENOTSUP)):
            raise
        try:
            fd = os.open(filepath, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return False
        try:
            with os.fdopen(fd, "wb") as out, open(part_path, "rb") as src:
                shutil.copyfileobj(src, out, 1024 * 1024)
                out.flush()
                os.fsync(out.fileno())
        except BaseException:
            try:
                os.unlink(filepath)  # only the file we just created
            except OSError:
                pass
            raise
    os.unlink(part_path)
    return True

# queue batch reporting — the app registers a callback telling us whether more
# jobs are waiting for a site, so a queued run reports its totals once
queue_has_more = None  # (site) -> bool, set by Rems_Dl (avoids circular import)
_BATCH_STATS = {}
_BATCH_STATS_LOCK = threading.Lock()

# set by finish_report while a finished batch's JXL conversions still hold
# their publishes: the frontend swaps the bar to conversion progress until
# the last one drains (see _pop_pending_publish / finish_report)
_CONVERT_STATE = {}
# file the converter is encoding right now, even before the batch window
# opens — the initial conversion_progress carries it so the label is live
_CONVERT_CURRENT = {}
# per-site (file, started, eta) for the in-flight encode: the bar interpolates
# elapsed/eta so it moves inside one image instead of jumping per file
_CONVERT_ETA = {}


_publish_reaper_started = False
_publish_reaper_lock = threading.Lock()

def _start_publish_reaper():
    """One background scanner replaces the old per-file Timer chains (a held
    file re-armed a fresh 0.5s Timer every 0.5s — thread churn under the hold
    lock). Publishes specs whose hold/grace window expired. Runs as a daemon:
    the site worker's event loop shuts down between batches, so this must not
    live inside it."""
    global _publish_reaper_started
    with _publish_reaper_lock:
        if _publish_reaper_started:
            return
        _publish_reaper_started = True

    def _reap():
        global _publish_reaper_started
        try:
            _reap_loop()
        except Exception as e:
            # Never die silently with the started flag stuck True: that
            # wedged every later publish for the life of the process.
            print_redacted(f"[PUBLISH] reaper stopped: {e}")
        finally:
            with _publish_reaper_lock:
                _publish_reaper_started = False

    def _reap_loop():
        while True:
            try:
                _reap_once()
            except Exception as e:
                # Guard the scan itself too (bad spec shape, callback, ...):
                # log and keep reaping instead of dying with the flag stuck.
                print_redacted(f"[PUBLISH] reaper scan failed: {e}")
                _PUBLISH_WAKE.wait(timeout=0.5)

    def _reap_once():
        with _PUBLISH_HOLD_LOCK:
            has_items = bool(_PENDING_PUBLISH)
            if not has_items:
                _PUBLISH_WAKE.clear()
        if not has_items:
            _PUBLISH_WAKE.wait()
            return
        _PUBLISH_WAKE.wait(timeout=0.5)
        _PUBLISH_WAKE.clear()
        now = time.time()
        with _PUBLISH_HOLD_LOCK:
            items = list(_PENDING_PUBLISH.items())
        due = []
        for fp, cur in items:
          try:
            held = cur.get("held")
            if held:
                if now - held < PUBLISH_HOLD_MAX_S:
                    continue
                if not os.path.exists(fp) and cur.get("holds", 0) < 10:
                    # hold expired while the converter still owns the
                    # file (source unlinked, jxl not installed yet):
                    # re-arm instead of popping — a pop here would make
                    # the later release find no spec and orphan the
                    # converted file. Bounded: 10 windows ≈ 30 min.
                    with _PUBLISH_HOLD_LOCK:
                        if _PENDING_PUBLISH.get(fp) is not cur:
                            continue
                        cur["holds"] = cur.get("holds", 0) + 1
                        cur["held"] = now
                    continue
            elif now - cur.get("grace_at", now) < PUBLISH_GRACE_S:
                continue  # dedup-swap grace window still open
            due.append((fp, cur))
          except Exception:
            # malformed spec: drop it (only if still the same spec — a
            # fresh spec for this path must not be popped by our stale
            # snapshot), never wedge/flood the reaper
            _drop_pending_publish(fp, cur)
        # _pop_pending_publish takes the same lock — keep it OUT of the
        # with-block above or the non-reentrant lock wedges
        for fp, cur in due:
            try:
                # identity-checked: the snapshot's spec may already have
                # been released and replaced by a fresh held spec for
                # the same path — never publish the fresh one early
                _pop_and_publish(fp, expected=cur)
            except Exception as e:
                # One malformed spec / raising callback must not kill
                # the sole reaper or block the other due specs. Drop
                # the failing spec (identity-checked): leaving it
                # queued retries it every scan forever, flooding the
                # log and starving later specs behind it.
                print_redacted(f"[PUBLISH] publish failed for {fp}: {e}")
                _drop_pending_publish(fp, cur)

    try:
        threading.Thread(target=_reap, name="rems-publish-reaper",
                         daemon=True).start()
    except Exception:
        with _publish_reaper_lock:
            _publish_reaper_started = False
        raise

def _drop_pending_publish(filepath, expected):
    """Remove `expected` from the pending queue (primary or overflow)
    only if it is still queued; a replacement spec is untouched."""
    with _PUBLISH_HOLD_LOCK:
        if _PENDING_PUBLISH.get(filepath) is expected:
            del _PENDING_PUBLISH[filepath]
            _promote_overflow_locked(filepath)
        else:
            queue = _PENDING_OVERFLOW.get(filepath) or []
            for i, queued in enumerate(queue):
                if queued is expected:
                    del queue[i]
                    break
            if not queue:
                _PENDING_OVERFLOW.pop(filepath, None)


def _promote_overflow_locked(filepath):
    """Caller holds _PUBLISH_HOLD_LOCK and just freed the primary slot:
    the next queued spec for this path becomes primary (its grace
    window is long past, so the reaper publishes it next scan)."""
    queue = _PENDING_OVERFLOW.get(filepath)
    if queue:
        _PENDING_PUBLISH[filepath] = queue.pop(0)
        if not queue:
            _PENDING_OVERFLOW.pop(filepath, None)
        _PUBLISH_WAKE.set()


def _pop_and_publish(filepath: str, converted_abs=None, expected=None) -> bool:
    """Pop one held/graced spec and publish it, counting the in-flight span —
    finish_report's banner waiter counts _PUBLISHING too, so 'All downloads
    completed' can never log while the last card is still being appended.
    With `expected`, only that exact spec may be popped (reaper snapshots)."""
    spec = _pop_pending_publish(filepath, expected=expected)
    if spec is None:
        return False
    if converted_abs:
        _repoint_converted(spec, converted_abs)
    # generation-keyed: two specs for one path publishing at once must
    # not clobber each other's in-flight marker
    gen = spec.get("_gen")
    with _PUBLISH_HOLD_LOCK:
        _PUBLISHING.setdefault(filepath, {})[gen] = spec.get("site")
    try:
        _publish_spec(spec)
    finally:
        with _PUBLISH_HOLD_LOCK:
            live = _PUBLISHING.get(filepath) or {}
            live.pop(gen, None)
            if not live:
                _PUBLISHING.pop(filepath, None)
    return True

def _pop_pending_publish(filepath: str, expected=None):
    with _PUBLISH_HOLD_LOCK:
        if expected is not None and _PENDING_PUBLISH.get(filepath) is not expected:
            return None  # snapshot went stale; fresh spec stays queued
        spec = _PENDING_PUBLISH.pop(filepath, None)
        if spec is not None:
            _promote_overflow_locked(filepath)
        if spec is not None:
            site = spec.get("site")
            if _CONVERT_CURRENT.get(site) == spec.get("filename"):
                _CONVERT_CURRENT.pop(site, None)
            if _CONVERT_ETA.get(site, {}).get("file") == spec.get("filename"):
                _CONVERT_ETA.pop(site, None)
    if spec is not None:
        site = spec.get("site")
        st = _CONVERT_STATE.get(site)
        if st:
            with _PUBLISH_HOLD_LOCK:
                left = sum(1 for s in _PENDING_PUBLISH.values() if s.get("site") == site)
                left += sum(1 for q in _PENDING_OVERFLOW.values() for s in q
                            if s.get("site") == site)
            socketio_emit("conversion_progress",
                          {"worker": site, "done": max(0, st["total"] - left),
                           "total": st["total"]})
    return spec


def notify_convert_start(abs_fp: str, eta: float = 0.0):
    """The converter began encoding this file — tick the batch bar's label so
    progress shows the in-flight image, not only finished ones. `eta` is the
    caller's seconds-per-image estimate for the interpolation ticks."""
    with _PUBLISH_HOLD_LOCK:
        spec = _PENDING_PUBLISH.get(abs_fp)
        if not spec:
            return
        site = spec.get("site")
        if site:
            _CONVERT_CURRENT[site] = spec.get("filename") or os.path.basename(abs_fp)
            _CONVERT_ETA[site] = {"file": _CONVERT_CURRENT[site],
                                  "started": time.monotonic(), "eta": eta}
        st = _CONVERT_STATE.get(site) if site else None
        if not st:
            return
        total = st["total"]
        left = sum(1 for s in _PENDING_PUBLISH.values() if s.get("site") == site)
    socketio_emit("conversion_progress",
                  {"worker": site, "done": max(0, total - left), "total": total,
                   "current": spec.get("filename") or os.path.basename(abs_fp)})


def notify_convert_tick(abs_fp: str):
    """Fractional progress for the in-flight image: the auto converter waits on
    its worker subprocess and calls this ~2/s, so the bar moves inside a file."""
    from core.jxl.progress import fraction
    with _PUBLISH_HOLD_LOCK:
        spec = _PENDING_PUBLISH.get(abs_fp)
        if not spec:
            return
        site = spec.get("site")
        st = _CONVERT_STATE.get(site) if site else None
        eta = _CONVERT_ETA.get(site) if site else None
        if not (st and eta) or not eta.get("eta") or eta.get("file") != spec.get("filename"):
            return
        total = st["total"]
        left = sum(1 for s in _PENDING_PUBLISH.values() if s.get("site") == site)
        done = max(0, total - left) + fraction(eta["started"], eta["eta"], time.monotonic())
        current = _CONVERT_CURRENT.get(site)
    socketio_emit("conversion_progress",
                  {"worker": site, "done": min(total, done), "total": total,
                   "current": current})


def reset_batch(site: str):
    """Drop a batch that never reported (queue cleared or stopped between
    jobs): its counts must not leak into the next run's summary."""
    with _BATCH_STATS_LOCK:
        _BATCH_STATS.pop(site, None)


def finish_report(site: str, downloaded: int, failed: int, duplicates: int,
                  stopped: bool, log, skipped: int = 0) -> dict:
    """Accumulate per-site batch stats, log the finish line (batch final is
    box-only), build the worker_finished payload.

    Downloads finish before their JXL conversions commit, so with holds
    pending the completion line AND the success bar wait for the last
    publish; the frontend shows the conversion progress bar meanwhile."""
    more = (not stopped) and bool(queue_has_more and queue_has_more(site))
    with _BATCH_STATS_LOCK:
        b = _BATCH_STATS.setdefault(site, {"jobs": 0, "downloaded": 0, "failed": 0, "duplicates": 0, "skipped": 0})
        b["jobs"] += 1
        b["downloaded"] += downloaded
        b["failed"] += failed
        b["duplicates"] += duplicates
        b["skipped"] = b.get("skipped", 0) + skipped
        # payload built inside the same critical section — two concurrent
        # finish_reports for one site otherwise interleave the counters
        payload = {"worker": site,
            "downloaded": b["downloaded"],
            "failed": b["failed"],
            "duplicates": b["duplicates"],
            "skipped": b["skipped"],
            "stopped": stopped,
            "jobs": b["jobs"],
            "more": more}
        if not more:
            _BATCH_STATS.pop(site, None)
    notes = []
    if duplicates:
        notes.append(f"{duplicates} duplicates removed")
    dup_note = f" ({', '.join(notes)})" if notes else ""
    text = None
    if stopped:
        if downloaded > 0 and failed > 0:
            text = f"--- Task finished: {downloaded} downloaded successfully, {failed} failed to download{dup_note}! ---"
        elif downloaded > 0:
            text = f"--- All {downloaded} downloads completed successfully!{dup_note} ---"
        elif failed > 0:
            text = f"--- Task stopped: 0 downloaded, {failed} failed to download{dup_note}! ---"
    elif more:
        # keep the bars alive — the next queued job rebuilds them with Phase 1
        text = f"--- Tag finished: {downloaded} downloaded, {failed} failed — next queued job starting ---"
    elif b["jobs"] == 1:
        if downloaded > 0 and failed > 0:
            text = f"--- Task finished: {downloaded} downloaded successfully, {failed} failed to download{dup_note}! ---"
        elif downloaded > 0:
            text = f"--- All {downloaded} downloads completed successfully!{dup_note} ---"
        elif failed > 0:
            text = f"--- Task finished: 0 downloaded, {failed} failed to download{dup_note}! ---"
        else:
            text = f"Task finished. No new images to download{dup_note}."
    # batch final (jobs > 1): the report lives in the progress box via
    # worker_finished — deliberately not logged to the console
    if more:
        log(text)
        return payload
    # only this window's specs: a queued successor may add its own while the
    # banner waits, and those must not keep this batch's box open
    with _PUBLISH_HOLD_LOCK:
        mine = {fp for fp, s in _PENDING_PUBLISH.items() if s.get("site") == site}
        mine |= {fp for fp, q in _PENDING_OVERFLOW.items()
                 if any(s.get("site") == site for s in q)}
        mine |= {fp for fp, live in _PUBLISHING.items()
                 if site in (live.values() if isinstance(live, dict) else [live])}
    if not mine:
        if text:
            log(text)
        return payload
    token = object()
    with _PUBLISH_HOLD_LOCK:
        prev = _CONVERT_STATE.get(site)
        if prev:
            # A newer finish window must not drop the previous window's
            # pending worker_finished: merge its files and counters into
            # this window so the surviving thread emits one combined
            # payload once every held file publishes. The previous
            # thread sees the token change and stands down.
            mine = mine | prev.get("files", set())
            merged = dict(payload)
            for key in ("downloaded", "failed", "duplicates", "skipped", "jobs"):
                merged[key] = merged.get(key, 0) + prev["payload"].get(key, 0)
            merged["stopped"] = bool(merged.get("stopped") or prev["payload"].get("stopped"))
            payload = merged
        _CONVERT_STATE[site] = {"total": len(mine), "payload": dict(payload),
                                "token": token, "files": mine}
    # the immediate caller's worker_finished carries converting=True — the
    # frontend ignores it; the re-emit from _finish_after_convert (a copy
    # without the flag) is the one that renders the success box
    payload["converting"] = True
    socketio_emit("conversion_progress", {"worker": site, "done": 0, "total": len(mine),
                                          "current": _CONVERT_CURRENT.get(site)})

    def _finish_after_convert():
        deadline = time.time() + PUBLISH_HOLD_MAX_S + 10
        while time.time() < deadline:
            with _PUBLISH_HOLD_LOCK:
                left = any(fp in _PENDING_PUBLISH or fp in _PUBLISHING for fp in mine)
            if not left:
                break
            time.sleep(0.5)
        with _PUBLISH_HOLD_LOCK:
            st = _CONVERT_STATE.get(site)
            if st is None or st.get("token") is not token:
                return  # a newer window owns the site now
            _CONVERT_STATE.pop(site, None)
            _CONVERT_CURRENT.pop(site, None)
            _CONVERT_ETA.pop(site, None)
        if st:
            # the stopped batch's success box renders from the deferred log
            # line instead (worker_finished with stopped is ignored upstream)
            socketio_emit("worker_finished", st["payload"])
        if text:
            log(text)

    threading.Thread(target=_finish_after_convert, daemon=True).start()
    return payload

# --- LOGGING & TAG SYSTEM ---
def default_logger(worker_name, msg): print_redacted(f"[{worker_name.upper()}] {msg}")
log_callback = default_logger
def log_msg(worker_name, msg):
    from core.privacy import redact
    log_callback(worker_name, redact(msg))

def default_tag_handler(_worker_name,
    _filename,
    _tags_list,
    _artist_list,
    _filepath=None,
    _characters=None,
    _copyrights=None,
    _metadata_tags=None,
    _outfits=None,
    _groups=None,
    _hair=None,
    _eyes=None): pass
post_download_callback = None  # Rems_Dl assigns the JXL auto-convert hook

tag_callback = default_tag_handler
TAG_CATEGORIES = ["artist", "character", "copyright", "metadata", "outfit", "group", "hair", "eyes", "tag"]

SITE_CANONICAL = {
    "dan": "danbooru", "danbooru": "danbooru",
    "eshuushuu": "eshuushuu", "e-shuushuu": "eshuushuu",
    "gelbooru": "gelbooru", "gsbooru": "gsbooru",
    "konachan": "konachan", "kona": "konachan", "yande": "yande", "yande.re": "yande",
    "sankaku": "sankaku", "safebooru": "safebooru", "safe": "safebooru", "rule34": "rule34",
    "pixiv": "pixiv",
    "zero": "zerochan", "zerochan": "zerochan",
    "neko": "nekos.life", "nekos.life": "nekos.life", "nekos_life": "nekos.life",
    "nekos.best": "nekos.best", "nekos_best": "nekos.best", "nekosapi": "nekosapi", "nekosia": "nekosia",
    "anime_dl": "anime_dl", "animepictures": "anime_dl",
    "x": "twitter", "twitter": "twitter",
}

def normalize_site(site):
    return SITE_CANONICAL.get(site.lower().strip(), site.lower().strip())


# tags on a post that name a site (crosspost source markers like "twitter"/
# "pixiv") — embedded as extra `site:` lines so the origin chain survives
# folder moves
SITE_TAG_NAMES = (set(SITE_CANONICAL.values()) | set(SITE_CANONICAL)
                  | {"twitter", "fanbox", "patreon"})


def extract_site_tags(tags_list, metadata_tags=None, exclude=""):
    exclude_c = normalize_site(str(exclude or "").strip().lower())
    out, seen = [], set()
    for t in list(tags_list or []) + list(metadata_tags or []):
        tl = str(t).strip().lower()
        if tl in SITE_TAG_NAMES:
            canon = normalize_site(tl)
            if canon != exclude_c and canon not in seen:
                seen.add(canon)
                out.append(t)
    return out

def sort_tags_by_category(tags_dict):
    """Sort a tags dict by category order. Returns new ordered dict."""
    from collections import OrderedDict
    result = OrderedDict()
    for cat in TAG_CATEGORIES:
        if tags_dict.get(cat):
            result[cat] = sorted(tags_dict[cat])
    return result

def count_tags(tags):
    """How many tags an entry carries (0 for missing/legacy list shapes)."""
    if not isinstance(tags, dict):
        return 0
    return sum(len(v) for v in tags.values() if isinstance(v, list))

# booru repost flags (danbooru/gelbooru meta tags) — site hygiene, not content
def is_dup_flag(t):
    t = str(t or "").strip().lower()
    return t == "duplicate" or t.endswith("_duplicate")

def tags_dict_from_lists(tags_list, artists=None, characters=None, copyrights=None, metadata_tags=None, outfits=None, groups=None, hair=None, eyes=None):
    """Build a categorized tags dict from flat lists."""
    result = {"artist": [], "character": [], "copyright": [], "metadata": [], "outfit": [], "group": [], "hair": [], "eyes": [], "tag": []}
    for key, values in (("artist", artists), ("character", characters),
                        ("copyright", copyrights), ("metadata", metadata_tags),
                        ("outfit", outfits), ("group", groups),
                        ("hair", hair), ("eyes", eyes), ("tag", tags_list)):
        if values:
            result[key] = [v.strip() for v in values
                           if isinstance(v, str) and v.strip()]
    seen = set()
    for k in result:
        kept = []
        for x in result[k]:
            if is_dup_flag(x) or x.lower() in seen:
                continue
            seen.add(x.lower())
            kept.append(x)
        result[k] = kept
    return sort_tags_by_category(result)

def build_tagd(artists=None, characters=None, copyrights=None, metadata_tags=None, outfits=None, groups=None, hair=None, eyes=None, tags_list=None, limit=5):
    """Compact categorized tag segment for SUCCESS log lines: 'outfit:X, character:Y'."""
    seen = []
    # ponytail: artists render as badges outside the pill row — if they shared
    # its budget, an artist-bearing post would show one pill fewer
    for _t in artists or []:
        _t = _t.strip()
        if _t:
            seen.append(f"artist:{_t}")
    pills = 0
    for _cat, _items in (("character", characters),
        ("copyright", copyrights),
        ("metadata", metadata_tags),
        ("outfit", outfits),
        ("group", groups),
        ("hair", hair),
        ("eyes", eyes),
        ("tag", tags_list)):
        for _t in _items or []:
            _t = _t.strip()
            if _t and pills < limit:
                seen.append(f"{_cat}:{_t}")
                pills += 1
    return ", ".join(seen)

# --- PATH & FILENAME SANITIZATION (Filesystem-safe on Windows & POSIX) ---
_UNSAFE_PATH_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"
}

def pretty_folder_name(name) -> str:
    """Folder naming policy for tag-derived download directories.

    Underscores become spaces, and the first letter at the start of the name or
    directly after a space, '-' or '(' is capitalised
    ("reze_(chainsaw_man)" -> "Reze (Chainsaw Man)").

    Kept separate from sanitize_path_component on purpose: that one also runs on
    filenames and on individual components of absolute paths, where turning
    "images" into "Images" would fork the download tree or rename "/home".
    A digit at a boundary is not capitalised, so "1st_costume" stays "1st Costume".
    """
    if not name:
        return name
    try:
        spaced = re.sub(r"\s+", " ", str(name).replace("_", " ")).strip()
        out = []
        cap = True
        for ch in spaced:
            if ch in " -(":
                cap = True
                out.append(ch)
            elif cap and ch.isalpha():
                cap = False
                out.append(ch.upper())
            else:
                # a letter or digit has consumed the boundary; punctuation
                # (', :, .) leaves it pending for the next real word
                if ch.isalnum():
                    cap = False
                out.append(ch)
        return "".join(out)
    except Exception:
        return str(name)

def folder_component(name: str, fallback: str = "misc", max_length: int = 120) -> str:
    """sanitize_path_component(pretty_folder_name(...)) — the folder name a worker
    should use. Prettify first so the Windows reserved-name guard still sees "CON"
    rather than the " CON" that underscore-to-space would leave behind. The fallback
    is prettified too: "anime_pictures" is a folder name as much as a tag is."""
    return sanitize_path_component(pretty_folder_name(name), pretty_folder_name(fallback), max_length)

def sanitize_path_component(name: str, fallback: str = "misc", max_length: int = 120) -> str:
    """Make a tag or directory name completely safe for Windows and POSIX filesystems.

    Removes prohibited characters (< > : " / \\ | ? * and control chars 0x00-0x1F),
    strips trailing/leading spaces and dots, avoids Windows reserved names (CON, AUX, etc.),
    and enforces a safe maximum length.
    """
    if not name:
        return fallback
    try:
        cleaned = _UNSAFE_PATH_CHARS_RE.sub("", str(name))
        cleaned = cleaned.strip().rstrip(". ").strip()
        if not cleaned:
            return fallback
        # Check against Windows reserved device names
        root_name = cleaned.split(".")[0].upper()
        if root_name in _WINDOWS_RESERVED_NAMES:
            cleaned = f"_{cleaned}"
        if len(cleaned) > max_length:
            cleaned = cleaned[:max_length].rstrip(". ")
        # byte budget too: 120 CJK chars = 360 bytes > NAME_MAX 255
        encoded = cleaned.encode("utf-8", "ignore")
        if len(encoded) > 240:
            cleaned = encoded[:240].decode("utf-8", "ignore").rstrip(". ")
        return cleaned or fallback
    except Exception:
        return fallback

def sanitize_filename(name: str, fallback: str = "image.jpg", max_length: int = 150) -> str:
    """Make a filename safe for the filesystem while preserving its extension."""
    if not name:
        return fallback
    try:
        base, ext = os.path.splitext(str(name).strip())
        safe_ext = _UNSAFE_PATH_CHARS_RE.sub("", ext).strip().rstrip(". ")
        if safe_ext == ".":
            safe_ext = ""
        safe_base = sanitize_path_component(base, fallback="image", max_length=max(10, max_length - len(safe_ext)))
        return f"{safe_base}{safe_ext}" if safe_ext else safe_base
    except Exception:
        return fallback

# zip rides with videos: the workers' "-video" exclusion group covers it (ugoira
# zips are converted to gif first and routed by the caller)
VIDEO_EXTS = {"mp4", "webm", "mov", "avi", "mkv", "zip"}

_SSRF_BLOCKED_HOSTS = frozenset({"metadata.google.internal", "metadata", "instance-data"})

# 198.18.0.0/15 is benchmark space that fake-IP proxies (Clash/v2ray TUN)
# hand out for every domain — connections route via the TUN to the real
# host, so it must not count as "non-public" here.
_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")

# Explicit non-public ranges: ipaddress' is_private/is_global tables
# differ between Python versions and miss some of these entirely
# (100.64.0.0/10 CGNAT is neither private nor global; fec0::/10
# site-local deprecated reads as global), so the guard cannot rely on
# the flags alone.
_SSRF_BLOCKED_NETS = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
    "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
    "192.88.99.0/24", "192.168.0.0/16", "198.51.100.0/24",
    "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
    "::/128", "::1/128", "100::/64", "2001::/23", "2001:db8::/32",
    "fc00::/7", "fe80::/10", "fec0::/10", "ff00::/8",
))

# NAT64 translation prefixes: the last 32 bits embed the IPv4 target,
# so 64:ff9b::a9fe:a9fe reaches 169.254.169.254 through a translator
# while looking like a global IPv6 address.
_NAT64_NETS = (ipaddress.ip_network("64:ff9b::/96"),
               ipaddress.ip_network("64:ff9b:1::/48"))


def _ssrf_blocked_ip(ip):
    if isinstance(ip, ipaddress.IPv6Address):
        # IPv4-mapped / NAT64 / 6to4 / Teredo forms are judged by the
        # IPv4 address they embed, not by the wrapper's own flags
        # (::ffff:127.0.0.1, 64:ff9b::7f00:1, ...).
        mapped = ip.ipv4_mapped
        if mapped is not None:
            return _ssrf_blocked_ip(mapped)
        if any(ip in net for net in _NAT64_NETS):
            return _ssrf_blocked_ip(
                ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        embedded = ip.sixtofour
        if embedded is not None and _ssrf_blocked_ip(embedded):
            return True
        if ip.teredo is not None and _ssrf_blocked_ip(ip.teredo[0]):
            return True
    if ip in _FAKE_IP_NET:
        return False
    if any(ip.version == net.version and ip in net
           for net in _SSRF_BLOCKED_NETS):
        return True
    return (ip.is_loopback or ip.is_link_local or ip.is_multicast
            or ip.is_unspecified or ip.is_private)


def validate_public_url(url, resolve=True):
    """SSRF guard for server-side fetches of user-supplied URLs.

    Raises ValueError for non-http(s) schemes, credential-bearing URLs,
    and any host that is or resolves to a non-global address (loopback,
    private, link-local incl. cloud metadata 169.254.169.254, reserved,
    multicast). With resolve=True (direct connection) DNS failure fails
    CLOSED: the connect would fail anyway, and failing open let a
    rebinding name through on a resolver hiccup. Callers behind a proxy
    pass resolve=False — names resolve remotely there, so local DNS
    answers must not gate the fetch — but scheme, embedded credentials,
    metadata hostnames and literal private/metadata IPs are still
    blocked, proxy or not.
    """
    import socket
    from urllib.parse import urlsplit

    parsed = urlsplit(str(url or ""))
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Blocked non-http(s) URL scheme: {parsed.scheme!r}")
    if parsed.username or parsed.password:
        raise ValueError("Blocked URL with embedded credentials")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("Blocked URL without a host")
    if host in _SSRF_BLOCKED_HOSTS or host == "localhost" \
            or host.endswith(".localhost"):
        raise ValueError(f"Blocked metadata hostname: {host}")
    # inet_aton forms (2130706433, 0x7f000001, 0177.0.0.1) parse as
    # loopback in curl/browsers but not in ipaddress
    if re.fullmatch(r"[0-9a-fx.]+", host) and any(c.isdigit() for c in host):
        try:
            packed = socket.inet_aton(host)
            literal_aton = ipaddress.ip_address(packed)
        except (OSError, ValueError):
            literal_aton = None
        if literal_aton is not None and _ssrf_blocked_ip(literal_aton):
            raise ValueError(f"Blocked non-public address: {host}")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if _ssrf_blocked_ip(literal):
            raise ValueError(f"Blocked non-public address: {host}")
        return None
    if not resolve:
        return None  # proxy resolves remotely; literal checks above still ran
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        raise ValueError(f"Blocked unresolvable host: {host}")
    resolved = []
    for info in infos:
        try:
            resolved.append(ipaddress.ip_address(info[4][0]))
        except (ValueError, IndexError):
            continue
    if not resolved:
        raise ValueError(f"Blocked unresolvable host: {host}")
    # ANY non-public record blocks: the HTTP client picks which record
    # to connect to (happy-eyeballs / resolver order), so a mixed
    # public+private answer is a rebinding shape, not a legitimate
    # host — validating "at least one public" left the private record
    # reachable. The fake-IP exception above still lets TUN proxies
    # hand out 198.18.0.0/15 for every name.
    if any(_ssrf_blocked_ip(ip) for ip in resolved):
        raise ValueError(f"Blocked host resolving to non-public address: {host}")
    return None


_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def validated_redirect_url(current_url, location, resolve=True):
    """Absolute, SSRF-validated target for a redirect Location header.

    A public URL redirecting to 169.254.169.254 / 127.0.0.1 was the hole
    left by validating only the first hop: every hop gets the same guard
    as the original URL."""
    from urllib.parse import urljoin
    target = urljoin(str(current_url), str(location or ""))
    validate_public_url(target, resolve=resolve)
    return target


def _strip_cross_host_auth(headers, from_url, to_url):
    """Copy of headers with Authorization dropped on a host change, so a
    redirect cannot bounce a session Bearer token to another host."""
    from urllib.parse import urlsplit
    out = dict(headers or {})
    a, b = urlsplit(str(from_url)), urlsplit(str(to_url))
    def _origin(u):
        port = u.port or (443 if u.scheme == "https" else 80)
        return (u.scheme.lower(), (u.hostname or "").lower(), port)
    if _origin(a) != _origin(b):
        for key in [k for k in out if k.lower() in
                    ("authorization", "cookie", "x-api-key")]:
            del out[key]
    return out


@contextlib.asynccontextmanager
async def validated_session_get(session, url, headers=None, timeout=None,
                                resolve=True, max_redirects=5):
    """aiohttp GET that re-validates every redirect hop (aiohttp's own
    redirect following would fetch the target unchecked). Validation
    does blocking DNS (getaddrinfo) — run it in a thread, never on
    the event loop, or one slow resolver stalls every worker."""
    await await_thread(validate_public_url, url, resolve=resolve)
    current, hdrs = url, dict(headers or {})
    for _ in range(max_redirects + 1):
        resp = await session.get(current, headers=hdrs, timeout=timeout,
                                 allow_redirects=False).__aenter__()
        location = resp.headers.get("Location") if resp.status in _REDIRECT_STATUSES else None
        if not location:
            try:
                yield resp
            finally:
                await resp.__aexit__(None, None, None)
            return
        try:
            target = await await_thread(validated_redirect_url, current,
                                        location, resolve=resolve)
        except BaseException:
            await resp.__aexit__(None, None, None)
            raise
        hdrs = _strip_cross_host_auth(hdrs, current, target)
        await resp.__aexit__(None, None, None)
        current = target
    raise RuntimeError(f"Too many redirects fetching {url}")


def get_following_validated_redirects(get_fn, url, resolve=True,
                                      max_redirects=5, **kwargs):
    """Sync (requests/curl_cffi) twin of validated_session_get: manual
    redirect following with per-hop SSRF validation and cross-host
    Authorization stripping. get_fn is a session/module .get callable."""
    validate_public_url(url, resolve=resolve)
    current = url
    kwargs = dict(kwargs)
    kwargs["allow_redirects"] = False
    for _ in range(max_redirects + 1):
        resp = get_fn(current, **kwargs)
        status = int(getattr(resp, "status_code", getattr(resp, "status", 0)) or 0)
        location = resp.headers.get("Location") if status in _REDIRECT_STATUSES else None
        if not location:
            return resp
        try:
            target = validated_redirect_url(current, location, resolve=resolve)
        except BaseException:
            try:
                resp.close()
            except Exception:
                pass
            raise
        kwargs["headers"] = _strip_cross_host_auth(
            kwargs.get("headers"), current, target)
        try:
            resp.close()
        except Exception:
            pass
        current = target
    raise RuntimeError(f"Too many redirects fetching {url}")


def media_subdir(ext: str) -> str:
    """Leaf folder under <tag>/<rating> for a file's media kind."""
    e = (ext or "").lower().lstrip(".")
    if e in VIDEO_EXTS:
        return "Videos"
    if e == "gif":
        return "Gifs"
    return "Images"

_DIRS_CACHE: dict[str, str] = {}
_DIRS_LOCK = threading.Lock()

# grace window before a fresh download's UI cards (log/history/gallery) are
# published; files killed by a keep-larger swap inside the window are simply
# dropped — the doomed card never flashes through any view. With auto-JXL
# conversion on, a download instead stays unpublished until its own .jxl
# commit is done (PUBLISH_HOLD_MAX_S caps the wait; encode failures publish
# the original file from the converter).
def _env_float(name, default):
    """Float env var with fallback — a typo in .env must not crash import."""
    try:
        return float(str(os.getenv(name, "")).strip())
    except (TypeError, ValueError):
        return float(default)


PUBLISH_GRACE_S = _env_float("PUBLISH_GRACE_S", 2)
PUBLISH_HOLD_MAX_S = _env_float("PUBLISH_HOLD_MAX_S", 180)

_PUBLISH_HOLD_LOCK = threading.Lock()
_PUBLISH_WAKE = threading.Event()
_PENDING_PUBLISH = {}
# filepath -> [spec, ...]: a second download landing on a path whose
# first spec is still held/graced queues behind it instead of
# overwriting (and silently losing) the first spec
_PENDING_OVERFLOW = {}
_PUBLISHING = {}  # filepath -> {gen: site}: popped, card not appended yet
# filepath -> newest generation that began publishing; a stale spec's
# retraction must not delete rows a newer spec for the path created
_LAST_PUBLISHED_GEN = {}
_PUBLISH_GEN = itertools.count(1)

def mark_download_held(abs_fp):
    """Rems_Dl queues a conversion for this download — hold its cards until
    the converter releases them."""
    with _PUBLISH_HOLD_LOCK:
        spec = _PENDING_PUBLISH.get(abs_fp)
        if spec is not None:
            spec["held"] = time.time()
            _PUBLISH_WAKE.set()

def _repoint_converted(spec, converted_abs):
    try:
        rel = os.path.relpath(converted_abs, MASTER_FOLDER)
    except ValueError:
        rel = converted_abs
    spec["filepath"] = converted_abs
    spec["rel_path"] = rel.replace(os.sep, "/")
    spec["filename"] = os.path.basename(converted_abs)
    spec["write_metadata"] = False

def release_download_publish(abs_fp, converted_abs=None):
    """Converter finished: publish now, against the .jxl when the commit
    replaced the file (tags are baked by then; metadata writing is skipped).
    A checker loop owns publication when the converter never runs or the
    hold expired."""
    return _pop_and_publish(abs_fp, converted_abs)

def _publish_spec(spec):
    """Publish one download's UI cards. The file must exist at publish time —
    a keep-larger kill discards the publication outright; a kill racing the
    publish itself is retracted right after the log card is appended."""
    filepath = spec["filepath"]
    gen = spec.get("_gen")
    if gen is not None:
        with _PUBLISH_HOLD_LOCK:
            if len(_LAST_PUBLISHED_GEN) > 20000:
                _LAST_PUBLISHED_GEN.clear()
            if gen > _LAST_PUBLISHED_GEN.get(filepath, 0):
                _LAST_PUBLISHED_GEN[filepath] = gen
    if not os.path.exists(filepath):
        # the converter's commit may have unlinked the source between the
        # hold's pop and this check — the fresh jxl sibling replaced it
        jxl = os.path.splitext(filepath)[0] + ".jxl"
        if os.path.exists(jxl):
            _repoint_converted(spec, jxl)
            filepath = spec["filepath"]
        else:
            return
    rel_path = spec["rel_path"]
    filename = spec["filename"]
    site = spec["site"]
    failed = []
    try:
        # send_tags first: the viewer's tag box reads imageHistory via the
        # update_history socket, so the history row must exist before the
        # image is clickable
        send_tags(site, filename, spec["tags_list"], spec["artists"], rel_path,
                  spec["characters"], spec["copyrights"], spec["metadata_tags"],
                  spec["outfits"], spec["groups"], spec["hair"], spec["eyes"])
    except Exception as e:
        failed.append("history")
        print_redacted(f"[DEDUP] history publish failed for {filepath}: {e}")
    if spec.get("write_metadata", True):
        try:
            write_image_metadata(filepath, spec["tags_list"], spec["artists"], site,
                                 spec["characters"], spec["copyrights"],
                                 spec["metadata_tags"], spec["outfits"],
                                 spec["groups"], spec["hair"], spec["eyes"],
                                 extra_sites=extract_site_tags(spec["tags_list"],
                                                               spec["metadata_tags"], site))
        except Exception as e:
            failed.append("metadata")
            print_redacted(f"[DEDUP] metadata write failed for {filepath}: {e}")
    try:
        add_to_gallery(site, filename, rel_path, spec["tags_list"], spec["artists"],
                       spec["characters"], spec["copyrights"], spec["metadata_tags"],
                       spec["outfits"], spec["groups"], spec["hair"], spec["eyes"],
                       spec.get("rating"))
    except Exception as e:
        failed.append("gallery")
        print_redacted(f"[DEDUP] gallery publish failed for {filepath}: {e}")
    spec["log"](f"[SUCCESS] Downloaded {filename} {spec['count_head']} "
                f"|PATH| {rel_path} |TAGS| {spec['top_tags']} |TAGD| {spec['tagd']}{dims_log_token(filepath)}")
    if failed:
        spec["log"](f"[WARN] {filename} downloaded but not indexed ({', '.join(failed)})")
    if not os.path.exists(filepath):
        # a keep-larger kill landed while these cards were being created —
        # the killer's own event fired too early to match them, so retract
        # every view here
        gid = _retract_published(rel_path, filename, gen=gen,
                                 filepath=filepath)
        socketio_emit("image_deleted",
                      {"id": gid, "filename": filename, "filepath": rel_path})

def safe_ensure_dir(path: str) -> str:
    """Ensure directory exists with safe, sanitized components across all platforms (Windows, Linux, macOS).
    Creates parent directories safely.
    """
    if not path:
        return ""
    with _DIRS_LOCK:
        safe_path = _DIRS_CACHE.get(path)
    if safe_path is None:
        try:
            drive, rest = os.path.splitdrive(path)
            is_abs = os.path.isabs(path)
            parts = [p for p in rest.replace("\\", "/").split("/") if p]
            # existing ancestors are the user's real folders (a master
            # named "My:Folder" on Linux) — keep them verbatim, sanitize
            # only the components we are about to create
            safe_parts = []
            probe = drive + os.sep if drive else (os.sep if is_abs else ".")
            creating = False
            for part in parts:
                if not creating and os.path.isdir(os.path.join(probe, part)):
                    safe_parts.append(part)
                    probe = os.path.join(probe, part)
                else:
                    creating = True
                    safe_parts.append(sanitize_path_component(part))
            if drive:
                prefix = drive + os.sep if drive.endswith(":") else drive
                safe_path = os.path.join(prefix, *safe_parts)
            elif is_abs:
                safe_path = os.path.join(os.sep, *safe_parts)
            else:
                safe_path = os.path.join(*safe_parts) if safe_parts else "."
        except Exception:
            try:
                os.makedirs(path, exist_ok=True)
            except Exception:
                pass
            return path
    # cache result; re-check isdir before makedirs only when it was
    # written before (the dir may be deleted mid-run outside our control)
    with _DIRS_LOCK:
        if len(_DIRS_CACHE) > 20000:
            _DIRS_CACHE.clear()
        _DIRS_CACHE[path] = safe_path
    if not os.path.isdir(safe_path):
        os.makedirs(safe_path, exist_ok=True)
    return safe_path

def safe_filepath(folder: str, filename: str) -> tuple:
    """Sanitize filename and ensure parent folder exists, returning (safe_filepath, safe_filename)."""
    safe_name = sanitize_filename(filename)
    safe_dir = safe_ensure_dir(folder)
    return os.path.join(safe_dir, safe_name), safe_name

def send_tags(worker_name, filename, tags_list, artist_list=None, filepath=None,
              characters=None, copyrights=None, metadata_tags=None, outfits=None,
              groups=None, hair=None, eyes=None):
    if artist_list is None: artist_list = []
    tag_callback(worker_name, filename, tags_list, artist_list, filepath, characters, copyrights, metadata_tags, outfits, groups, hair, eyes)

def default_emit(_event, _data): pass
emit_callback = default_emit
def socketio_emit(event, data): emit_callback(event, data)

# Optional callback installed by Rems_Dl. A keep-larger replacement can
# remove a file that was already published in the gallery/history/cache; the
# callback removes those stale references without making dedup depend on Flask.
dedup_replaced_hook = None
# Same dependency direction: Rems_Dl installs the history-row delete by
# filepath for the deferred-publish retraction below.
history_delete_hook = None

def _retract_published(rel_path, filename, gen=None, filepath=None):
    """Remove the gallery row just created for a file that was killed before
    its deferred UI publish finished (keep-larger landed inside the grace
    window, so the killer's own event raced ahead of the cards). Returns the
    row id for the retraction socket, or None when no row existed."""
    if gen is not None and filepath is not None:
        with _PUBLISH_HOLD_LOCK:
            newer = _LAST_PUBLISHED_GEN.get(filepath, 0) > gen
            queued = _PENDING_PUBLISH.get(filepath)
            newer = newer or (queued is not None
                              and queued.get("_gen", 0) > gen)
            newer = newer or any(s.get("_gen", 0) > gen
                                 for s in _PENDING_OVERFLOW.get(filepath, ()))
        if newer:
            # the path was recreated and a newer spec owns its rows now;
            # retracting by path would delete the new file's cards
            return None
    gid = None
    with _GALLERY_LOCK:
        gallery = _gallery_cached_locked()
        if "by_path" not in _gallery_cache or "by_fn_paths" not in _gallery_cache:
            _reindex_gallery_locked(gallery)
        key = gallery_path_key(rel_path)
        victim = _gallery_cache.get("by_path", {}).get(key)
        if victim is None:
            base = os.path.basename(rel_path)
            twins = [i for i in gallery["images"]
                     if i.get("filename") == base and i.get("filepath")
                     and gallery_path_key(i.get("filepath")) == key]
            victim = twins[0] if len(twins) == 1 else None
        if victim is not None:
            gid = victim.get("id") or filename
            gallery["images"].remove(victim)
            drop_gallery_path_index(victim)
            try:
                _store().delete(gid)
            except Exception as e:
                print_redacted("Retract gallery error:", e)
    if history_delete_hook:
        try:
            history_delete_hook(rel_path)
        except Exception as e:
            print_redacted("Retract history error:", e)
    return gid

def cleanup_replaced(old_path, stat_info=None):
    """Best-effort notification after keep-larger successfully removed a file.

    The core dedup store remains usable without the desktop application. Hook
    failures must never turn a successful replacement into a failed download.
    ``stat_info`` is the pre-unlink stat identity used by versioned caches.
    One-argument hooks remain supported for downstream integrations.
    """
    hook = dedup_replaced_hook
    if not hook:
        return
    try:
        if stat_info is None:
            hook(old_path)
        else:
            # arity decided up front: a 2-arg hook raising TypeError in
            # its own body must not be re-invoked as a 1-arg hook
            import inspect
            try:
                params = [q for q in inspect.signature(hook).parameters.values()
                          if q.kind in (q.POSITIONAL_ONLY, q.POSITIONAL_OR_KEYWORD,
                                        q.VAR_POSITIONAL)]
                two = len(params) >= 2 or any(
                    q.kind == q.VAR_POSITIONAL for q in params)
            except (TypeError, ValueError):
                two = True
            if two:
                hook(old_path, stat_info)
            else:
                hook(old_path)
    except Exception as e:
        print_redacted("Dedup replace cleanup error:", e)

TAG_TYPE_MAP = {0: "tag", 1: "artist", 3: "copyright", 4: "character", 5: "metadata"}

def load_gallery():
    """Return the gallery, cached in memory after first store read.

    All readers/mutators share one object (guarded by _GALLERY_LOCK), so
    concurrent workers can't clobber each other's entries.

    Entries carry every column EXCEPT tags: tags live in their own table and
    are read on demand via gallery_tags_for(). That split is what stops
    resident memory from growing with the size of the library.
    Call save_gallery() to persist.
    """
    with _GALLERY_LOCK:
        return _gallery_cached_locked()

def _store():
    from core.gallery_store import get_store
    return get_store()

def gallery_tags_for(ids):
    """{entry id: tags} for a batch — the on-demand tag read.

    Do not stash the result on the entries: keeping tags resident again is
    the exact growth this split exists to prevent.
    """
    return _store().get_tags_many(ids)


def gallery_tag_counts(ids):
    """{entry id: tag count} — the rescan's tag-poor check without
    loading every tag string."""
    return _store().tag_counts(ids)


def search_tag_ids(term, exact=False):
    """Ids whose tags match `term`, answered by the database.

    Reading all 497725 tag rows to filter them in Python cost ~0.8s per
    gallery request; this touches only the matching rows instead.
    """
    return _store().ids_matching_tags(term, exact)

def all_gallery_ids():
    return _store().all_ids()

def search_gallery_dims(conds):
    """Ids matching every (dim, op, value) — the h:/w: gallery search."""
    return _store().ids_matching_dims(conds)

def probe_image_dims(filepath):
    """(width, height) or None — videos and corrupt files are undimensionable."""
    try:
        # pylint: disable-next=unused-import
        import pillow_jxl  # noqa: F401  registers the optional JXL codec with PIL
    except Exception:
        pass
    from PIL import Image
    try:
        with Image.open(filepath) as im:
            return int(im.width), int(im.height)
    except Exception:
        return None

def _probe_resolve(stored):
    """Stored paths are master-relative; the backfill runs wherever the app
    launched, so resolve against MASTER_FOLDER before opening."""
    if stored and not os.path.isabs(stored):
        return os.path.join(MASTER_FOLDER, stored)
    return stored

def dims_log_token(filepath):
    """' |DIMS| W H' suffix for the SUCCESS log lines — the log card renders
    the same pixel-dims pill as history rows and the viewer. Empty for
    videos/undimensionable files."""
    dims = probe_image_dims(filepath)
    return f" |DIMS| {dims[0]} {dims[1]}" if dims else ""

_dims_backfill_started = False
_dims_backfill_lock = threading.Lock()

def _sync_resident_dims(fixed):
    """Copy freshly probed dimensions into the resident entries — the gallery
    cache is read once, so without this the UI would not see backfilled dims
    until the next restart. The -1 sentinel goes along for the ride."""
    try:
        with _GALLERY_LOCK:
            g = _gallery_cache["data"]
            if not g:
                return
            for img in g.get("images", []):
                key = img.get("id") or img.get("filename")
                if key in fixed and img.get("width") is None:
                    dims = fixed[key]
                    img["width"] = dims[0] if dims else -1
                    img["height"] = dims[1] if dims else -1
    except Exception:
        pass

def start_dims_backfill(workers=2):
    """Fill width/height for rows saved before the columns existed (or rows
    whose download predates the probe). File probes run gently in a small
    thread pool so background indexing never starves UI or disk I/O."""
    global _dims_backfill_started
    with _dims_backfill_lock:
        if _dims_backfill_started:
            return
        _dims_backfill_started = True

    def _backfill():
        global _dims_backfill_started
        try:
            _backfill_loop()
        except Exception as e:
            print_redacted(f"[DIMS] backfill stopped: {e}")
        finally:
            # Reset so a later start_dims_backfill() can retry — a
            # transient store error used to wedge this for the process.
            with _dims_backfill_lock:
                _dims_backfill_started = False

    def _backfill_loop():
        from concurrent.futures import ThreadPoolExecutor
        try:
            _store().reset_dim_sentinels()
        except Exception:
            pass
        failures = 0
        with ThreadPoolExecutor(max_workers=workers,
                                thread_name_prefix="rems-dims") as pool:
            while True:
                try:
                    batch = _store().entries_missing_dims(500)
                except Exception as e:
                    failures += 1
                    if failures >= 5:
                        print_redacted(f"[DIMS] backfill giving up: {e}")
                        return
                    time.sleep(min(5.0, 0.1 * 2 ** failures))
                    continue
                if not batch:
                    return
                # map submits the whole batch at once and yields results in
                # order — probes run 8-wide, writes land as one transaction
                # per batch (commit-per-row crawled at fsync pace)
                fixed = {}
                updates = []
                for (gid, _fp), dims in zip(
                        batch, pool.map(probe_image_dims,
                                        (_probe_resolve(fp)
                                         for _, fp in batch))):
                    fixed[gid] = dims
                    updates.append((dims[0] if dims else -1,
                                    dims[1] if dims else -1, gid))
                try:
                    # -1 marks "probed, no dimensions" (video/corrupt) so the
                    # selector stops re-picking it
                    _store().set_dims_bulk(updates)
                except Exception as e:
                    # Swallowing this re-selected the same 500 rows
                    # forever, re-probing in a hot loop. Back off and
                    # give up after bounded retries; the flag reset in
                    # _backfill lets a later start try again.
                    failures += 1
                    if failures >= 5:
                        print_redacted(f"[DIMS] backfill giving up: {e}")
                        return
                    time.sleep(min(5.0, 0.1 * 2 ** failures))
                    continue
                failures = 0
                _sync_resident_dims(fixed)
                time.sleep(0.02)

    try:
        threading.Thread(target=_backfill, name="rems-dims-backfill",
                         daemon=True).start()
    except Exception:
        with _dims_backfill_lock:
            _dims_backfill_started = False
        raise

def entry_tags(img):
    """Tags for one gallery entry.

    The resident list carries no tags, so a bare img.get("tags") reads as
    "no tags" — and code that writes its verdict back would then overwrite
    the real stored tags with nothing. Every tag reader goes through here
    instead, and the result is deliberately not stored on the entry.
    """
    tags = img.get("tags")
    if tags is not None:
        return tags
    gid = img.get("id") or img.get("filename")
    if gid is None:
        return {}
    return gallery_tags_for([gid]).get(gid) or {}

def _load_gallery_from_store():
    images = _store().lightweight_entries()
    # site names are canonicalised at read time (the rescan writes raw folder
    # names); filters match on the canonical form
    for img in images:
        site = img.get("site", "")
        canon = normalize_site(site)
        if canon != site:
            img["site"] = canon
    return {"images": images}

def save_gallery(data):
    """Persist the gallery.

    save_entries() writes tags only for entries carrying a `tags` key, so the
    tagless copies load_gallery() returns update their own columns and cannot
    clear the tags stored for them. Entries missing from the list are pruned
    (that is how a rescan drops entries whose file is gone).
    """
    with _GALLERY_LOCK:
        pruned = _store().save_entries(data.get("images", []))
        _reindex_gallery_locked(data)
    if pruned:
        # a partial list would silently drop rows; make any prune visible
        print_redacted(f"[GALLERY] save pruned {pruned} entries")

def save_gallery_partial(entries):
    """Persist only the given entries — no prune, index kept warm.

    For checkpoint paths (the md5 heal): the entries are the resident objects
    already mutated in place, so the cache needs no sync and the filename set
    cannot change.
    """
    with _GALLERY_LOCK:
        _store().save_entries_partial(entries)

_GALLERY_LOCK = threading.RLock()
_gallery_cache = {"data": None, "filenames": set(), "by_fn": {},
                  "by_path": {}, "by_fn_paths": {}}


def gallery_path_key(filepath, master_root=None):
    """Canonical identity for a gallery file, independent of its basename.

    Stored gallery paths may be master-relative paths through a .gallery_roots
    symlink or absolute external-root paths. realpath makes those aliases point
    at the same file while keeping two equal basenames in different folders
    distinct.
    """
    if not filepath:
        return None
    path = os.path.expanduser(str(filepath))
    if not os.path.isabs(path):
        path = os.path.join(master_root or MASTER_FOLDER, path)
    return os.path.normcase(os.path.realpath(os.path.normpath(path)))


def gallery_id_for_path(site, filepath, filename=None, master_root=None):
    """Stable ID shared by scan and live-download paths.

    New rows are keyed by canonical path. Existing IDs are never rewritten,
    preserving references already stored in gallery_tags and browser state.
    """
    key = gallery_path_key(filepath, master_root=master_root)
    if key:
        return hashlib.sha256(("gallery-path-v2:" + key).encode(
            "utf-8", "surrogateescape")).hexdigest()[:16]
    return hashlib.sha256((f"gallery-legacy:{normalize_site(site)}:{filename or ''}")
                          .encode("utf-8", "surrogateescape")).hexdigest()[:16]


def relocate_gallery_file(old_abs, new_abs):
    """Rename an indexed image in place, keeping its gallery id and tags.

    Gallery ids are path-derived, so a bare filesystem rename would make the
    next scan treat the file as new and orphan its tag rows. This moves the
    file and repoints both stores under the gallery lock; any store failure
    moves the file back before raising.
    """
    old = os.path.abspath(os.fspath(old_abs))
    new = os.path.abspath(os.fspath(new_abs))
    if os.path.islink(old) or os.path.islink(new):
        raise ValueError("Refusing to relocate a symbolic link")
    if os.path.realpath(os.path.dirname(old)) != os.path.realpath(os.path.dirname(new)):
        raise ValueError("Relocation must stay in the same directory")
    root = os.path.realpath(MASTER_FOLDER)
    old_r, new_r = os.path.realpath(old), os.path.realpath(new)
    indexed = old_r.startswith(root + os.sep)
    old_rel = os.path.relpath(old_r, root) if indexed else old
    new_rel = os.path.relpath(new_r, root) if indexed else new
    old_key = gallery_path_key(old_rel, master_root=MASTER_FOLDER)

    # The exists-check, the rename and the store updates are one
    # critical section: renaming outside the lock let a concurrent
    # relocate/download create the destination between check and
    # rename, and os.rename silently overwrote it. publish_no_clobber
    # (hard-link + unlink) makes the move itself refuse an existing
    # destination even against writers outside this lock.
    with _GALLERY_LOCK:
        if os.path.exists(new) or not publish_no_clobber(old, new):
            raise FileExistsError(new)
        try:
            store = _store()
            store.relocate_filepath(old_rel, new_rel, old, new)
            try:
                from core.dedup_store import get_store as get_dedup_store
                get_dedup_store().relocate_filepath(old, new)
            except BaseException:
                store.relocate_filepath(new_rel, old_rel, new, old)
                raise
            cache = _gallery_cache["data"]
            if cache is not None:
                entry = next((item for item in cache.get("images", [])
                              if gallery_path_key(item.get("filepath"),
                                                  master_root=MASTER_FOLDER) == old_key), None)
                if entry is not None:
                    entry["filepath"] = new_rel
                    entry["filename"] = os.path.basename(new)
                    _reindex_gallery_locked(cache)
        except BaseException:
            # move back without clobbering anything recreated at `old`
            publish_no_clobber(new, old)
            raise
    return new

# entries whose tags are read per pass (heal, filtering) — keeps a whole
# library's tags off the heap at once
_TAG_CHUNK = 500

def _gallery_cached_locked():
    g = _gallery_cache["data"]
    if g is None:
        g = _load_gallery_from_store()
        _gallery_cache["data"] = g
        _reindex_gallery_locked(g)
    return g

def _reindex_gallery_locked(g):
    """Rebuild filename compatibility and canonical-path indexes.

    ``by_fn`` remains for old callers that have no path. New lookups use
    ``by_path`` first, and ``by_fn_paths`` deliberately stores every same-name
    occurrence instead of collapsing different files into one identity.
    """
    filenames = set()
    by_fn = {}
    by_path = {}
    by_fn_paths = {}
    for entry in g.get("images", []):
        fn = entry.get("filename")
        if fn is not None:
            filenames.add(fn)
            by_fn[fn] = entry
            by_fn_paths.setdefault(fn, []).append(entry)
        key = gallery_path_key(entry.get("filepath"))
        if key:
            by_path[key] = entry
    _gallery_cache["filenames"] = filenames
    _gallery_cache["by_fn"] = by_fn
    _gallery_cache["by_path"] = by_path
    _gallery_cache["by_fn_paths"] = by_fn_paths

def drop_gallery_path_index(entry):
    """Pop one removed entry's index keys without a full reindex.

    _reindex_gallery_locked realpaths every row (~300ms at 30k images) while
    callers hold _GALLERY_LOCK; delete paths know exactly which keys leave.
    A stale by_path ghost would make add_to_gallery "update" a removed row
    instead of inserting the new file. The name indexes are purged for the
    same reason plus memory: by_fn_paths ghosts pin the dead row dict once
    per delete/re-download cycle until the next cold-load reindex.
    """
    fp = entry.get("filepath")
    fn = entry.get("filename")
    if fp:
        key = gallery_path_key(fp)
        by_path = _gallery_cache.get("by_path")
        if key and isinstance(by_path, dict) and by_path.get(key) is entry:
            by_path.pop(key, None)
    if not fn:
        return
    rows = _gallery_cache.get("by_fn_paths")
    if isinstance(rows, dict) and fn in rows:
        kept = [r for r in rows[fn] if r is not entry]
        if kept:
            rows[fn] = kept
        else:
            rows.pop(fn, None)
            names = _gallery_cache.get("filenames")
            if isinstance(names, set):
                names.discard(fn)
    by_fn = _gallery_cache.get("by_fn")
    if isinstance(by_fn, dict) and by_fn.get(fn) is entry:
        kept = [r for r in (rows.get(fn) if isinstance(rows, dict) else None) or []
                if r is not entry]
        if kept:
            by_fn[fn] = kept[-1]
        else:
            by_fn.pop(fn, None)

# --- tag-category repair: downloads freeze categories at fetch time, so a
# tag that failed its lookup (or hit the v1 [:150] fetch cap) stays in the
# general bucket forever even after later runs heal the worker cache. ---

def _norm_cat(c):
    """Cache values are category strings; old entries store raw type ints."""
    if isinstance(c, str) and c in _TAG_CAT_SET:
        return c
    return TAG_TYPE_MAP.get(c, "tag") if isinstance(c, int) and not isinstance(c, bool) else "tag"

_TAG_CAT_SET = frozenset(TAG_CATEGORIES)

def load_tag_caches():
    """{site: {tag: category}} from database/*_tag_types.json."""
    caches = {}
    db = os.path.join(BASE_DIR, "database")
    if not os.path.isdir(db):
        return caches
    for name in os.listdir(db):
        if not name.endswith("_tag_types.json"):
            continue
        try:
            with open(os.path.join(db, name), encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(raw, dict):
            caches[name[:-len("_tag_types.json")]] = {t: _norm_cat(c) for t, c in raw.items()}
    return caches

def recategorize_tags(tags_dict, site, caches):
    """Move tags between buckets to the category the site's cache knows;
    True if anything moved. Only the tag-type buckets — outfit/group/hair/
    eyes come from other sources (zerochan titles) and cache never yields them.
    Caches from load_tag_caches() are pre-normalized — the per-tag _norm_cat
    only guards direct callers with raw entries."""
    cache = caches.get(site)
    if not cache or not isinstance(tags_dict, dict):
        return False
    changed = False
    for bucket in ("tag", "artist", "character", "copyright", "metadata"):
        lst = tags_dict.get(bucket)
        if not isinstance(lst, list):
            continue
        keep = []
        for t in lst:
            raw = cache.get(t)
            cat = _norm_cat(raw) if raw is not None else None
            if cat and cat != bucket:
                target = tags_dict.setdefault(cat, [])
                if t not in target:
                    target.append(t)
                changed = True
            else:
                keep.append(t)
        if len(keep) != len(lst):
            tags_dict[bucket] = keep
    return changed

_recat_fp = None  # cache fingerprint from the last heal — skip full scans

def _tag_caches_fingerprint():
    """Cheap (name,size,mtime) signature of database/*_tag_types.json."""
    db = os.path.join(BASE_DIR, "database")
    fp = []
    try:
        for name in sorted(os.listdir(db)):
            if name.endswith("_tag_types.json"):
                st = os.stat(os.path.join(db, name))
                fp.append((name, st.st_size, st.st_mtime_ns))
    except OSError:
        pass
    return tuple(fp)

_live_fp = None        # cache fingerprint at the last per-image heal load
_live_caches = None    # {site: {tag: category}} kept alive across images

def _live_tag_caches():
    """Caches for per-image heals: reload only when database/*_tag_types.json
    actually changed (one os.stat burst per image, one full read per change)."""
    global _live_fp, _live_caches
    fp = _tag_caches_fingerprint()
    if _live_caches is None or fp != _live_fp:
        _live_caches = load_tag_caches()
        _live_fp = fp
    return _live_caches

def recategorize_all():
    """Heal gallery + image_history entries from the worker tag caches.
    No-op unless a cache changed since the last pass (stat fingerprint),
    so a job that healed nothing costs two os.stat calls, not a gallery
    scan. Returns (gallery_entries_changed, history_entries_changed)."""
    global _recat_fp
    fp = _tag_caches_fingerprint()
    if fp == _recat_fp:
        return 0, 0
    caches = load_tag_caches()
    changed_g = 0
    with _GALLERY_LOCK:
        gal = _gallery_cached_locked()
        images = gal.get("images", [])
        # tags are fetched a chunk at a time: materialising them for the whole
        # library here is exactly the resident growth this split removes
        for start in range(0, len(images), _TAG_CHUNK):
            chunk = images[start:start + _TAG_CHUNK]
            tagmap = _store().get_tags_many(
                [x.get("id") or x.get("filename") for x in chunk])
            pairs = []
            for img in chunk:
                gid = img.get("id") or img.get("filename")
                tags = tagmap.get(gid) or {}
                if recategorize_tags(tags, img.get("site"), caches):
                    changed_g += 1
                    pairs.append((gid, tags))
            if pairs:
                # one commit per chunk-batch, not per healed entry;
                # crash leaves later chunks unhealed, heal reruns
                _store().set_tags_many(pairs)
    from core.database import DatabaseManager
    changed_h = DatabaseManager.recat_image_history(caches)
    _recat_fp = fp  # cache state fully healed — later passes skip until it changes
    return changed_g, changed_h

def add_to_gallery(site, filename, filepath, tags_list, artists, characters=None,
                   copyrights=None, metadata_tags=None, outfits=None, groups=None,
                   hair=None, eyes=None, rating=None):
    with _GALLERY_LOCK:
        gallery = _gallery_cached_locked()
        # Some old tests/integrations replace the cache dict directly; hydrate
        # the additive indexes without requiring their legacy shape to change.
        if "by_path" not in _gallery_cache or "by_fn_paths" not in _gallery_cache:
            _reindex_gallery_locked(gallery)
        by_path = _gallery_cache.setdefault("by_path", {})
        by_fn_paths = _gallery_cache.setdefault("by_fn_paths", {})
        path_key = gallery_path_key(filepath)
        existing = by_path.get(path_key) if path_key else None
        if existing is None:
            # A pathless legacy placeholder may be adopted only when the name
            # identifies one unambiguous row. Never conflate two known paths.
            candidates = by_fn_paths.get(filename)
            if candidates is None:
                fallback = _gallery_cache.get("by_fn", {}).get(filename)
                candidates = [fallback] if fallback is not None else []
            pathless = [i for i in candidates if not i.get("filepath")]
            if len(pathless) == 1:
                existing = pathless[0]
                if filepath:
                    existing["filepath"] = filepath
                    by_path[path_key] = existing

        if existing is not None:
            fresh = tags_dict_from_lists(tags_list, artists, characters,
                                         copyrights, metadata_tags, outfits,
                                         groups, hair, eyes)
            gid = existing.get("id") or filename
            have = existing.get("tags")
            if have is None:
                have = _store().get_tags(gid)
            if count_tags(fresh) <= count_tags(have):
                # equal-count fresh tags still replace a placeholder
                # (<=1 tag, e.g. scan's artist-folder guess)
                fresh_set = {t for v in fresh.values() for t in v}
                have_set = {t for v in (have or {}).values()
                            for t in (v if isinstance(v, list) else [])} \
                    if isinstance(have, dict) else set()
                if not (count_tags(have) <= 1 and fresh_set
                        and fresh_set != have_set):
                    return
            try:
                recategorize_tags(fresh, normalize_site(site), _live_tag_caches())
            except Exception:
                pass
            existing.pop("tags", None)
            if filepath:
                existing["filepath"] = filepath
            if rating:
                existing["rating"] = rating
            _store().update_entry_with_tags(gid, existing, fresh)
            return

        tags_dict = tags_dict_from_lists(tags_list, artists, characters, copyrights, metadata_tags, outfits, groups, hair, eyes)
        try:
            recategorize_tags(tags_dict, normalize_site(site), _live_tag_caches())
        except Exception:
            pass
        record = {
            "id": gallery_id_for_path(site, filepath, filename),
            "filename": filename,
            "filepath": filepath,
            "site": normalize_site(site),
            "tags": dict(tags_dict),
            "favourite": False,
            "downloaded_at": time.strftime("%Y-%m-%dT%H:%M:%S")
        }
        if rating:
            record["rating"] = rating
        # stored paths are master-relative — resolve or the CWD-based open misses
        dims = probe_image_dims(_probe_resolve(filepath)) if filepath else None
        if dims:
            record["width"], record["height"] = dims
        gallery["images"].insert(0, record)
        _gallery_cache.setdefault("filenames", set()).add(filename)
        _gallery_cache.setdefault("by_fn", {})[filename] = record
        by_fn_paths.setdefault(filename, []).append(record)
        if path_key:
            by_path[path_key] = record
        _store().publish_download(record)
        record.pop("tags", None)


def absorb_duplicate(dup, site, tags_list, artists, characters=None, copyrights=None,
                     metadata_tags=None, outfits=None, groups=None, hair=None, eyes=None):
    """A phash kill deletes the duplicate's file — carry what it carried:
    union its tags into the original's gallery record and append its site
    to the record's `sources` list (viewer shows "N sources", click to expand)."""
    if dup is None or not getattr(dup, "is_duplicate", False) or not getattr(dup, "matched_path", None):
        return False
    try:
        with _GALLERY_LOCK:
            gallery = _gallery_cached_locked()
            target_key = gallery_path_key(dup.matched_path)
            # A row's filename is its filepath's basename — prefilter by name
            # so one phash kill doesn't realpath every row under this lock
            # (that blocked /api/gallery for hundreds of ms per duplicate).
            base = os.path.basename(str(dup.matched_path))
            rec = next((i for i in gallery["images"]
                        if i.get("filename") == base and i.get("filepath")
                        and gallery_path_key(i.get("filepath")) == target_key), None)
            if rec is None:
                candidates = [i for i in gallery["images"] if i.get("filename") == base]
                # Legacy rows without a filepath can only be guessed when the
                # basename is unique. Never absorb tags into an arbitrary twin.
                if len(candidates) == 1:
                    rec = candidates[0]
            if rec is None:
                return False
            gid = rec.get("id") or rec.get("filename")
            changed = False
            fresh = tags_dict_from_lists(tags_list, artists, characters,
                                         copyrights, metadata_tags, outfits,
                                         groups, hair, eyes)
            # union into the STORED tags: rec is a tagless resident copy, and
            # setdefault() on it would build from empty and drop what is stored
            stored = rec.get("tags")
            if stored is None:
                stored = _store().get_tags(gid)
            tags = {b: list(v) for b, v in stored.items()} if isinstance(stored, dict) else {}
            for bucket, vals in fresh.items():
                have = tags.setdefault(bucket, [])
                for v in vals:
                    if v and v not in have:
                        have.append(v)
                        changed = True
            sources = rec.get("sources")
            if not sources:
                first = normalize_site(rec.get("site") or "")
                rec["sources"] = [first] if first else []
                changed = True
                sources = rec["sources"]
            ns = normalize_site(site or "")
            if ns and ns not in sources:
                sources.append(ns)
                changed = True
            if changed:
                # tags go to the store only — drop the copy's stale resident
                # tags so entry_tags can't serve the old set from the snapshot
                rec.pop("tags", None)
                _store().set_tags(gid, tags)
                _store().update_fields(gid, rec)
            return True
    except Exception as e:
        print_redacted(f"[DEDUP] absorb failed for {getattr(dup, 'matched_path', '?')}: {e}")
        return False

# --- container-level metadata helpers (byte injection, never re-encode) ---
def _riff_chunks(data):
    """[(fourcc, start, end)] over a RIFF file; None when truncated."""
    out, i = [], 12
    while i + 8 <= len(data):
        ln = int.from_bytes(data[i + 4:i + 8], "little")
        end = i + 8 + ln + (ln & 1)
        if end > len(data):
            if ln & 1 and end - 1 == len(data):
                end = len(data)  # last chunk's pad byte omitted
            else:
                return None
        out.append((data[i:i + 4], i, end))
        i = end
    if i != len(data):
        return None
    return out


def _gif_subblocks(raw):
    out, k = bytearray(), 0
    while k < len(raw):
        sz = raw[k]
        k += 1
        if sz == 0:
            break
        out += raw[k:k + sz]
        k += sz
    return bytes(out)


def _gif_blocks(data):
    """(gct_end, [(start, end, label)]) or None when the GIF is malformed.
    label is the extension's second byte (0x21 blocks), else 0x2C/0x3B."""
    if not data.startswith(b"GIF8") or len(data) < 14:
        return None
    packed = data[10]
    gct_end = 13 + (3 * (1 << ((packed & 7) + 1)) if packed & 0x80 else 0)
    if gct_end > len(data):
        return None
    blocks, i = [], gct_end
    while i < len(data):
        b = data[i]
        if b == 0x00:  # stray padding some encoders leave between blocks
            i += 1
            continue
        if b == 0x21:
            if i + 2 > len(data):
                return None
            j = i + 2
            while j < len(data):
                sz = data[j]
                j += 1
                if sz == 0:
                    break
                j += sz
            if j > len(data) or data[j - 1] != 0:
                return None
            blocks.append((i, j, data[i + 1]))
            i = j
        elif b == 0x2C:
            if i + 10 > len(data):
                return None
            lp = data[i + 9]  # separator + left/top/w/h = 9 bytes, packed follows
            j = i + 10 + (3 * (1 << ((lp & 7) + 1)) if lp & 0x80 else 0)
            if j + 1 > len(data):
                return None
            j += 1  # LZW minimum code size
            while j < len(data):
                sz = data[j]
                j += 1
                if sz == 0:
                    break
                j += sz
            if j > len(data) or data[j - 1] != 0:
                return None
            blocks.append((i, j, 0x2C))
            i = j
        elif b == 0x3B:
            blocks.append((i, len(data), 0x3B))
            i = len(data)
        else:
            return None
    return gct_end, blocks


def _gif_comment_block(payload):
    out = bytearray(b"\x21\xfe")
    for k in range(0, len(payload), 255):
        chunk = payload[k:k + 255]
        out.append(len(chunk))
        out += chunk
    out.append(0)
    return bytes(out)


def _ebml_elem(eid, payload):
    n = len(payload)
    w = 1
    while w < 8 and n >= (1 << (7 * w)) - 1:
        w += 1
    return eid + (n | (1 << (7 * w))).to_bytes(w, "big") + payload


def _ebml_size(data, j):
    """(payload_start, size|None) for an EBML size vint at j; None when malformed."""
    if j >= len(data):
        return None
    w, mask = 1, 0x80
    while w <= 8 and not data[j] & mask:
        mask >>= 1
        w += 1
    if w > 8 or j + w > len(data):
        return None
    val = int.from_bytes(data[j:j + w], "big") & ((1 << (7 * w)) - 1)
    if val == (1 << (7 * w)) - 1:
        return j + w, None
    return j + w, val


def _ebml_find_rems(data):
    """Read our Tags element. Searched backwards from EOF: we always append it
    last, which sidesteps walking past unknown-size Clusters entirely."""
    k = data.rfind(b"\x12\x54\xc3\x27")
    while k != -1:
        p = _ebml_size(data, k + 4)
        if p and p[1] is not None and p[0] + p[1] <= len(data):
            start, end = p[0], p[0] + p[1]
            i = start
            while i + 2 <= end:
                if data[i:i + 2] == b"\x45\xa3":
                    q = _ebml_size(data, i + 2)
                    if q and q[1] is not None and data[q[0]:q[0] + q[1]] == b"Rems_Dl":
                        j = q[0] + q[1]
                        while j + 2 <= end:
                            if data[j:j + 2] == b"\x44\x87":
                                r = _ebml_size(data, j + 2)
                                if r and r[1] is not None:
                                    text = data[r[0]:r[0] + r[1]]
                                    if text.startswith(b"Rems_Dl\n"):
                                        text = text[8:]
                                    return text.decode("utf-8", "ignore")
                                break
                            j += 1
                i += 1
        k = data.rfind(b"\x12\x54\xc3\x27", 0, k)
    return None


# extensions write_image_metadata can inject into without re-encoding
EMBEDDABLE = (".jxl", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".webm", ".mov", ".avi", ".mkv")


_META_TMP_COUNTER = itertools.count(1)
# striped locks: concurrent metadata writes to the SAME file serialize
# (read-modify-replace would otherwise lose one writer's tags), without
# an unbounded per-path lock dict
_META_LOCKS = [threading.Lock() for _ in range(64)]


def _unique_meta_tmp(filepath):
    """Per-writer metadata temp name. The fixed `filepath + ".meta"`
    let concurrent writers truncate/replace each other's temp file,
    publishing a torn mix of two payloads."""
    return (f"{filepath}.meta.{os.getpid()}.{threading.get_ident()}."
            f"{next(_META_TMP_COUNTER)}")


def _write_mp4_metadata_streaming(filepath, payload):
    """Copy an MP4/MOV dropping any existing `rems` box and appending ours
    at EOF, streaming box payloads in chunks (videos can be gigabytes —
    never hold the file in RAM). Returns False for non-ftyp files.

    Appending at the END matters: inserting before mdat shifts every
    absolute stco/co64 chunk offset and makes the video undecodable
    (readers walk all top-level boxes, so trailing works)."""
    tmp = _unique_meta_tmp(filepath)
    _src, _size, _mode = _meta_source(filepath, None)
    with _src as src, open_no_follow(tmp) as out:
        def copy_n(n):
            while n > 0:
                chunk = src.read(min(n, 1 << 20))
                if not chunk:
                    return False
                out.write(chunk)
                n -= len(chunk)
            return True

        header = src.read(8)
        if len(header) < 8 or header[4:8] != b"ftyp":
            out.close()
            try:
                os.remove(tmp)
            except OSError:
                pass
            return False
        wrote_any = False
        pending = header
        while True:
            hdr = pending
            if len(hdr) < 8:
                out.write(hdr)
                break
            sz = int.from_bytes(hdr[:4], "big")
            typ = hdr[4:8]
            if sz == 1:  # 64-bit largesize follows the header
                ext = src.read(8)
                if len(ext) < 8:
                    if typ != b"rems":
                        out.write(hdr + ext)
                    break
                hdr += ext
                body = int.from_bytes(ext, "big") - len(hdr)
                if body < 0:
                    if typ != b"rems":
                        out.write(hdr)
                        shutil.copyfileobj(src, out, 1 << 20)
                    break
                if typ == b"rems":
                    src.seek(body, os.SEEK_CUR)
                else:
                    out.write(hdr)
                    wrote_any = True
                    if not copy_n(body):
                        break
            elif sz == 0:  # box runs to EOF: no room to append after it
                if typ != b"rems":
                    out.close()
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                    return False
                break
            elif sz < 8:  # malformed size — copy the rest verbatim and stop
                if typ != b"rems":
                    out.write(hdr)
                    wrote_any = True
                    shutil.copyfileobj(src, out, 1 << 20)
                break
            else:
                body = sz - 8
                if typ == b"rems":
                    src.seek(body, os.SEEK_CUR)
                else:
                    out.write(hdr)
                    wrote_any = True
                    if not copy_n(body):
                        break
            pending = src.read(8)
            if not pending:
                break
        if not wrote_any:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return False
        out.write((len(payload) + 8).to_bytes(4, "big") + b"rems" + payload)
    _publish_meta_tmp(tmp, filepath, _mode)
    return True


def _embed_metadata_isolated(filepath, tags_list, artists, site, characters=None,
                             copyrights=None, metadata_tags=None, outfits=None,
                             groups=None, hair=None, eyes=None, *, extra_sites=None):
    """Embed tags via the media-sandbox worker (downloaded bytes are
    decoded by PIL in a child process, not here); in-process fallback."""
    if os.path.splitext(str(filepath))[1].lower() not in EMBEDDABLE:
        return  # no container mechanism: don't spawn a child to no-op
    from core import media_sandbox

    def _s(v):
        return [str(x) for x in (v or [])]

    res = media_sandbox.run_media_python("embed", {
        "filepath": filepath, "tags_list": _s(tags_list), "artists": _s(artists),
        "site": str(site), "characters": _s(characters), "copyrights": _s(copyrights),
        "metadata_tags": _s(metadata_tags), "outfits": _s(outfits),
        "groups": _s(groups), "hair": _s(hair), "eyes": _s(eyes),
        "extra_sites": _s(extra_sites)}, timeout=120)
    if res and res.get("ok"):
        return
    write_image_metadata(filepath, tags_list, artists, site, characters,
                         copyrights, metadata_tags, outfits, groups, hair, eyes,
                         extra_sites=extra_sites)


def _meta_source(filepath, data):
    """(seekable source, size, mode|None) for a streaming embed.

    data is the legacy in-memory form (direct callers/tests); the
    download path passes None and the file is streamed, never read
    whole. mode is the file's permission bits, restored on publish
    (the temp is created 0600 and os.replace used to reset them)."""
    import io
    import stat as _stat
    mode = None
    try:
        st = os.lstat(filepath)
        if _stat.S_ISREG(st.st_mode):
            mode = _stat.S_IMODE(st.st_mode)
    except OSError:
        pass
    if data is not None:
        return io.BytesIO(data), len(data), mode
    src = open(filepath, "rb")
    try:
        size = os.fstat(src.fileno()).st_size
    except OSError:
        src.seek(0, os.SEEK_END)
        size = src.tell()
        src.seek(0)
    return src, size, mode


def _copy_range(src, out, start, end):
    """Stream src[start:end] to out in 1MiB chunks; False if short."""
    src.seek(start)
    remaining = end - start
    while remaining > 0:
        chunk = src.read(min(remaining, 1 << 20))
        if not chunk:
            return False
        out.write(chunk)
        remaining -= len(chunk)
    return True


def _publish_meta_tmp(tmp, filepath, mode):
    """Replace filepath with tmp, preserving permission bits,
    xattrs and timestamps (best effort) — a tag write must not
    reset the file's attrs."""
    try:
        if mode is not None:
            os.chmod(tmp, mode)
        try:
            st = os.stat(filepath)
        except OSError:
            st = None
        if st is not None:
            if hasattr(os, "listxattr"):
                try:
                    names = os.listxattr(filepath)
                except OSError:
                    names = []
                for name in names:
                    try:
                        os.setxattr(tmp, name, os.getxattr(filepath, name))
                    except OSError:
                        pass  # e.g. security.* labels we may not re-apply
            try:
                os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
            except OSError:
                pass
        os.replace(tmp, filepath)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _discard_meta_tmp(tmp):
    try:
        os.remove(tmp)
    except OSError:
        pass


def _embed_jpeg(filepath, data, meta_text):
    # inject a COM segment at byte level — saving through PIL here would
    # recompress the image (3MB originals were shrinking to ~1.4MB).
    # Streaming: only header segments are read; the entropy data is
    # copied in chunks, so RAM is O(segment), not O(file) x copies.
    payload = b"Rems_Dl\n" + meta_text.encode("utf-8")
    src, size, mode = _meta_source(filepath, data)
    with src:
        if src.read(2) != b"\xff\xd8":
            return
        tmp = _unique_meta_tmp(filepath)
        try:
            with open_no_follow(tmp) as out:
                out.write(b"\xff\xd8")
                if len(payload) <= 65531:
                    out.write(b"\xff\xfe" +
                              (len(payload) + 2).to_bytes(2, "big") + payload)
                # copy header segments, dropping stale Rems_Dl COMs
                # (rewrite replaces, never stacks); at SOS or a
                # malformed segment the rest is copied verbatim
                pos = 2
                while pos + 4 <= size:
                    src.seek(pos)
                    head = src.read(4)
                    if len(head) < 4 or head[0] != 0xFF or head[1] == 0xDA:
                        break
                    marker = head[1]
                    if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                        out.write(head[:2])
                        pos += 2
                        continue
                    seglen = int.from_bytes(head[2:4], "big")
                    if seglen < 2 or pos + 2 + seglen > size:
                        break
                    seg = head + src.read(seglen - 2)
                    if not (marker == 0xFE and
                            seg[4:].startswith(b"Rems_Dl\n")):
                        out.write(seg)
                    pos += 2 + seglen
                _copy_range(src, out, pos, size)
            _publish_meta_tmp(tmp, filepath, mode)
        except BaseException:
            _discard_meta_tmp(tmp)
            raise
    if len(payload) > 65531:
        # stale tags were stripped above; an oversize payload must
        # not leave them behind pretending to be current
        raise ValueError('JPEG tag metadata exceeds the COM segment limit')


def _embed_png(filepath, data, meta_text):
    # byte-level chunk insert after IHDR, streaming chunk payloads
    # (IDAT can be most of a multi-MB file — never held in RAM).
    # A truncated tail is copied verbatim; no IHDR (nothing to
    # insert after) leaves the file untouched.
    raw = meta_text.encode("utf-8")
    try:
        ctype = b"tEXt"
        payload = b"Rems_Dl\x00" + meta_text.encode("latin-1")
    except UnicodeEncodeError:
        # PIL PngInfo.add_text semantics: non-latin1 falls back to iTXt
        ctype = b"iTXt"
        payload = b"Rems_Dl\x00\x00\x00\x00\x00" + raw
    src, size, mode = _meta_source(filepath, data)
    with src:
        if src.read(8) != b"\x89PNG\r\n\x1a\n":
            return
        chunk = (len(payload).to_bytes(4, "big") + ctype + payload +
                 (zlib.crc32(ctype + payload) & 0xFFFFFFFF).to_bytes(4, "big"))
        tmp = _unique_meta_tmp(filepath)
        try:
            inserted = False
            pos = 8
            with open_no_follow(tmp) as out:
                out.write(b"\x89PNG\r\n\x1a\n")
                while pos + 12 <= size:
                    src.seek(pos)
                    head = src.read(8)
                    ln = int.from_bytes(head[:4], "big")
                    kind = head[4:8]
                    end = pos + 12 + ln
                    if end > size:
                        # truncated tail: copy it verbatim rather
                        # than publishing a shortened rewrite
                        _copy_range(src, out, pos, size)
                        pos = size
                        break
                    stale = False
                    if kind in (b"tEXt", b"iTXt") and ln >= 8:
                        stale = src.read(8) == b"Rems_Dl\x00"
                    if not stale:
                        if not _copy_range(src, out, pos, end):
                            raise ValueError("short PNG read")
                        if kind == b"IHDR" and not inserted:
                            out.write(chunk)
                            inserted = True
                    pos = end
                if pos < size:
                    _copy_range(src, out, pos, size)
                if not inserted:
                    raise ValueError("PNG without IHDR")
            _publish_meta_tmp(tmp, filepath, mode)
        except BaseException:
            _discard_meta_tmp(tmp)
            raise


def _embed_riff(filepath, data, meta_text, ext):
    # RIFF: append an unknown chunk (spec says readers skip them) and
    # fix the RIFF size field — bitstream untouched. Chunk headers
    # are walked by seeking; payloads stream through in chunks.
    payload = b"Rems_Dl\n" + meta_text.encode("utf-8")
    src, size, mode = _meta_source(filepath, data)
    with src:
        head = src.read(12)
        if len(head) < 12 or head[:4] != b"RIFF":
            return
        form = head[8:12]
        if (ext == 'webp' and form != b"WEBP") or (ext == 'avi' and form != b"AVI "):
            return
        chunks = []
        pos = 12
        while pos + 8 <= size:
            src.seek(pos)
            hdr = src.read(8)
            ln = int.from_bytes(hdr[4:8], "little")
            end = pos + 8 + ln + (ln & 1)
            if end > size:
                if ln & 1 and end - 1 == size:
                    end = size  # last chunk's pad byte omitted
                else:
                    return
            chunks.append((hdr[:4], pos, end))
            pos = end
        if pos != size:
            return
        kept = [(s, e) for kind, s, e in chunks if kind != b"Rems"]
        total = 12 + sum(e - s for s, e in kept) + 8 + len(payload) + \
            (len(payload) & 1)
        tmp = _unique_meta_tmp(filepath)
        try:
            with open_no_follow(tmp) as out:
                out.write(head[:4] + (total - 8).to_bytes(4, "little") + form)
                for s, e in kept:
                    if not _copy_range(src, out, s, e):
                        raise ValueError("short RIFF read")
                out.write(b"Rems" + len(payload).to_bytes(4, "little") + payload)
                if len(payload) & 1:
                    out.write(b"\x00")
            _publish_meta_tmp(tmp, filepath, mode)
        except BaseException:
            _discard_meta_tmp(tmp)
            raise


def _gif_block_ranges(src, size):
    """(gct_end, [(start, end, label, stale_rems)]) or None when
    malformed — the streaming twin of _gif_blocks: sub-block payloads
    are seeked over, only headers and comment prefixes are read."""
    src.seek(0)
    head = src.read(13)
    if size < 14 or len(head) < 13 or not head.startswith(b"GIF8"):
        return None
    packed = head[10]
    gct_end = 13 + (3 * (1 << ((packed & 7) + 1)) if packed & 0x80 else 0)
    if gct_end > size:
        return None

    def subblocks_end(j):
        """End offset past a sub-block chain starting at j, or None."""
        while j < size:
            src.seek(j)
            sz = src.read(1)
            if not sz:
                return None
            j += 1
            if sz[0] == 0:
                return j
            j += sz[0]
        return None

    blocks, i = [], gct_end
    while i < size:
        src.seek(i)
        b = src.read(1)[0]
        if b == 0x00:  # stray padding some encoders leave between blocks
            i += 1
            continue
        if b == 0x21:
            if i + 2 > size:
                return None
            src.seek(i + 1)
            label = src.read(1)[0]
            j = subblocks_end(i + 2)
            if j is None or j > size:
                return None
            stale = False
            if label == 0xFE:
                # only the payload prefix decides staleness
                prefix = bytearray()
                k = i + 2
                while len(prefix) < 8 and k < j:
                    src.seek(k)
                    sz = src.read(1)[0]
                    if sz == 0:
                        break
                    prefix += src.read(min(sz, 8 - len(prefix)))
                    k += 1 + sz
                stale = bytes(prefix).startswith(b"Rems_Dl\n")
            blocks.append((i, j, label, stale))
            i = j
        elif b == 0x2C:
            if i + 10 > size:
                return None
            src.seek(i + 9)
            lp = src.read(1)[0]
            j = i + 10 + (3 * (1 << ((lp & 7) + 1)) if lp & 0x80 else 0)
            if j + 1 > size:
                return None
            j = subblocks_end(j + 1)  # + LZW minimum code size byte
            if j is None or j > size:
                return None
            blocks.append((i, j, 0x2C, False))
            i = j
        elif b == 0x3B:
            blocks.append((i, size, 0x3B, False))
            i = size
        else:
            return None
    return gct_end, blocks


def _embed_gif(filepath, data, meta_text):
    # Comment Extension after the color table — decoders skip comments.
    # Blocks stream through; image sub-block data is never held whole.
    payload = b"Rems_Dl\n" + meta_text.encode("utf-8")
    src, size, mode = _meta_source(filepath, data)
    with src:
        parsed = _gif_block_ranges(src, size)
        if not parsed:
            return
        gct_end, blocks = parsed
        tmp = _unique_meta_tmp(filepath)
        try:
            with open_no_follow(tmp) as out:
                if not _copy_range(src, out, 0, gct_end):
                    raise ValueError("short GIF read")
                out.write(_gif_comment_block(payload))
                for s, e, _label, stale in blocks:
                    if stale:
                        continue  # drop a stale comment from a previous write
                    if not _copy_range(src, out, s, e):
                        raise ValueError("short GIF read")
            _publish_meta_tmp(tmp, filepath, mode)
        except BaseException:
            _discard_meta_tmp(tmp)
            raise


def _embed_mkv(filepath, data, meta_text):
    # standard Matroska <Tags> appended at the end of the Segment and
    # the Segment size patched — nothing before it shifts. The body
    # streams through in chunks (webm/mkv can be gigabytes).
    payload = b"Rems_Dl\n" + meta_text.encode("utf-8")
    src, size, mode = _meta_source(filepath, data)
    with src:
        head = src.read(64)
        if head[:4] != b"\x1a\x45\xdf\xa3":
            return
        hdr = _ebml_size(head, 4)
        if not hdr or hdr[1] is None:
            return
        seg = hdr[0] + hdr[1]
        if seg + 12 > len(head) or head[seg:seg + 4] != b"\x18\x53\x80\x67":
            return
        sp = _ebml_size(head, seg + 4)
        if not sp:
            return
        pstart, psize = sp
        simple = _ebml_elem(b"\x67\xc8",
                            _ebml_elem(b"\x45\xa3", b"Rems_Dl") +
                            _ebml_elem(b"\x44\x87", payload))
        tags = _ebml_elem(b"\x12\x54\xc3\x27", _ebml_elem(b"\x73\x73", simple))
        if psize is not None and pstart + psize > size:
            return
        tmp = _unique_meta_tmp(filepath)
        try:
            with open_no_follow(tmp) as out:
                if psize is None:
                    # unknown-size Segment = runs to EOF
                    if not _copy_range(src, out, 0, size):
                        raise ValueError("short MKV read")
                    out.write(tags)
                else:
                    seg_end = pstart + psize
                    new_size = psize + len(tags)
                    vw = pstart - (seg + 4)
                    w = vw
                    while w < 8 and new_size >= (1 << (7 * w)) - 1:
                        w += 1
                    if w == vw:
                        if not _copy_range(src, out, 0, seg_end):
                            raise ValueError("short MKV read")
                        out.write(tags)
                        if not _copy_range(src, out, seg_end, size):
                            raise ValueError("short MKV read")
                        out.seek(seg + 4)
                        out.write((new_size | (1 << (7 * vw))).to_bytes(vw, "big"))
                    else:
                        # ponytail: widening the Segment vint shifts every
                        # SeekHead/Cues offset — only reachable within bytes
                        # of a vint boundary, i.e. never for real gallery files
                        if not _copy_range(src, out, 0, seg + 4):
                            raise ValueError("short MKV read")
                        out.write((new_size | (1 << (7 * w))).to_bytes(w, "big"))
                        if not _copy_range(src, out, pstart, seg_end):
                            raise ValueError("short MKV read")
                        out.write(tags)
                        if not _copy_range(src, out, seg_end, size):
                            raise ValueError("short MKV read")
            _publish_meta_tmp(tmp, filepath, mode)
        except BaseException:
            _discard_meta_tmp(tmp)
            raise


def write_image_metadata(filepath, tags_list, artists, site, characters=None,
                         copyrights=None, metadata_tags=None, outfits=None,
                         groups=None, hair=None, eyes=None, *,
                         extra_sites=None, raw_metadata=None):
    lock = _META_LOCKS[hash(os.path.abspath(str(filepath))) % len(_META_LOCKS)]
    with lock:
        _write_image_metadata_locked(
            filepath, tags_list, artists, site, characters, copyrights,
            metadata_tags, outfits, groups, hair, eyes,
            extra_sites=extra_sites, raw_metadata=raw_metadata)


def _write_image_metadata_locked(filepath, tags_list, artists, site, characters=None,
                         copyrights=None, metadata_tags=None, outfits=None,
                         groups=None, hair=None, eyes=None, *,
                         extra_sites=None, raw_metadata=None):
    ext = filepath.rsplit('.', 1)[-1].lower() if '.' in filepath else ''
    tags_dict = tags_dict_from_lists(tags_list, artists, characters, copyrights, metadata_tags, outfits, groups, hair, eyes)
    # one `site:` line per name: primary (download site) first, then extras
    # the post itself tagged (crosspost sources) — parse order must match
    sites = [str(s).strip() for s in [site] + list(extra_sites or []) if s and str(s).strip()]
    meta_lines = [f"site:{s}" for s in dict.fromkeys(sites)]
    for cat in TAG_CATEGORIES:
        for t in tags_dict.get(cat, []):
            meta_lines.append(f"{cat}:{t}")
    meta_text = raw_metadata if raw_metadata is not None else "\n".join(meta_lines)

    try:
        if ext == 'jxl':
            from core.jxl.metadata import write_text
            write_text(filepath, meta_text)
            return
        if ext in ('mp4', 'mov'):
            # streaming path: never load a whole video into RAM
            _write_mp4_metadata_streaming(
                filepath, b"Rems_Dl\n" + meta_text.encode("utf-8"))
            return
        # streaming embeds: data=None streams from disk in chunks;
        # the whole file is never read into RAM here
        if ext in ('jpg', 'jpeg'):
            _embed_jpeg(filepath, None, meta_text)
        elif ext == 'png':
            _embed_png(filepath, None, meta_text)
        elif ext in ('webp', 'avi'):
            _embed_riff(filepath, None, meta_text, ext)
        elif ext == 'gif':
            _embed_gif(filepath, None, meta_text)
        elif ext in ('mkv', 'webm'):
            _embed_mkv(filepath, None, meta_text)
        # bmp/tiff/etc: no container mechanism to hang metadata on —
        # skipped without reading the file at all
    except Exception as e:
        # unique per-writer tmp names: never unlink a fixed ".meta"
        # here — that could be another writer's in-flight temp
        print_redacted(f"Metadata write error on {filepath}: {e}")

def read_image_metadata(filepath):
    """Read back what write_image_metadata embedded: JPEG COM, PNG tEXt|iTXt,
    WebP/AVI RIFF `Rems` chunk, GIF comment, MP4/MOV `rems` box, MKV/WebM Tags,
    and the JPEG XL Rems application box.

    Returns the raw "site:...\ncat:tag" text, or None when the file carries
    no Rems_Dl block (or is an unsupported format)."""
    if str(filepath).lower().endswith('.jxl'):
        try:
            from core.jxl.metadata import read_record
            return (read_record(filepath) or {}).get('text')
        except (OSError, ValueError):
            return None
    try:
        with open(filepath, "rb") as f:
            data = f.read()
    except OSError:
        return None
    try:
        if data[:2] == b"\xff\xd8":
            i = 2
            while i + 4 <= len(data):
                if data[i] != 0xFF:
                    break
                marker = data[i + 1]
                if marker in (0xD8, 0xD9):
                    i += 2
                    continue
                seglen = int.from_bytes(data[i + 2:i + 4], "big")
                if seglen < 2:
                    break
                if marker == 0xFE:
                    payload = data[i + 4:i + 2 + seglen]
                    if payload.startswith(b"Rems_Dl\n"):
                        return payload[8:].decode("utf-8", "ignore")
                if marker == 0xDA:  # SOS — entropy data, no segments after
                    break
                i += 2 + seglen
            return None
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            i = 8
            while i + 12 <= len(data):
                ln = int.from_bytes(data[i:i + 4], "big")
                kind = data[i + 4:i + 8]
                body = data[i + 8:i + 8 + ln]
                if kind == b"tEXt" and body.startswith(b"Rems_Dl\x00"):
                    return body[8:].decode("latin-1", "ignore")
                if kind == b"iTXt" and body.startswith(b"Rems_Dl\x00"):
                    # keyword\0 flag method lang tkey \0 text — exactly the
                    # shape write_image_metadata emits (flag/method/lang/tkey empty)
                    parts = body[8:].split(b"\x00", 4)
                    if len(parts) == 5:
                        return parts[4].decode("utf-8", "ignore")
                if kind == b"IEND":
                    break
                i += 12 + ln
            return None
        if data[:4] == b"RIFF" and data[8:12] in (b"WEBP", b"AVI "):
            for kind, s, _e in _riff_chunks(data) or []:
                if kind == b"Rems":
                    ln = int.from_bytes(data[s + 4:s + 8], "little")
                    body = data[s + 8:s + 8 + ln]
                    if body.startswith(b"Rems_Dl\n"):
                        return body[8:].decode("utf-8", "ignore")
            return None
        if data[:4] == b"GIF8":
            parsed = _gif_blocks(data)
            if parsed:
                for s, e, label in parsed[1]:
                    if label == 0xFE:
                        body = _gif_subblocks(data[s + 2:e - 1])
                        if body.startswith(b"Rems_Dl\n"):
                            return body[8:].decode("utf-8", "ignore")
            return None
        if data[4:8] == b"ftyp":
            i, n = 0, len(data)
            while i + 8 <= n:
                sz = int.from_bytes(data[i:i + 4], "big")
                typ = data[i + 4:i + 8]
                if sz == 1:
                    if i + 16 > n:
                        break
                    sz = int.from_bytes(data[i + 8:i + 16], "big")
                if sz == 0 or i + sz > n:
                    break
                if typ == b"rems" and data[i + 8:i + 16] == b"Rems_Dl\n":
                    return data[i + 16:i + sz].decode("utf-8", "ignore")
                i += sz
            return None
        if data[:4] == b"\x1a\x45\xdf\xa3":
            return _ebml_find_rems(data)
    except Exception as e:
        print_redacted(f"Metadata read error on {filepath}: {e}")
    return None


def read_image_metadata_bounded(filepath, window=131072):
    """Quick-lookup variant of read_image_metadata: reads only the bytes where
    our metadata lives instead of the whole file — JPEG COM / PNG tEXt / GIF
    comment are injected near the head, RIFF `Rems` / MP4 `rems` / MKV Tags
    are appended at the tail, and JXL already streams. Returns the meta text
    or None. A file whose metadata falls outside the window reads as None
    (the caller keeps whatever the stored row says) — never a wrong parse."""
    try:
        if str(filepath).lower().endswith('.jxl'):
            from core.jxl.metadata import read_record
            return (read_record(filepath) or {}).get('text')
        size = os.path.getsize(filepath)
        with open(filepath, "rb") as f:
            head = f.read(min(size, window))
            if head[:2] == b"\xff\xd8":
                i, n = 2, len(head)
                while i + 4 <= n:
                    if head[i] != 0xFF:
                        break
                    marker = head[i + 1]
                    if marker in (0xD8, 0xD9):
                        i += 2
                        continue
                    seglen = int.from_bytes(head[i + 2:i + 4], "big")
                    if seglen < 2:
                        break
                    if marker == 0xFE:
                        payload = head[i + 4:i + 2 + seglen]
                        if payload.startswith(b"Rems_Dl\n"):
                            return payload[8:].decode("utf-8", "ignore")
                    if marker == 0xDA:  # SOS — entropy data, no segments after
                        break
                    i += 2 + seglen
                return None
            if head[:8] == b"\x89PNG\r\n\x1a\n":
                i = 8
                while i + 12 <= len(head):
                    ln = int.from_bytes(head[i:i + 4], "big")
                    kind = head[i + 4:i + 8]
                    if i + 8 + ln > len(head):
                        return None  # chunk straddles window: no partial parse
                    body = head[i + 8:i + 8 + ln]
                    if kind == b"tEXt" and body.startswith(b"Rems_Dl\x00"):
                        return body[8:].decode("latin-1", "ignore")
                    if kind == b"iTXt" and body.startswith(b"Rems_Dl\x00"):
                        parts = body[8:].split(b"\x00", 4)
                        if len(parts) == 5:
                            return parts[4].decode("utf-8", "ignore")
                    if kind == b"IEND":
                        break
                    i += 12 + ln
                return None
            if head[:4] == b"GIF8":
                parsed = _gif_blocks(head)
                if parsed:
                    for s, e, label in parsed[1]:
                        if label == 0xFE:
                            body = _gif_subblocks(head[s + 2:e - 1])
                            if body.startswith(b"Rems_Dl\n"):
                                return body[8:].decode("utf-8", "ignore")
                return None
            if head[:4] == b"RIFF" or head[4:8] == b"ftyp" or head[:4] == b"\x1a\x45\xdf\xa3":
                f.seek(max(0, size - window))
                tail = f.read()
            else:
                return None
    except OSError:
        return None
    if head[:4] == b"RIFF" and head[8:12] in (b"WEBP", b"AVI "):
        k = tail.rfind(b"Rems")
        while k != -1:
            ln = int.from_bytes(tail[k + 4:k + 8], "little")
            body = tail[k + 8:k + 8 + ln]
            if body.startswith(b"Rems_Dl\n") and 0 < ln <= len(tail) - 8:
                return body[8:].decode("utf-8", "ignore")
            k = tail.rfind(b"Rems", 0, k)
        return None
    if head[4:8] == b"ftyp":
        k = tail.rfind(b"rems")
        while k != -1:
            start = k - 4
            if start >= 0:
                sz = int.from_bytes(tail[start:k], "big")
                if sz >= 16 and start + sz <= len(tail) and tail[k + 4:k + 12] == b"Rems_Dl\n":
                    return tail[k + 12:start + sz].decode("utf-8", "ignore")
            k = tail.rfind(b"rems", 0, k)
        return None
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return _ebml_find_rems(tail)
    return None


def parse_meta(text):
    tags = {cat: [] for cat in TAG_CATEGORIES}
    sites = []
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        key, val = key.strip().lower(), val.strip()
        if not val:
            continue
        if key == "site":
            if val not in sites:
                sites.append(val)
        elif key in tags and val not in tags[key]:
            tags[key].append(val)
    return sites, tags

# --- HISTORY SYSTEM ---
def _history_journal(site_root):
    from core.gallery_store import HistoryJournal
    return HistoryJournal(os.path.join(site_root, "download_history.json"))


def load_history(site_root):
    with HISTORY_LOCK:
        return _history_journal(site_root).load()

def save_history(site_root, history_set):
    safe_ensure_dir(site_root)
    hist_path = os.path.join(site_root, "download_history.json")
    with HISTORY_LOCK:
        try:
            # Snapshot INSIDE the lock: snapshotting before it let an
            # older payload win the lock after a newer save and
            # overwrite it. History is append-only, so union with what
            # is on disk too — two worker instances each hold their own
            # set, and the staler one's save must not erase entries the
            # other already persisted.
            payload = history_set.copy()  # atomic C-level clone
            payload.update(_history_journal(site_root).load())
            # unique tmp: a fixed name let concurrent savers truncate
            # each other's payload mid-write
            tmp = f"{hist_path}.{os.getpid()}.{threading.get_ident()}.tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(sorted(payload), f)
                os.replace(tmp, hist_path)
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        except Exception as e: print_redacted(f"Error saving history: {e}")


# --- PERSISTENT IMAGE DEDUP (SQLite-backed, cross-session) ---
# ponytail: one helper here, not a copy in every worker — all download paths
# route through _async_download_file (plus 5 custom paths that import this).
_DEDUP_SKIP_EXTS = {'.mp4', '.webm', '.mov', '.avi', '.mkv', '.zip'}

def check_duplicate(filepath, site, post_id=None, source_md5=None, generated_hashes=None):
    """Hash `filepath` and check it against everything downloaded so far.

    Returns a DedupResult, or None when dedup doesn't apply (disabled in settings,
    non-image file, unreadable file, or store unavailable) — the caller keeps the file. """
    try:
        from core.database import get_settings
        if not get_settings().get("dedup_enabled", True):
            return None
    except Exception:
        pass

    ext = os.path.splitext(str(filepath))[1].lower()
    if ext in _DEDUP_SKIP_EXTS:
        return None
    try:
        from core.dedup_store import get_store
        pid = str(post_id) if post_id is not None else None
        # the API-provided hash claimed at enqueue is authoritative (it's what
        # the site itself calls the image); the md5 passed in by the download
        # path is the fallback for sites whose API has no hash field
        claimed = get_store().claimed_source_md5(str(filepath))
        if claimed:
            source_md5 = claimed
        return get_store().check_and_add(str(filepath), site=site, post_id=pid,
                                          source_md5=source_md5,
                                          generated_hashes=generated_hashes)
    except Exception as e:
        print_redacted(f"[DEDUP] check skipped for {filepath}: {e}")
        return None


# ==========================================
# === OOP ASYNCIO ENGINE ===
# ==========================================

# --- ISP egress rate limit (Settings → req_rate_limit, default 4 req/s) ---
# One budget for the whole process: every aiohttp request (page scans, tag
# fan-out, downloads) passes through the trace hook in _create_session, and
# sync curl_cffi paths call pace_wait(). ponytail: r/s cap only — streaming
# connections aren't counted, just request starts.
_pace_lock = threading.Lock()
_pace_next = 0.0


def _rate_interval():
    # Fail safe to the default 4 req/s: junk, non-finite (nan/inf),
    # zero or negative must never disable pacing (interval 0). An
    # explicit positive user setting is honored exactly; there is
    # no unlimited setting (Settings UI floor is positive).
    try:
        rps = float(os.environ.get("REQ_RATE_LIMIT", "4"))
    except (TypeError, ValueError):
        return 0.25
    if not (rps > 0) or rps == float("inf"):
        return 0.25
    return 1.0 / rps


def _pace_slot():
    """Reserve the next request-start slot; returns seconds to wait for it."""
    global _pace_next
    interval = _rate_interval()
    if interval <= 0:
        return 0.0
    with _pace_lock:
        now = time.monotonic()
        slot = max(now, _pace_next)
        _pace_next = slot + interval
        return slot - now


def pace_wait():
    """Sync pacing (curl_cffi/requests threads) — same budget as pace_requests."""
    delay = _pace_slot()
    if delay > 0:
        time.sleep(delay)


async def pace_requests():
    delay = _pace_slot()
    if delay > 0:
        await asyncio.sleep(delay)


async def _pace_on_request_start(_session, _ctx, _params):
    await pace_requests()


def pace_session(session):
    """Wrap session.request once so sync callers (requests / curl_cffi) join
    the global ISP pace — every verb funnels through request().

    The wrapper also serializes request initiation per session: sync
    sessions are shared across the 4 download threads plus the scraper
    (anime/zerochan/pixiv/e-shuushuu), and requests/curl_cffi sessions
    are not thread-safe — concurrent calls race the cookie jar and
    header state, and a login POST mutating cookies mid-flight could
    corrupt both. Streaming bodies still read concurrently (each
    response owns its connection); only initiation is serialized."""
    if getattr(session, "_isp_paced", False):
        return session
    raw_request = session.request
    lock = threading.RLock()  # login paths may hold it across post()

    def request(*args, **kwargs):
        pace_wait()
        with lock:
            return raw_request(*args, **kwargs)

    session.request = request
    session._isp_paced = True
    session._rems_request_lock = lock
    return session


def _write_prefetched(path, data):
    """Write worker-supplied bytes to the .part file (no transfer);
    returns the (md5, sha1, sha256) hashers fed with the same bytes,
    computed here in the writer thread, not on the event loop."""
    if len(data) > MAX_DOWNLOAD_BYTES:
        raise RuntimeError(f"download exceeds {MAX_DOWNLOAD_BYTES} bytes")
    digests = (hashlib.md5(), hashlib.sha1(), hashlib.sha256())
    with open_no_follow(path) as f:
        f.write(data)
    for digest in digests:
        digest.update(data)
    return digests


def _write_and_hash(f, data, digests):
    """Writer-thread unit: append one coalesced buffer and feed the
    incremental hashes. Hashing on the event loop stalled every
    other download task per chunk (triple hash ~200MiB/s aggregate);
    in the writer thread it overlaps the other workers' transfers.
    Write first: a failed write must not advance the hashes past
    what is on disk (resume re-seeds from the .part anyway)."""
    f.write(data)
    for digest in digests:
        digest.update(data)


def _part_sidecar(part_path):
    return part_path + ".src"


def _part_identity(url):
    # hash, never the raw URL: signed URLs carry tokens that must not
    # be parked on disk next to the download
    return hashlib.sha256(str(url).encode("utf-8", "surrogateescape")).hexdigest()


def _write_part_sidecar(part_path, url, etag=None, last_modified=None):
    """Record which source a .part belongs to, atomically."""
    payload = {"u": _part_identity(url)}
    if etag:
        payload["etag"] = str(etag)
    if last_modified:
        payload["lm"] = str(last_modified)
    tmp = (f"{_part_sidecar(part_path)}.{os.getpid()}."
           f"{threading.get_ident()}.tmp")
    try:
        with open_no_follow(tmp) as f:
            f.write(json.dumps(payload).encode("utf-8"))
        os.replace(tmp, _part_sidecar(part_path))
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _read_part_sidecar(part_path, url):
    """Sidecar dict when the held .part provably belongs to `url`,
    else None — foreign/stale/legacy bytes are never resumed by size
    alone (a different file at the same path spliced silently)."""
    try:
        with open(_part_sidecar(part_path), "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("u") != _part_identity(url):
        return None
    return data


def _discard_part(part_path):
    for path in (part_path, _part_sidecar(part_path)):
        try:
            os.remove(path)
        except OSError:
            pass


def _seed_hash_state(path, digests):
    """Resume support: feed the bytes already on disk into every hasher."""
    with open(path, 'rb') as pf:
        for blk in iter(lambda: pf.read(65536), b""):
            for digest in digests:
                digest.update(blk)


class _ResumeMismatch(RuntimeError):
    """The reply body cannot be spliced onto the held .part bytes."""


def _download_expectation(base, status, headers, file_size=0):
    """(resumed, total_expected) for one download reply, or raise
    _ResumeMismatch when the body is unusable.

    A 206 body is a slice, never a whole file: it may only be appended
    when Content-Range starts exactly at the bytes held (`base`), its
    end/total agree with Content-Length and the enqueue-time size, and
    the slice length matches the range. Anything else — wrong offset,
    missing/garbled Content-Range, totals that contradict each other —
    means the file changed or the server ignored/mangled the Range;
    writing that slice as the whole file (or appending it) silently
    corrupts it, and only md5-named booru files have a later hash
    check. The caller discards the .part and retries from byte 0.
    A 200 reply is a whole file regardless of the Range sent."""
    def _int_header(name):
        try:
            return int(headers.get(name, 0) or 0)
        except (TypeError, ValueError):
            return 0

    clen = _int_header('Content-Length')
    if status != 206:
        return False, clen or file_size
    cr = re.match(r"bytes (\d+)-(\d+)/(\d+|\*)\s*$",
                  headers.get("Content-Range", "") or "")
    if not cr:
        raise _ResumeMismatch("206 without a usable Content-Range")
    start, end = int(cr.group(1)), int(cr.group(2))
    total = 0 if cr.group(3) == "*" else int(cr.group(3))
    if start != base or end < start:
        raise _ResumeMismatch(
            f"206 starts at {start}, held {base} bytes")
    if total and (end >= total or (file_size and total != file_size)):
        raise _ResumeMismatch(
            f"Content-Range total {total} contradicts size {file_size}")
    if clen and clen != end - start + 1:
        raise _ResumeMismatch(
            f"Content-Length {clen} contradicts range {start}-{end}")
    if file_size and end + 1 > file_size:
        raise _ResumeMismatch(
            f"range ends at {end}, enqueue size {file_size}")
    # expectation: the range total when known, else the enqueue size,
    # else slice end + 1. A subrange ending before EOF then reads as
    # incomplete and the retry resumes from the new base.
    return True, total or file_size or (end + 1)


_INSTANCE_LOCK_INIT = threading.Lock()


def _instance_lock(obj, name):
    """Per-instance lock, created lazily under a global guard — some
    callers/tests build BaseDownloader via __new__ without __init__."""
    lock = obj.__dict__.get(name)
    if lock is None:
        with _INSTANCE_LOCK_INIT:
            lock = obj.__dict__.setdefault(name, threading.Lock())
    return lock


class BaseDownloader:
    def __init__(self, name, site_folder, amount, net_config):
        self.name = name
        self.site_folder = site_folder
        # negative/junk amount -> default, never 0 (= unlimited)
        self.amount = clamp_limit(amount, 50)
        self.net_config = clamp_net_config(
            net_config if isinstance(net_config, dict) else {})

        self.stop_event = threading.Event()
        # ponytail: replace, not append — stale events from dead runs must never let
        # one STOP press kill a freshly started worker. One live worker per name.
        STOP_EVENTS[name] = [self.stop_event]

        self.anti_ban_pause = float(net_config.get("anti_ban_pause", 3.0))
        self.dl_retries = int(net_config.get("download_retries", 3))

        safe_folder = folder_component(site_folder, fallback=self.name)
        self.site_root = os.path.join(MASTER_FOLDER, safe_folder)
        os.makedirs(self.site_root, exist_ok=True)
        self.dl_history = load_history(self.site_root)

        self.session = None  # created lazily in _create_session
        self.proxy = None  # set by _create_session
        self.downloaded_count = 0
        self.failed_count = 0
        self.duplicate_count = 0
        self.skipped_count = 0
        self.download_queue = None
        self.is_scanning = False
        self.enqueued_count = 0
        self.queued_items = set()
        self._history_dirty = 0
        self._history_pending = []
        # _remember_filename runs on up to 4 download threads plus the
        # event loop (pixiv ugoira): the add/increment/flush/reset
        # sequence must be one critical section or increments are lost
        # and a reset wipes a concurrent increment
        self._history_lock = threading.Lock()
        self._claims_lock = threading.Lock()
        # live progress: filepath -> fraction of the current file downloaded
        self._inflight = {}
        self._last_progress_emit = 0.0
        # filepaths this worker currently holds an in-flight source-md5 claim
        # for (see _claim_source_md5 / _release_source_claims)
        self._src_claims = set()

    def _progress_pct(self):
        # same target math as the [SUCCESS] log line, plus fractional units
        # for files still streaming — the bar moves while bytes arrive
        if self.is_scanning and self.amount > 0:
            target = max(self.amount, self.enqueued_count)
        else:
            target = max(self.enqueued_count, self.downloaded_count)
        if target <= 0:
            return 0.0
        inflight = sum(self._inflight.values())
        return min(100.0, (self.downloaded_count + inflight) / target * 100)

    def _emit_progress(self):
        pct = self._progress_pct()
        if pct > 0:
            socketio_emit("dl_progress", {"worker": self.name, "pct": round(pct, 1)})

    def check_amount_warning(self, total_found, noun="images"):
        """Helper to warn the user if they requested more items than were retrieved."""
        if total_found > 0:
            self.log(f"Total valid items found: {total_found}")
            if self.amount > 0 and total_found < self.amount:
                extra = f" ({self.failed_count} failed)" if self.failed_count else ""
                self.log(f"⚠️ Notice: You requested {self.amount} {noun}, but only "
                         f"{total_found} were downloaded{extra}. The site may have blocked "
                         f"further pages, or downloads failed.")

    def finish_summary(self, collected, *, enqueued=False, completing=False):
        """The scan-end summary every worker used to hand-roll.

        Default: 'No new images' when nothing was collected, else the
        amount warning. enqueued=True logs the Enqueued line instead
        (silent on zero); completing=True is e-shuushuu's variant
        ('No new images' on zero, 'Enqueued N items. Completing...')."""
        if completing:
            if collected == 0:
                self.log("No new images to download.")
            else:
                self.log(f"Enqueued {collected} items. Completing downloads...")
        elif enqueued:
            if collected:
                self.log(f"Enqueued {collected} item{'s' if collected != 1 else ''}.")
        elif collected == 0:
            self.log("No new images to download.")
        else:
            self.check_amount_warning(collected)

    @property
    def _session(self) -> aiohttp.ClientSession:
        if self.session is None:
            raise RuntimeError("download session not initialized")
        return self.session

    def _verify_tls(self):
        # net_config normally carries a real bool from SettingsManager, but
        # a stray string must not hit bool(): bool("false") is True, and a
        # junk spelling must fall back to verifying, never to unverified.
        from core.database import parse_bool
        return parse_bool(self.net_config.get("verify_tls", True), True)

    # --- aiohttp session factory (override in subclasses for curl_cffi etc.) ---
    async def _create_session(self):
        """Create and return an aiohttp.ClientSession with proxy and headers."""
        timeout = aiohttp.ClientTimeout(total=30, connect=10)
        headers = {
            "User-Agent": "Rems_Dl/6.0 (by RemLover on GitHub)",
            "Accept": "application/json",
        }
        proxy = None
        if self.net_config.get("use_proxy"):
            proxy = self.net_config.get("proxy_url")
        if not proxy:
            proxy = os.environ.get("https_proxy") or os.environ.get("http_proxy") or os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")

        connector = aiohttp.TCPConnector(
            ssl=self._verify_tls(),
            # tag fan-out runs up to 32 wide (gelbooru); a 10-connection
            # pool silently serialized it. Request starts stay paced by
            # the trace hook, so a wider pool only overlaps waiting.
            limit=32,
            limit_per_host=16,
        )
        trace = aiohttp.TraceConfig()
        trace.on_request_start.append(_pace_on_request_start)
        session = aiohttp.ClientSession(
            connector=connector,
            timeout=timeout,
            headers=headers,
            proxy=proxy,
            trace_configs=[trace],
            json_serialize=_fast_dumps,
        )
        self.proxy = proxy
        return session

    def log(self, msg): log_msg(self.name, msg)

    async def _sleep_or_stop(self, seconds):
        """Sleep up to `seconds`, returning immediately on Stop. Polls the
        event so a 300s rate-limit wait never delays Stop by minutes."""
        deadline = time.monotonic() + max(0.0, float(seconds))
        while not self.stop_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            await asyncio.sleep(min(0.25, remaining))

    def _remember_filename(self, filename):
        # park the name in dl_history so the next run's enqueue/download skips
        # it — phash kills used to leave no trace, so the same file was fetched
        # again just to be hash-killed again. batched like successes (rewriting
        # the whole history file per hit is O(history) each time)
        with _instance_lock(self, '_history_lock'):
            self.dl_history.add(filename)
            self.__dict__.setdefault('_history_pending', []).append(filename)
            self._history_dirty += 1
            flush = self._history_dirty >= 10
            pending = []
            if flush:
                # reset BEFORE saving, under the lock: increments that
                # land during the save count toward the next batch
                # instead of being wiped by a post-save reset
                self._history_dirty = 0
                pending, self._history_pending = \
                    self.__dict__.get('_history_pending', []), []
        if flush:
            self._append_history(pending)

    def _append_history(self, pending):
        # append-only journal: O(batch), not a whole-history rewrite.
        # Flushed, not fsynced — a crash loses at most this batch of
        # names (files untouched; dedup/rescan still see them).
        try:
            journal = _history_journal(self.site_root)
            journal.append(pending)
            journal.maybe_compact(extra_names=self.dl_history)
        except Exception as e:
            print_redacted(f"Error saving history: {e}")

    def _flush_history(self):
        with _instance_lock(self, '_history_lock'):
            dirty, self._history_dirty = self._history_dirty, 0
            pending, self._history_pending = \
                self.__dict__.get('_history_pending', []), []
        if dirty:
            self._append_history(pending)

    def _claim_source_md5(self, filepath, source_md5, tags_list=None, artists=None,
                          characters=None, copyrights=None, metadata_tags=None,
                          outfits=None, groups=None, hair=None, eyes=None) -> bool:
        """False -> this exact source is already stored or reserved in-flight:
        skip enqueueing. Missing/invalid hash or dedup off -> True (existing
        behavior, no reservation). One atomic lookup+claim under the store lock.

        A stored match reuses absorb_duplicate: the duplicate was never
        downloaded, but its tags/site still enrich the surviving record. """
        try:
            from core.dedup_store import get_store, normalize_any_source_hash
            src = normalize_any_source_hash(source_md5)
        except Exception:
            return True
        if not src:
            return True
        algo, digest = src
        try:
            from core.database import get_settings
            if not get_settings().get("dedup_enabled", True):
                return True
            claimed, match = get_store().claim_source_md5(digest, filepath)
        except Exception as e:
            print_redacted(f"[DEDUP] source claim skipped for {filepath}: {e}")
            return True
        if not claimed:
            if match is not None:
                # gallery-sources behavior: the skipped site's hash is kept on
                # the surviving record, so future listings from either site
                # dedupe pre-download
                try:
                    get_store().add_source_hash(match["id"], self.name, digest, algo)
                except Exception:
                    pass
                try:
                    from core.dedup_store import DedupResult
                    absorb_duplicate(
                        DedupResult(is_duplicate=True, filepath=filepath,
                                    matched_path=match["filepath"],
                                    matched_site=match["site"],
                                    matched_post_id=match["post_id"],
                                    matched_by="source_md5"),
                        self.name, tags_list or [], artists or [], characters,
                        copyrights, metadata_tags, outfits, groups, hair, eyes)
                except Exception:
                    pass
            return False
        with _instance_lock(self, '_claims_lock'):
            self._src_claims.add(filepath)
        return True

    def _release_source_claims(self, filepaths=None):
        """Drop in-flight source-md5 claims (after a download's outcome is known,
        and for orphaned queue items at run end). Idempotent per filepath."""
        with _instance_lock(self, '_claims_lock'):
            fps = list(self._src_claims if filepaths is None else filepaths)
        try:
            from core.dedup_store import get_store
            store = get_store()
        except Exception:
            # Store unreachable: still drop the local record for the
            # requested paths, or a later release-all retries stale
            # claims this run no longer owns.
            for fp in fps:
                with _instance_lock(self, '_claims_lock'):
                    self._src_claims.discard(fp)
            return
        for fp in fps:
            try:
                store.release_source_md5(fp)
            except Exception as e:
                # One failing release must not abort releasing the rest.
                print_redacted(f"[DEDUP] claim release failed for {fp}: {e}")
            finally:
                with _instance_lock(self, '_claims_lock'):
                    self._src_claims.discard(fp)

    async def enqueue_download(self, url, filepath, filename, tags_list, artists=None,
                               characters=None, copyrights=None, metadata_tags=None,
                               outfits=None, groups=None, hair=None, eyes=None,
                               rating=None, source_md5=None, prefetched=None):
        if artists is None: artists = []

        # Defensive sanitization against prohibited filesystem characters in folders and filenames
        clean_filename = sanitize_filename(filename, fallback="image.jpg")
        file_dir = os.path.dirname(filepath)
        safe_dir = safe_ensure_dir(file_dir) if file_dir else self.site_root
        filepath = os.path.join(safe_dir, clean_filename)
        filename = clean_filename

        try:
            if filename in self.dl_history or filename in self.queued_items or os.path.exists(filepath):
                self.skipped_count += 1
                return False
        except Exception:
            if filename in self.dl_history or filename in self.queued_items:
                self.skipped_count += 1
                return False

        # source-md5 gate: a stored or in-flight duplicate of these exact bytes
        # is dropped before any transfer (invalid/missing hash -> fall through).
        # to_thread: the claim does SQLite DML under a lock hashing threads
        # also hold — keep that off the event loop
        if not await await_thread(
                self._claim_source_md5, filepath, source_md5, tags_list, artists,
                characters, copyrights, metadata_tags,
                outfits, groups, hair, eyes):
            self.skipped_count += 1
            return False

        # ponytail: no HEAD request here — it cost a full round-trip per file
        # for a size nothing reads. The GET reconciles sizes itself (see
        # content_length handling below).
        file_size = 0
        self.queued_items.add(filename)
        item = (url, filepath, filename, tags_list, artists, file_size, characters, copyrights, metadata_tags, outfits, groups, hair, eyes, rating, prefetched)
        queue = self.download_queue
        if queue is None:
            self.queued_items.discard(filename)
            # Abort after claiming: release, or the source-md5 stays
            # reserved until run end and blocks other workers/sites.
            await await_thread(self._release_source_claims, (filepath,))
            return False
        # Apply backpressure to API producers instead of retaining thousands
        # of tag-heavy jobs. A full queue must remain responsive to Stop.
        while not self.stop_event.is_set():
            try:
                await asyncio.wait_for(queue.put(item), 0.25)
                self.enqueued_count += 1
                return True
            except asyncio.TimeoutError:
                continue
            except BaseException:
                self.queued_items.discard(filename)
                # shielded: the claim thread already finished (await_thread),
                # so this release cannot be orphaned past a cancellation
                await await_thread(self._release_source_claims, (filepath,))
                raise
        self.queued_items.discard(filename)
        await await_thread(self._release_source_claims, (filepath,))
        return False

    async def _finish_download(self, filepath, filename, url, source_md5,
                               tags_list, artists=None, characters=None,
                               copyrights=None, metadata_tags=None, outfits=None,
                               groups=None, hair=None, eyes=None, rating=None,
                               dup=None):
        """Shared tail for a kept download: replaced-file cleanup, counts,
        notification prune, batched history, metadata embed, then the
        deferred publish spec (auto-JXL hook fires via post_download_callback).

        Every download path must end here — the curl_cffi custom paths
        (anime_dl/zerochan) and pixiv ugoira previously copied this tail
        and drifted: no replaced-file cleanup (ghost rows), no auto-JXL,
        and a full history rewrite per file."""
        if artists is None:
            artists = []
        # keep-larger may have removed an older file which was already
        # published. Clean its gallery/history/caches only after the
        # dedup store confirms that unlink succeeded; hook failures are
        # isolated from this successful download.
        replaced = getattr(dup, "replaced_path", None) if dup is not None else None
        if replaced and not os.path.exists(replaced):
            await await_thread(cleanup_replaced, replaced,
                                     getattr(dup, "replaced_stat", None))

        self.downloaded_count += 1
        # the post that produced this file is no longer "new" — drop
        # its watcher notification (the URL/filename carry the site's
        # hash or the post id, so no post_id plumbing is needed)
        try:
            from core import notifications as _notif
            await await_thread(_notif.drop_downloaded,
                                    _notif.source_for_worker(self.name),
                                    url, filename, source_md5 or "")
        except Exception as e:
            print_redacted(f"[NOTIF] prune skipped for {filename}: {e}")
        # batched history: rewriting the whole file per download is
        # O(history) each time — _remember_filename flushes every 10
        await await_thread(self._remember_filename, filename)

        if self.is_scanning and self.amount > 0:
            target_total = max(self.amount, self.enqueued_count)
        else:
            target_total = max(self.enqueued_count, self.downloaded_count)
        pct = int((self.downloaded_count / target_total) * 100) if target_total > 0 else 0

        try:
            rel_path = os.path.relpath(filepath, MASTER_FOLDER)
        except ValueError:
            rel_path = filepath
        top_tags = ", ".join(tags_list[:5]) if tags_list else "No tags"
        tagd = build_tagd(artists, characters, copyrights, metadata_tags, outfits, groups, hair, eyes, tags_list)

        # bake the image's own metadata into the bytes BEFORE the
        # auto-conversion pipeline can transform the file — the JXL
        # commit reads and carries this chunk into the .jxl
        await await_thread(_embed_metadata_isolated, filepath, tags_list,
                                artists, self.name, characters, copyrights,
                                metadata_tags, outfits, groups, hair, eyes,
                                extra_sites=extract_site_tags(tags_list, metadata_tags, self.name))
        spec = {
            "filepath": filepath, "rel_path": rel_path, "filename": filename,
            "site": self.name, "tags_list": tags_list, "artists": artists,
            "characters": characters, "copyrights": copyrights,
            "metadata_tags": metadata_tags, "outfits": outfits,
            "groups": groups, "hair": hair, "eyes": eyes, "rating": rating,
            "count_head": f"({self.downloaded_count}/{target_total}) [{pct}%]",
            "top_tags": top_tags, "tagd": tagd, "log": self.log,
            "write_metadata": False, "held": 0.0,
        }

        # the conversion hook queues immediately (bytes verified); a
        # queued file's cards publish only after its own conversion
        # commits — every held download owns its release, so no other
        # image's completion can pull this one into view early
        with _PUBLISH_HOLD_LOCK:
            spec["grace_at"] = time.time()
            spec["_gen"] = next(_PUBLISH_GEN)
            if filepath in _PENDING_PUBLISH:
                # never overwrite a held/graced spec for the same path
                _PENDING_OVERFLOW.setdefault(filepath, []).append(spec)
            else:
                _PENDING_PUBLISH[filepath] = spec
            _PUBLISH_WAKE.set()
        _start_publish_reaper()
        if post_download_callback is not None:
            try: post_download_callback(filepath)
            except Exception: pass

        # the single reaper thread (_start_publish_reaper) publishes
        # this spec when its grace window closes — no per-file timers
        return True

    def _curl_download_segment(self, url, part_path, headers, h_md5, h_sha1, h_sha256,
                               file_size=0):
        """curl_cffi fallback when the CDN challenge-blocks aiohttp's TLS
        fingerprint (403): browser-impersonating GET streamed to .part
        with the same incremental hashes. Returns (downloaded,
        total_expected). Raises on any failure (caller retries/fails
        as usual).

        This path always rewrites the .part from byte 0, so the Range
        header the aiohttp attempt prepared must not ride along: a
        server honoring it answers 206, which this segment cannot
        splice. total_expected comes from Content-Length / the
        enqueue size — never from the bytes that happened to arrive,
        or a silently truncated stream verifies against itself."""
        from curl_cffi import requests as curl_requests
        proxy = str(self.proxy) if getattr(self, "proxy", None) else None
        downloaded = 0
        headers = {k: v for k, v in (headers or {}).items()
                   if k.lower() != "range"}
        r = get_following_validated_redirects(
            curl_requests.get, url, resolve=not proxy,
            impersonate="chrome", headers=headers, stream=True, timeout=300,
            proxy=proxy, verify=self._verify_tls())
        try:
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}")
            try:
                total_expected = int(r.headers.get("Content-Length", 0) or 0)
            except (TypeError, ValueError):
                total_expected = 0
            total_expected = total_expected or file_size
            with open_no_follow(part_path) as f:
                for chunk in r.iter_content(65536):
                    if not chunk:
                        continue
                    if self.stop_event.is_set():
                        break
                    downloaded += len(chunk)
                    if downloaded > MAX_DOWNLOAD_BYTES:
                        raise RuntimeError(
                            f"download exceeds {MAX_DOWNLOAD_BYTES} bytes")
                    f.write(chunk)
                    h_md5.update(chunk)
                    h_sha1.update(chunk)
                    h_sha256.update(chunk)
        finally:
            r.close()
        return downloaded, total_expected

    async def _async_download_file(self, url, filepath, filename, tags_list, artists,
                                   file_size=0, characters=None, copyrights=None,
                                   metadata_tags=None, outfits=None, groups=None,
                                   hair=None, eyes=None, rating=None, prefetched=None):
        if self.stop_event.is_set():
            self.enqueued_count -= 1
            return False

        # Ensure parent directory exists before writing .part file
        parent_dir = os.path.dirname(filepath)
        if parent_dir:
            safe_ensure_dir(parent_dir)

        part_path = filepath + ".part"
        # booru filenames embed their md5 (-<32hex>.ext); hash incrementally
        # during download instead of re-reading the whole file afterwards.
        # always-on, and md5+sha1+sha256 at once: the hashes of the served
        # bytes ARE the site's own hash formats — recorded for the site even
        # when its API supplied none at enqueue
        m = re.search(r'-([0-9a-f]{32})\.[^.]+$', filename, re.IGNORECASE)
        want_md5 = m.group(1).lower() if m else None
        session = self.session
        if session is None:
            raise RuntimeError("download session not initialized")
        for attempt in range(self.dl_retries):
            published = False
            try:
                h_md5, h_sha1, h_sha256 = hashlib.md5(), hashlib.sha1(), hashlib.sha256()
                if prefetched is not None:
                    # worker already fetched these bytes (X strips
                    # stitched into one image); write+hash in a thread
                    downloaded = total_expected = len(prefetched)
                    h_md5, h_sha1, h_sha256 = await await_thread(
                        _write_prefetched, part_path, prefetched)
                else:
                    referer = session.headers.get("Referer") or url
                    # a truncated attempt keeps its .part — the retry resumes it
                    # with a Range request instead of restarting a big file at 0
                    headers = {"Referer": referer}
                    if os.path.islink(part_path):
                        os.unlink(part_path)  # never resume through a link
                    base = os.path.getsize(part_path) if os.path.exists(part_path) else 0
                    sidecar = _read_part_sidecar(part_path, url) if base else None
                    if base and sidecar is None:
                        # bytes we cannot prove are this URL's (foreign
                        # file, another worker's leftovers, pre-sidecar
                        # legacy): discard, never splice by size alone
                        _discard_part(part_path)
                        base = 0
                    if base > MAX_DOWNLOAD_BYTES:
                        _discard_part(part_path)
                        raise RuntimeError(
                            f"download exceeds {MAX_DOWNLOAD_BYTES} bytes")
                    if base:
                        headers["Range"] = f"bytes={base}-"
                        # If-Range: if the source changed since the held
                        # bytes were fetched, the server answers 200
                        # (whole file) instead of a spliceable 206
                        validator = (sidecar or {}).get("etag") or \
                            (sidecar or {}).get("lm")
                        if validator:
                            headers["If-Range"] = validator
                    # ponytail: downloads need way more than the API's 30s total timeout
                    # sock_read kills stalled/trickling connections fast; a bare
                    # total timeout lets a dead stream hang for minutes looking
                    # like the worker "stopped"
                    # SSRF guard: image URLs come from remote API responses —
                    # never fetch literal private/metadata addresses, proxy
                    # or not (resolve=False behind a proxy: names resolve
                    # remotely, local DNS must not gate the fetch, but
                    # literal/metadata checks still run). Redirect hops
                    # are re-validated inside validated_session_get.
                    async with validated_session_get(
                            session, url, headers=headers,
                            timeout=aiohttp.ClientTimeout(total=300, connect=10, sock_read=30),
                            resolve=not getattr(self, "proxy", None)) as resp:
                        _write_part_sidecar(
                            part_path, url, resp.headers.get("ETag"),
                            resp.headers.get("Last-Modified"))
                        if getattr(resp, "status", None) in (403, 429):
                            # CDN challenge-blocks aiohttp's fingerprint on
                            # some egress nodes: retry this attempt through
                            # browser impersonation (same hashes/size checks
                            # below apply to the substituted download).
                            downloaded, total_expected = await await_thread(
                                self._curl_download_segment, url, part_path, headers,
                                h_md5, h_sha1, h_sha256, file_size)
                            if total_expected and downloaded != total_expected:
                                raise RuntimeError(
                                    f"Incomplete download: got {downloaded} of "
                                    f"{total_expected} bytes")
                        else:
                            resp.raise_for_status()
                            # a 206 slice is only usable spliced at exactly
                            # the held offset with agreeing totals; anything
                            # else raises _ResumeMismatch and the retry
                            # starts from byte 0 (see _download_expectation)
                            resumed, total_expected = _download_expectation(
                                base, getattr(resp, "status", None),
                                resp.headers, file_size)
                            downloaded = base if resumed else 0

                            if resumed and base:
                                # seed the incremental hashes with the bytes already on disk
                                await await_thread(
                                    _seed_hash_state, part_path, (h_md5, h_sha1, h_sha256))
                            f = await await_thread(open_no_follow, part_path, 'ab' if resumed else 'wb')
                            # buffered writes: blocking f.write per 64KB chunk on the
                            # event loop stalls every other worker — flush ~1MB at a
                            # time in a thread instead
                            write_buf, write_len = [], 0
                            try:
                                try:
                                    async for chunk in resp.content.iter_chunked(65536):
                                        if self.stop_event.is_set(): break
                                        if downloaded + len(chunk) > MAX_DOWNLOAD_BYTES:
                                            raise RuntimeError(
                                                f"download exceeds {MAX_DOWNLOAD_BYTES} bytes")
                                        write_buf.append(chunk)
                                        write_len += len(chunk)
                                        if write_len >= (1 << 20):
                                            data = b"".join(write_buf)
                                            write_buf = []
                                            write_len = 0
                                            await await_thread(
                                                _write_and_hash, f, data,
                                                (h_md5, h_sha1, h_sha256))
                                        downloaded += len(chunk)
                                        # live bar updates ~5/s while bytes stream in
                                        now = time.monotonic()
                                        if total_expected and now - self._last_progress_emit >= 0.2:
                                            self._last_progress_emit = now
                                            self._inflight[filepath] = downloaded / total_expected
                                            self._emit_progress()
                                except BaseException:
                                    # chunks already yielded belong in the file — flush
                                    # so a truncated stream resumes where it broke
                                    if write_buf:
                                        await await_thread(
                                            _write_and_hash, f,
                                            b"".join(write_buf),
                                            (h_md5, h_sha1, h_sha256))
                                        write_buf = []
                                    raise
                                if write_buf:
                                    await await_thread(
                                        _write_and_hash, f, b"".join(write_buf),
                                        (h_md5, h_sha1, h_sha256))
                            finally:
                                await await_thread(f.close)

                            # ponytail: proxies can drop the tail silently; verify against
                            # Content-Length, or against the enqueue-time HEAD size when the
                            # response is content-encoded (CL then describes compressed bytes)
                            if not resp.headers.get('Content-Encoding') or file_size:
                                if total_expected and downloaded != total_expected:
                                    raise RuntimeError(f"Incomplete download: got {downloaded} of {total_expected} bytes")

                if self.stop_event.is_set():
                    _discard_part(part_path)
                    self.enqueued_count -= 1
                    return False

                # booru filenames embed their md5 (-<32hex>.ext); a CDN serving a
                # stale recompressed variant passes size checks, so verify the
                # incrementally computed hash — no second read of the file
                if want_md5 and h_md5.hexdigest() != want_md5:
                    _discard_part(part_path)
                    raise RuntimeError("md5 mismatch: server sent a different/degraded file")

                # publish under the real name only after full verification — a
                # killed app must never leave a truncated file posing as complete.
                # No-clobber: a file that appeared since enqueue wins; our
                # .part is dropped, theirs is never overwritten/deleted.
                if not publish_no_clobber(part_path, filepath):
                    _discard_part(part_path)
                    self.enqueued_count -= 1
                    self.skipped_count += 1
                    return False
                published = True
                try:
                    os.remove(_part_sidecar(part_path))
                except OSError:
                    pass

                # persistent perceptual-hash dedup: skip re-uploads/re-encodes
                # already seen (any site, any session) before counting success.
                # to_thread: hashing decodes the image — running it on the event
                # loop would stall this worker's other 3 download tasks.
                # these hashes cover the exact served bytes: every format the
                # sites can be matched with, recorded for this site even when
                # its API supplied none at enqueue
                served = {"md5": h_md5.hexdigest(), "sha1": h_sha1.hexdigest(),
                          "sha256": h_sha256.hexdigest()}
                dup = await await_thread(check_duplicate, filepath, self.name,
                                              source_md5=served["md5"],
                                              generated_hashes=served)
                if dup is not None and dup.is_duplicate:
                    try:
                        os.remove(filepath)
                    except OSError:
                        pass
                    self.enqueued_count -= 1
                    self.duplicate_count += 1
                    await await_thread(self._remember_filename, filename)
                    await await_thread(absorb_duplicate, dup, self.name, tags_list,
                                            artists, characters, copyrights, metadata_tags,
                                            outfits, groups, hair, eyes)
                    return False

                return await self._finish_download(
                    filepath, filename, url, served["md5"], tags_list,
                    artists, characters, copyrights, metadata_tags, outfits,
                    groups, hair, eyes, rating, dup)

            except Exception as e:
                if published:
                    # post-publish failure (dedup/finish): the file on disk
                    # is complete and ours — keep it, don't retry over it
                    self.enqueued_count -= 1
                    self.log(f"[FAILED] {filename}: post-download step "
                             f"failed ({e}); file kept.")
                    self.failed_count += 1
                    return False
                if self.stop_event.is_set():
                    _discard_part(part_path)
                    self.enqueued_count -= 1
                    break
                # truncated streams keep the .part so the next attempt resumes;
                # HTTP-status rejections, md5 mismatches and unusable 206
                # slices start over (the held bytes no longer match the file).
                # An over-cap body will not shrink on retry — fail at once.
                over_cap = "download exceeds" in str(e)
                if (isinstance(e, (aiohttp.ClientResponseError, _ResumeMismatch))
                        or "md5 mismatch" in str(e) or over_cap):
                    _discard_part(part_path)
                if attempt < self.dl_retries - 1 and not over_cap:
                    await asyncio.sleep(2)
                else:
                    _discard_part(part_path)
                    self.enqueued_count -= 1
                    err_msg = str(e).strip()
                    if not err_msg: err_msg = "HTTP 404 / File Deleted from Server"
                    self.log(f"[FAILED] {filename}: {err_msg}")
                    self.failed_count += 1
                    # never remove filepath here: we did not publish it, so
                    # anything at that name is someone else's file
                    if over_cap:
                        break
        return False

    async def _download_worker(self):
        queue = self.download_queue
        if queue is None:
            return
        # Wait on queue.get() directly: poll-sleep(0.5) added up to
        # 500ms pickup latency to every item enqueued while scanning.
        # The get task is kept across wakeups (never cancelled by a
        # timeout) so an item arriving at the wakeup boundary cannot
        # be consumed and lost; the 0.5s tick only re-checks
        # stop/scanning state.
        get_task = None
        try:
            while not self.stop_event.is_set():
                if get_task is None:
                    if queue.empty() and not self.is_scanning:
                        break
                    get_task = asyncio.ensure_future(queue.get())
                done, _pending = await asyncio.wait({get_task}, timeout=0.5)
                if not done:
                    if not self.is_scanning and queue.empty():
                        break
                    continue
                item = get_task.result()
                get_task = None
                try:
                    await self._async_download_file(*item)
                except Exception as e:
                    # one bad item must not kill the worker (all 4 dead =
                    # queue.join() hangs until STOP)
                    self.log(f"[FAILED] download worker: {e}")
                finally:
                    self._inflight.pop(item[1], None)
                    try:
                        await await_thread(self._release_source_claims, (item[1],))
                    finally:
                        queue.task_done()
        finally:
            if get_task is not None and not get_task.done():
                get_task.cancel()

    async def scraper_task(self):
        raise NotImplementedError

    def run(self):
        """Synchronous entry point shared by every worker.

        Override only when the worker needs setup/teardown around the loop
        (e.g. a proxy env save/restore).
        """
        asyncio.run(self.run_async_loop(self.scraper_task))

    async def run_async_loop(self, scraper_coroutine):
        download_tasks = []
        try:
            self.session = await self._create_session()
            from core.privacy import redact
            self.log(f"Proxy: {redact(self.proxy) if self.proxy else 'Direct'}")
            self.download_queue = asyncio.Queue(maxsize=64)
            self.is_scanning = True

            num_workers = 4
            download_tasks = [asyncio.create_task(self._download_worker()) for _ in range(num_workers)]

            self.log("Phase 1: Gathering links from API... Please wait.")
            try: await scraper_coroutine()
            except Exception as e: self.log(f"Scraper Error: {e}")

            self.is_scanning = False
            # ponytail: always join the queue so in-flight downloads finish
            # before we check counts or cancel workers.  Previously we
            # skipped join() when qsize looked like 0 (qsize
            # doesn't count in-flight items), which cancelled workers mid-
            # download via BaseException — file landed on disk but gallery,
            # metadata, history, and SUCCESS log were never written.
            # a STOP during phase 2 orphans pending items (workers exit at
            # the loop top without task_done) — a bare join() then waits
            # forever and pins this site's ACTIVE_JOBS slot, so every later
            # START just enqueues behind the corpse
            while not self.stop_event.is_set():
                try:
                    await asyncio.wait_for(self.download_queue.join(), 0.5)
                    break
                except asyncio.TimeoutError:
                    continue
            for t in download_tasks:
                t.cancel()
            await asyncio.gather(*download_tasks, return_exceptions=True)

            # ponytail: dedicated finish signal — log parsing alone is too fragile to drive UI state
            try:
                socketio_emit("worker_finished", finish_report(
                    self.name, self.downloaded_count, self.failed_count,
                    self.duplicate_count, bool(self.stop_event.is_set()), self.log,
                    self.skipped_count))
            except Exception:
                pass
        except Exception as critical_e:
            self.log(f"CRITICAL ERROR: {critical_e}")
        finally:
            # Await cancellation before closing the shared HTTP session or
            # releasing source claims used by an in-flight worker.
            for task in download_tasks:
                if not task.done():
                    task.cancel()
            if download_tasks:
                await asyncio.gather(*download_tasks, return_exceptions=True)
            # claims for items a STOP orphaned before a worker dequeued them
            # must not block the next run's re-enqueue
            try:
                await await_thread(self._release_source_claims)
            except Exception:
                pass
            try:
                await await_thread(self._flush_history)
            except Exception:
                pass
            try:
                from core.database import DatabaseManager
                await await_thread(DatabaseManager.flush_image_history)
            except Exception:
                pass
            if self.session and hasattr(self.session, 'closed') and not self.session.closed:
                await self.session.close()
            # curl_cffi workers swap in their own session the dummy teardown
            # never sees — close it here so the pool does not leak to GC
            curl_s = getattr(self, "curl_session", None)
            if curl_s is not None and getattr(curl_s, "closed", True) is not True:
                try:
                    await await_thread(curl_s.close)
                except Exception:
                    pass

        if self.name in STOP_EVENTS and self.stop_event in STOP_EVENTS[self.name]:
            STOP_EVENTS[self.name].remove(self.stop_event)
