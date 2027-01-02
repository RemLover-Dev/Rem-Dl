"""Recover tags for gallery entries that a folder rescan only knew by folder name.

backfill_tags.py restores entries whose tags still sit inside the file's own
metadata. This covers the rest — files with no metadata at all: their md5
names the post on every site that answers an md5 search, so the full tag set
comes back from the API instead of the folder name.

A refetched post must prove it is ours (its md5 field, or an md5-bearing
file path) before a single tag is written — a site that ignores the query
must never mislabel an image.

danbooru is the exception: its filenames are post ids and our stored copies
are re-encodes (same or smaller dims, different bytes), so md5: never matches.
The id proves identity, and --fullsize swaps the bytes back to the original.

Bare entries self-heal after every rescan (Rems_Dl._heal_bare_gallery_tags),
so a file that ever lands on disk without a download-time gallery record gets
its tags on the next launch.

Run:  python3 -m core.md5_refetch [--limit N] [--dry]
"""
import argparse
import hashlib
import html
import os
import re
import signal
import sys
import threading
import tempfile
import time
import urllib.parse
from collections import Counter

from core import shared
from core.fastjson import response_json

_DAPI = "dapi"
_MOEBORU = "moebooru"
_DANBOORU = "danbooru"

# what danbooru's Cloudflare accepts: an API client that says who it is
_API_UA = "RemsDlDesktopApp/1.0"


def _danbooru_id(img):
    """danbooru filenames are the post id ("<id>.jpg"), never md5-bearing."""
    stem = os.path.splitext(str(img.get("filename") or ""))[0]
    # ASCII digits only (isdigit() accepts e.g. Arabic-Indic digits the
    # API rejects), bounded so id: stays in range, leading zeros folded
    if stem.isascii() and stem.isdigit() and len(stem) <= 18:
        return str(int(stem))
    return None


def _query(site, md5, post_id=None):
    """(url, params, kind) for an md5 lookup, or None when the site has none."""
    tag = f"md5:{md5}"
    if site == "gelbooru":
        params = {"page": "dapi", "s": "post", "q": "index", "json": 1,
                  "limit": 3, "tags": tag}
        key, uid = os.getenv("GELBOORU_API_KEY", ""), os.getenv("GELBOORU_USER_ID", "")
        if key and uid:
            params.update({"api_key": key, "user_id": uid})
        return "https://gelbooru.com/index.php", params, _DAPI
    if site == "safebooru":
        return ("https://safebooru.org/index.php",
                {"page": "dapi", "s": "post", "q": "index", "json": 1,
                 "limit": 3, "tags": tag}, _DAPI)
    if site in ("yande", "konachan"):
        host = "https://yande.re" if site == "yande" else "https://konachan.com"
        return f"{host}/post.json", {"tags": tag, "limit": 3}, _MOEBORU
    if site == "danbooru":
        # our copies never match their md5, so the post id (from the filename)
        # is the only handle that finds the post
        params = {"tags": f"id:{post_id}" if post_id else tag, "limit": 3}
        key, login = os.getenv("DANBOORU_API_KEY", ""), os.getenv("DANBOORU_LOGIN", "")
        if key:
            params.update({"api_key": key, "login": login})
        return "https://danbooru.donmai.us/posts.json", params, _DANBOORU
    # gsbooru has no md5 lookup: tags=md5: and a md5= param are both
    # silently ignored (verified against a real md5 from its own index),
    # and filenames carry no post id — an empty answer there can never
    # prove absence, so the site is never asked
    return None


_dead_hosts = set()

# ^C lands inside curl_cffi's callbacks, which print it as "Exception ignored
# from cffi callback" and swallow it — the loop never sees it. A flag does.
# Set only by main()'s SIGINT handler: importing this module (the app's
# self-heal does) must never steal anyone else's Ctrl-C.
STOP = False


def _request_stop(_signum, _frame):
    global STOP
    STOP = True


def _mark_dead(host):
    if STOP:
        # the failure was ^C tearing the request down, not the host — never
        # condemn a healthy site on an interrupted probe
        raise KeyboardInterrupt
    _dead_hosts.add(host)

# consecutive "the API has no such post" answers before an entry stops being
# asked: two covers a transient empty reply (bad key, blip) without ever
# re-querying a post the site genuinely does not have
MISS_LIMIT = 2

# hard ceiling for a full-size original fetched by _upgrade, whatever
# file_size the API claims
_MAX_CONTENT_BYTES = 512 * 1024 * 1024

# gallery is written this often while running — a Ctrl-C or a shutdown mid-run
# loses at most this many entries instead of the whole pass
CHECKPOINT_EVERY = 10


class HostDead(Exception):
    """Both the proxy and direct route to this host failed this run."""


_CRED_PARAMS = frozenset({
    "api_key", "login", "password_hash", "password", "user_id",
    "key", "token", "access_token", "auth",
})


def _get_no_cred_redirect(requests, url, params, headers, *, browser,
                          timeout, verify, proxy, stream, follow):
    """GET with manual redirects: credential query params (danbooru /
    gelbooru api_key+login) and the Bearer header must not ride a
    redirect to another host — curl_cffi, like requests, re-sends the
    full URL and manually-set headers wherever Location points.
    Content downloads (follow=False) never redirect: their host is
    allowlisted by the caller."""
    current, hdrs, hop_params = str(url), dict(headers), params
    for _ in range(6):
        r = requests.get(current, params=hop_params, headers=hdrs,
                         impersonate="chrome" if browser else None,
                         timeout=timeout, verify=verify, proxy=proxy,
                         stream=stream, allow_redirects=False)
        location = r.headers.get("Location") if follow and \
            r.status_code in (301, 302, 303, 307, 308) else None
        if not location:
            return r
        target = urllib.parse.urljoin(current, location)
        parts = urllib.parse.urlsplit(target)
        if parts.scheme not in ("http", "https"):
            return r
        def _origin(u):
            p = urllib.parse.urlsplit(u)
            return (p.scheme.lower(), (p.hostname or "").lower(),
                    p.port or (443 if p.scheme == "https" else 80))
        if _origin(current) != _origin(target):
            kept = [(k, v) for k, v in urllib.parse.parse_qsl(
                        parts.query, keep_blank_values=True)
                    if k.lower() not in _CRED_PARAMS]
            target = urllib.parse.urlunsplit(
                (parts.scheme, parts.netloc, parts.path,
                 urllib.parse.urlencode(kept), ""))
            hdrs = {k: v for k, v in hdrs.items()
                    if k.lower() not in ("authorization", "cookie",
                                         "x-api-key")}
        hop_params = None  # Location carries its own query now
        try:
            r.close()
        except Exception:
            pass
        current = target
    return r


def _get(url, params, bearer=None, parse="json", timeout=20, max_bytes=None,
         sink=None):
    """GET with the configured proxy first, direct second. First failure of a
    host marks it dead — every later lookup on it skips the network instead of
    burning two timeouts per remaining image."""
    host = urllib.parse.urlparse(url).netloc
    if host in _dead_hosts:
        raise HostDead(host)
    from curl_cffi import requests

    from core.database import env_bool
    # same env spelling/defaults as SettingsManager: TLS verify opt-in (off
    # by default), proxy opt-in
    verify = env_bool("VERIFY_TLS", True)
    proxy = (os.getenv("PROXY_URL") or None) if env_bool("USE_PROXY", False) else None
    # proxy first, direct second — the direct route is what answers hosts the
    # proxy can't reach, so it is never skipped
    attempts = ([proxy] if proxy else []) + [None]
    headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
    # danbooru (API and CDN) answers an honest API UA with the key and turns
    # away both browser spoofing and curl's default UA
    browser = not host.endswith("donmai.us")
    if not browser:
        headers.setdefault("User-Agent", _API_UA)
    errors = []
    last_status = None
    for px in attempts:
        shared.pace_wait()
        try:
            r = _get_no_cred_redirect(requests, url, params, headers,
                                      browser=browser, timeout=timeout,
                                      verify=verify, proxy=px,
                                      stream=parse != "json",
                                      follow=parse == "json")
            if r.status_code == 200:
                if parse != "json":
                    # cap is API-influenced (post file_size): clamp it, and
                    # stream to the caller's sink instead of accumulating
                    # the whole body in RAM
                    cap = min(max_bytes or _MAX_CONTENT_BYTES,
                              _MAX_CONTENT_BYTES)
                    chunks, total = [], 0
                    for chunk in r.iter_content(1 << 20):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > cap:
                            raise ValueError(f"download exceeds {cap} bytes")
                        if sink is not None:
                            sink.write(chunk)
                        else:
                            chunks.append(chunk)
                    return total if sink is not None else b"".join(chunks)
                try:
                    return response_json(r)
                except ValueError:
                    # safebooru answers a query with no hits with an empty
                    # 200 body — that is "no posts", not a dead host
                    if not getattr(r, "content", None):
                        return []
                    raise
            errors.append(f"HTTP {r.status_code}")
            last_status = r.status_code
        except Exception as e:
            errors.append(str(e)[:100])
    if last_status in (404, 410, 422):
        # about THIS post, not the host: condemning the host would fail
        # every remaining entry; 401/403/429 stay host-wide (bad key /
        # rate limit must not be retried per entry)
        raise HostDead(f"{host}: HTTP {last_status}")
    _mark_dead(host)
    raise HostDead(f"{host}: {'; '.join(errors)}")


def _payload_posts(payload):
    """Post list from an API payload, or None when the payload is an
    error/malformed answer rather than a legitimate "no posts".

    An error body (bad key, rate limit, maintenance page parsed as JSON)
    must never count as a miss: two of those used to retire a healthy
    entry indefinitely. Only a well-formed empty result is a miss."""
    if isinstance(payload, list):
        if payload and not any(isinstance(p, dict) for p in payload):
            return None
        return payload
    if isinstance(payload, dict):
        if payload.get("success") is False or payload.get("error"):
            return None
        for key in ("post", "posts", "data", "results", "items"):
            if key not in payload:
                continue
            v = payload[key]
            if isinstance(v, list):
                if v and not any(isinstance(p, dict) for p in v):
                    return None
                return v
            if isinstance(v, dict):
                # gelbooru returns a bare dict for a single-result page —
                # the common case for an md5/id lookup
                return [v]
            return None
        # a dict with none of the known result keys is an error/status
        # body, not an empty result page
        return None
    return None


def _is_ours(post, md5, post_id=None):
    """Accept only a post that names our file — a site that ignores the query
    must never hand us someone else's tags."""
    if post_id is not None:
        # the id came from our own filename; its md5 is expected to differ
        # (our copy is a re-encode), so the id is the identity proof
        return str(post.get("id") or "") == post_id
    # safebooru calls its md5 field "hash"
    got = post.get("md5") or post.get("hash")
    if got:
        return str(got).lower() == md5
    for key in ("file_url", "image", "image_url", "url", "filename", "path"):
        # boundary-aware: the md5 inside a longer hash proves nothing
        if re.search(r"(?<![0-9a-f])" + re.escape(md5) + r"(?![0-9a-f])",
                     str(post.get(key) or "").lower()):
            return True
    return False


def _split(value):
    return [html.unescape(t) for t in str(value or "").split() if t.strip()]


def _buckets(post, site, caches):
    if any(str(k).startswith("tag_string_") for k in post):
        # danbooru hands back categories itself
        tags = {cat: [] for cat in shared.TAG_CATEGORIES}
        for field, cat in (("tag_string_artist", "artist"),
                           ("tag_string_character", "character"),
                           ("tag_string_copyright", "copyright"),
                           ("tag_string_meta", "metadata"),
                           ("tag_string_general", "tag")):
            tags[cat] = _split(post.get(field))
        return tags
    raw = post.get("tags")
    names = raw if isinstance(raw, list) else _split(raw)
    # str-only, no whitespace/newlines: a tag must not inject fake
    # site:/artist: lines into the embedded metadata block
    tags = {"tag": [t for t in names
                    if isinstance(t, str) and t and not any(c.isspace() for c in t)]}
    shared.recategorize_tags(tags, site, caches)
    return tags


_RATING_CANON = {
    "g": "safe", "general": "safe", "safe": "safe",
    "s": "sensitive", "sensitive": "sensitive",
    "q": "questionable", "questionable": "questionable",
    "e": "explicit", "explicit": "explicit",
}
# moebooru letters differ: s is safe there, not sensitive
_RATING_CANON_MOE = {**_RATING_CANON, "s": "safe"}
_RATING_RANK = {"safe": 0, "sensitive": 1, "questionable": 2,
                "explicit": 3}


def _post_rating(post, site):
    """Canonical gallery rating from a refetched post, or None when
    the post carries no recognized rating."""
    raw = post.get("rating")
    if not isinstance(raw, str):
        return None
    table = _RATING_CANON_MOE if site in ("yande", "konachan") \
        else _RATING_CANON
    return table.get(raw.strip().lower())


def _count(tags):
    return sum(len(v) for v in tags.values() if isinstance(v, list))


def supports(site):
    """True when this site answers an md5 lookup — the only entries worth
    counting as work. Sites without one are never asked for anything."""
    return _query(shared.normalize_site(site), "0" * 32) is not None


def miss_count(img):
    try:
        return int(img.get("md5_misses") or 0)
    except (TypeError, ValueError):
        return 0


def worth_trying(img, tags=None):
    """Bare, on an md5-capable site, and not already known to be absent.

    `tags` lets a caller that just bulk-read a chunk pass what it already
    has; omit it and the store is asked."""
    return (is_bare(img, tags) and supports(img.get("site", ""))
            and miss_count(img) < MISS_LIMIT)


def clear_stale_md5_misses(images):
    """Drop miss verdicts that could never mean anything.

    danbooru's md5-era misses: md5: cannot match a re-encode, and under id:
    a miss means something again. gsbooru's: its API has no md5 search at
    all, so every empty answer there was the query going nowhere."""
    dropped = 0
    for i in images:
        site = shared.normalize_site(i.get("site", ""))
        hopeless = ((site == _DANBOORU and _danbooru_id(i))
                    or site == "gsbooru")
        if hopeless and "md5_misses" in i:
            i.pop("md5_misses")
            dropped += 1
    return dropped


def is_bare(img, tags=None):
    """Folder-name-only entry (or no tags at all) — the rescan signature."""
    if tags is None:
        # the resident gallery list carries no tags: an unqualified
        # img.get("tags") would report every entry as bare
        tags = shared.entry_tags(img)
    if not isinstance(tags, dict):
        return True
    return _count(tags) <= 1


def contained_path(img):
    """Absolute gallery path for an entry, or None when it escapes
    MASTER_FOLDER. Gallery filepaths are data, not trust: absolute or
    ../ paths (or symlinks pointing out) must never be read, hashed to
    an API, embedded into, or replaced by --fullsize bytes."""
    filepath = str(img.get("filepath") or "")
    if not filepath:
        return None
    root = os.path.realpath(shared.MASTER_FOLDER)
    cand = os.path.realpath(os.path.join(root, filepath))
    if not cand.startswith(root + os.sep):
        return None
    return cand


def _path_contained(path):
    root = os.path.realpath(shared.MASTER_FOLDER)
    cand = os.path.realpath(path)
    return cand.startswith(root + os.sep)


def md5_of(img):
    stem = os.path.splitext(str(img.get("filename", "")))[0]
    if len(stem) == 32 and all(c in "0123456789abcdefABCDEF" for c in stem):
        return stem.lower()
    path = contained_path(img)
    if path is None or not os.path.isfile(path):
        return None
    digest = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _embed(path, tags, site):
    ext = os.path.splitext(path)[1].lower()
    if ext not in shared.EMBEDDABLE or not _path_contained(path) \
            or not os.path.isfile(path):
        return False
    old_sites = []
    # bounded reader first (unbounded loads whole videos into RAM); a
    # miss on a small file may be metadata outside the window, and
    # overwriting without the old site list would lose it
    old = shared.read_image_metadata_bounded(path)
    if old is None and os.path.getsize(path) <= 32 * 1024 * 1024:
        old = shared.read_image_metadata(path)
    if old:
        old_sites, _t = shared.parse_meta(old)
    shared.write_image_metadata(
        path, tags.get("tag", []), tags.get("artist", []), site,
        tags.get("character"), tags.get("copyright"), tags.get("metadata"),
        tags.get("outfit"), tags.get("group"), tags.get("hair"), tags.get("eyes"),
        extra_sites=old_sites[1:])
    return True


def _upgrade(path, post):
    """Swap a re-encoded local copy for the post's original bytes.

    Verified by md5 before the atomic replace: a CDN that served a degraded
    variant must never be allowed to overwrite the file it claims to fix."""
    if not _path_contained(path):
        return False
    url = post.get("file_url")
    if not url or not post.get("md5") or not os.path.isfile(path):
        return False
    parsed = urllib.parse.urlparse(str(url))
    # file_url is API-controlled: https + danbooru CDN only, never a
    # LAN/localhost target; extension must match the file it replaces
    if parsed.scheme != "https" or not (parsed.hostname or "").endswith(".donmai.us"):
        return False
    ext = str(post.get("file_ext") or "").lower().lstrip(".")
    local_ext = os.path.splitext(path)[1].lower().lstrip(".")
    if ext and {ext, local_ext} - {"jpg", "jpeg"} and ext != local_ext:
        return False
    cap = post.get("file_size")
    cap = min(int(cap), _MAX_CONTENT_BYTES) \
        if isinstance(cap, int) and cap > 0 else _MAX_CONTENT_BYTES
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + '.',
                                  suffix='.fullsize', dir=os.path.dirname(path) or '.')
        with os.fdopen(fd, 'wb') as f:
            _get(url, {}, parse="content", timeout=300, max_bytes=cap, sink=f)
            f.flush()
            os.fsync(f.fileno())
        digest = hashlib.md5()
        with open(tmp, 'rb') as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                digest.update(chunk)
        if digest.hexdigest() != str(post["md5"]).lower():
            return False
        os.replace(tmp, path)
        tmp = None
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return True


def _one_entry(img, *, dry, embed, caches, fullsize, tags_map, mutated, stats):
    """One entry; returns (outcome, detail, site). May raise — the
    caller counts it failed and moves on."""
    site = shared.normalize_site(img.get("site", ""))
    detail = ""
    md5 = md5_of(img)
    post_id = _danbooru_id(img) if site == _DANBOORU else None
    if not md5 and not post_id:
        outcome = "no_md5"
    else:
        query = _query(site, md5, post_id)
        if not query:
            outcome = "unsupported"
        else:
            url, params, _kind = query
            try:
                payload = _get(url, params)
            except Exception as e:
                outcome, detail = "failed", str(e)
            else:
                posts = _payload_posts(payload)
                if posts is None:
                    # error/malformed answer — not evidence the
                    # post is absent, never counts as a miss
                    outcome, detail = "failed", "error payload"
                    post = None
                else:
                    post = next((p for p in posts
                                 if isinstance(p, dict) and _is_ours(p, md5, post_id)), None)
                if posts is not None and post is None:
                    outcome = "not_found"
                    # posts that matched nothing = query not honored (or a
                    # blip); a second consecutive miss retires the entry —
                    # but only a bare candidate (a tagged entry that's gone
                    # needs no retiring: it is never asked again anyway)
                    if not dry and is_bare(img, tags_map.get(_gid(img)) if tags_map is not None else None):
                        img["md5_misses"] = miss_count(img) + 1
                        mutated.append(img)
                elif posts is not None:
                    tags = _buckets(post, site, caches)
                    if not _count(tags):
                        outcome = "empty"
                    else:
                        outcome = "refetched"
                        if not dry:
                            img.pop("md5_misses", None)
                            img["tags"] = tags
                            # persist the post's own rating too: a
                            # healed entry kept whatever rating the
                            # rescan guessed (often none/safe), so an
                            # explicit post could sit unblurred.
                            # Worst-wins: never lower a known rating.
                            canon = _post_rating(post, site)
                            if canon and _RATING_RANK[canon] >= \
                                    _RATING_RANK.get(
                                        str(img.get("rating") or "")
                                        .strip().lower(), -1):
                                img["rating"] = canon
                            mutated.append(img)
                            path = contained_path(img)
                            if path is None:
                                detail = "filepath outside gallery, file untouched"
                            elif fullsize:
                                # fullsize mode keeps the bytes pristine
                                # (embedding would change them and invite a
                                # re-download on every future run)
                                try:
                                    if md5 and md5 != str(post.get("md5") or "").lower() \
                                            and _upgrade(path, post):
                                        stats["fullsize"] += 1
                                except Exception as e:
                                    detail = str(e)
                            elif embed:
                                _embed(path, tags, site)
    return outcome, detail, site


_RUN_LOCK = threading.Lock()


def refetch_entries(entries, *, dry=False, embed=True, caches=None, progress=None,
                    checkpoint=None, fullsize=False, tags_map=None):
    # single-flight: two rescans must not run two heals over the same
    # resident entries (double misses, colliding .meta writes)
    if not _RUN_LOCK.acquire(blocking=False):
        return Counter({"busy": 1})
    try:
        return _refetch_entries(entries, dry=dry, embed=embed, caches=caches,
                                progress=progress, checkpoint=checkpoint,
                                fullsize=fullsize, tags_map=tags_map)
    finally:
        _RUN_LOCK.release()


def _refetch_entries(entries, *, dry=False, embed=True, caches=None, progress=None,
                     checkpoint=None, fullsize=False, tags_map=None):
    """Recover tags for entries whose only tag is the folder name.

    Mutates each entry's tags in place (the caller owns the gallery dict and
    saves it). Returns a Counter: refetched / unsupported / no_md5 /
    not_found / failed / empty. progress() gets one line per entry;
    checkpoint(mutated_entries) is called every CHECKPOINT_EVERY mutations
    and again on the way out, so an interrupted run keeps what it already
    fetched. tags_map is a bulk-read {id: tags} the caller already has —
    without it every is_bare() re-query is one SELECT per entry."""
    stats = Counter()
    _dead_hosts.clear()  # one bad host is skipped for THIS run, retried next run
    caches = shared.load_tag_caches() if caches is None else caches
    total = len(entries)
    started = time.monotonic()
    mutated = []
    interrupted = False

    def _commit():
        # partial save: the full-replace save_gallery rewrote every row and
        # dropped the search index each checkpoint — on a 20k-entry heal that
        # was ~2000 complete table rewrites for 10 entries of progress each
        if checkpoint and mutated:
            checkpoint(mutated)
            mutated.clear()

    try:
        for idx, img in enumerate(entries, 1):
            if STOP:
                raise KeyboardInterrupt
            try:
                outcome, detail, site = _one_entry(
                    img, dry=dry, embed=embed, caches=caches,
                    fullsize=fullsize, tags_map=tags_map,
                    mutated=mutated, stats=stats)
            except Exception as e:  # KeyboardInterrupt is BaseException, passes through
                # one poison entry (unreadable file, malformed tags/site)
                # must not abort the heal for everything after it, every launch
                outcome, detail, site = "failed", str(e)[:200], "?"
            stats[outcome] += 1
            if len(mutated) >= CHECKPOINT_EVERY:
                _commit()
            if progress:
                progress(_line(idx, total, site, outcome, stats, started, detail))
    except KeyboardInterrupt:
        interrupted = True
    finally:
        _commit()
    if interrupted and progress:
        progress(f"interrupted — {sum(stats.values())} entries processed, progress saved")
    return stats


def _line(idx, total, site, outcome, stats, started, detail=""):
    rate = idx / max(time.monotonic() - started, 1e-6)
    line = (f"[{idx:>4}/{total}] {site:<12} {outcome:<12} "
            f"got {stats['refetched']:>4} | miss {stats['not_found']:>4} | "
            f"skip {stats['unsupported']:>4} | fail {stats['failed']:>3} | "
            f"{rate:>4.1f}/s")
    return f"{line}  {detail}" if detail else line


def _gid(img):
    return img.get("id") or img.get("filename")


def refetch_gallery_bare(limit=None, dry=False, entries=None, progress=None,
                         fullsize=False):
    """Load the gallery, refetch every worth-trying entry, save it."""
    gallery = shared.load_gallery()
    candidates = gallery.get("images", []) if entries is None else entries
    # one bulk tag read instead of one SELECT per candidate (2 x 20k point
    # queries on a 20k-entry heal vs 40 chunked reads)
    ids = [_gid(i) for i in candidates]
    tagmap = {}
    for start in range(0, len(ids), shared._TAG_CHUNK):
        tagmap.update(shared.gallery_tags_for(ids[start:start + shared._TAG_CHUNK]))
    entries = [i for i in candidates if worth_trying(i, tagmap.get(_gid(i)))]
    if limit is not None:
        entries = entries[:max(0, limit)]
    # checkpointed saves, not one at the end: a shutdown mid-run keeps the
    # tags it already fetched instead of starting the next launch from zero
    stats = refetch_entries(entries, dry=dry, progress=progress, fullsize=fullsize,
                            tags_map=tagmap,
                            checkpoint=None if dry
                            else shared.save_gallery_partial)
    return stats


def main(argv=None):
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--limit", type=int, default=None,
                        help="stop after N bare entries")
    parser.add_argument("--dry", action="store_true", help="report only")
    parser.add_argument("--fullsize", action="store_true",
                        help="also swap danbooru re-encodes for the original files")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    # the app loads .env at import; a standalone run has to do it itself
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"), interpolate=False)
    progress = None if args.quiet else (lambda msg: print(msg, flush=True))
    # only the CLI installs this: the app imports the module and keeps its own
    # signal disposition (the flag stops us after the current entry, with a
    # checkpoint and a summary, instead of dying mid-write)
    signal.signal(signal.SIGINT, _request_stop)
    gallery = shared.load_gallery()
    dropped = clear_stale_md5_misses(gallery.get("images", []))
    bare = [i for i in gallery.get("images", []) if is_bare(i)]
    no_api = sum(1 for i in bare if not supports(i.get("site", "")))
    absent = sum(1 for i in bare
                 if supports(i.get("site", "")) and miss_count(i) >= MISS_LIMIT)
    recoverable = [i for i in bare if worth_trying(i)]
    if args.limit is not None and args.limit < 0:
        parser.error("--limit must be >= 0")
    todo = recoverable[:args.limit] if args.limit is not None else recoverable
    # fullsize reaches beyond bare candidates: already-tagged danbooru copies
    # are re-encodes too, and their tags must not keep them from upgrading
    extra = []
    if args.fullsize:
        have = {i.get("filepath") or i.get("filename") for i in todo}
        extra = [i for i in gallery.get("images", [])
                 if shared.normalize_site(i.get("site", "")) == _DANBOORU
                 and _danbooru_id(i)
                 and (i.get("filepath") or i.get("filename")) not in have]
    rate = os.getenv("REQ_RATE_LIMIT", "4")
    print(f"{'[dry] ' if args.dry else ''}{len(todo)} to refetch of {len(recoverable)} "
          f"({len(bare)} bare: {no_api} no md5 API, {absent} checked absent) "
          f"— pacing at {rate} req/s", flush=True)
    if extra:
        print(f"+ {len(extra)} danbooru files checked for full-size originals",
              flush=True)
    started = time.monotonic()
    stats = refetch_entries([*todo, *extra], dry=args.dry, progress=progress,
                            fullsize=args.fullsize,
                            checkpoint=None if args.dry
                            else shared.save_gallery_partial)
    if not args.dry and dropped and not todo and not extra:
        # the miss pops above are the only mutation this run made — without
        # this save every future launch re-does the same stale-miss sweep
        shared.save_gallery(gallery)
    elapsed = time.monotonic() - started
    print(f"done in {elapsed:.0f}s: " +
          ", ".join(f"{k} {v}" for k, v in sorted(stats.items())), flush=True)
    if stats.get("failed"):
        print("failed hosts are cut off for the rest of the run — run again to retry them",
              flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
