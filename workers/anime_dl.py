import asyncio
import hashlib
import os
import re
import threading
import time
from typing import Any, cast
from urllib.parse import quote

from curl_cffi import requests as curl_requests

from core.fastjson import response_json
from core.shared import (
    await_thread,
    MAX_DOWNLOAD_BYTES,
    get_following_validated_redirects,
    open_no_follow,
    publish_no_clobber,
    absorb_duplicate,
    check_duplicate,
    folder_component,
    pace_wait,
    safe_ensure_dir,
    sanitize_filename,
)
from workers import BaseWorker, normalize_tags, str_field

API = "https://api.anime-pictures.net/api/v3"
PER_PAGE = 80
# same allowlist as danbooru; avif is only a watcher preview format
# (core/watchers/anime_dl.py), never a handled download ext
_ALLOWED_EXTS = {"jpg", "jpeg", "png", "gif", "webp", "mp4", "webm"}


def _norm_ext(file_url):
    """Allowlisted ext from a file_url, else "" — query/fragment and case
    must not smuggle an exe/html/svg past (or hide a real jpg)."""
    clean = file_url.split("?", 1)[0].split("#", 1)[0]
    base = clean.rsplit("/", 1)[-1]
    ext = base.rsplit(".", 1)[-1].lower() if "." in base else ""
    return ext if ext in _ALLOWED_EXTS else ""


def _exclude_norm(name):
    return re.sub(r"\s+", " ", name.replace("_", " ")).strip().lower()


def _valid_post_id(pid):
    # bool is an int subclass — True must not become post 1 in a URL
    return (isinstance(pid, int) and not isinstance(pid, bool)) or (
        isinstance(pid, str) and pid.isdigit())


def _detail_tags(detail):
    """(names, artists, characters, copyrights, metadata, general) from a
    detail payload; any malformed level yields no tags instead of raising
    (the caller fail-closes exclusions on an empty name list)."""
    artists, characters, copyrights, metadata_tags, general = [], [], [], [], []
    raw = detail.get("tags")
    if not isinstance(raw, list):
        return [], artists, characters, copyrights, metadata_tags, general
    for t in raw:
        if not isinstance(t, dict):
            continue
        info = t.get("tag")
        if not isinstance(info, dict):
            continue
        name = info.get("tag")
        if not isinstance(name, str) or not name:
            continue
        # ponytail: API tags use underscores — show spaces everywhere
        name = name.replace("_", " ")
        kind = info.get("type", 0)
        if kind == 4: artists.append(name)
        elif kind == 1: characters.append(name)
        elif kind == 5: copyrights.append(name)
        elif kind == 7: metadata_tags.append(name)
        else: general.append(name)
    artists, characters, copyrights, metadata_tags, general = (
        normalize_tags(artists), normalize_tags(characters),
        normalize_tags(copyrights), normalize_tags(metadata_tags),
        normalize_tags(general))
    names = artists + characters + copyrights + metadata_tags + general
    return names, artists, characters, copyrights, metadata_tags, general


def _dl_url(file_url):
    # quote each path segment (keep '/') so spaces/# in a hostile or odd
    # file_url can't reshape the URL; a real query string rides along raw
    path, _, query = file_url.split("#", 1)[0].partition("?")
    # drop any scheme/host and dot segments a hostile file_url carries:
    # only a plain relative picture path may ride onto our fixed host
    path = "/".join(seg for seg in path.lstrip("/").split("/")
                    if seg not in ("", ".", ".."))[:512]
    query = query[:512] if all(c not in query for c in " \t\r\n") else "" 
    url = f"https://api.anime-pictures.net/pictures/download_image/{quote(path, safe='/')}"
    return f"{url}?{query}" if query else url


class _RateLimiter:
    """Space callers at per_sec; thread-safe (requests run in to_thread)."""
    def __init__(self, per_sec):
        self.interval = 1.0 / per_sec
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self):
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next)
            self._next = slot + self.interval
        delay = slot - now
        if delay > 0:
            time.sleep(delay)


# ponytail: _SITE_RATE holds anime-pictures' own 4 req/s cap; pace_wait adds
# the shared ISP budget (Settings → req_rate_limit) every other worker uses
_SITE_RATE = _RateLimiter(4)


def _rate_limit_session(session, rate=_SITE_RATE):
    """Wrap session.get so every request this worker makes passes the limiter.

    Also serializes request initiation: the curl session is shared by
    the 4 download threads and the scraper, and curl_cffi sessions are
    not thread-safe (cookie jar / header state). Streaming bodies
    still read concurrently."""
    raw_get = session.get
    lock = threading.RLock()

    def get(*args, **kwargs):
        rate.wait()
        pace_wait()
        with lock:
            return raw_get(*args, **kwargs)

    session.get = get
    return session

class AnimeDlWorker(BaseWorker):
    def __init__(self, tag, amount, net_config, exclusions=None):
        super().__init__("anime_dl", "AnimePictures", amount, net_config)
        self.tag = str(tag or "").strip().lower()
        toks = self.tag.split()
        # site search has no '-' operator (live: "-x" is just ANDed as "x")
        # — dashes are stripped from the query and filtered client-side
        # lstrip('-'): "--explicit" is the same exclusion as "-explicit"
        self.exclude_tags = [t.lstrip('-') for t in toks
                             if t.startswith('-') and t.lstrip('-')]
        for t in exclusions if isinstance(exclusions, (list, tuple, set)) else []:
            t = str(t).strip().lstrip('-')
            if t and t not in self.exclude_tags:
                self.exclude_tags.append(t)
        self._exclude_norm = {_exclude_norm(t) for t in self.exclude_tags}
        self.tag = " ".join(t for t in toks if not t.startswith('-'))
        self.tag_slug = folder_component(self.tag, fallback="anime_pictures")
        self.tag_dir = os.path.join(self.site_root, self.tag_slug)
        safe_ensure_dir(self.tag_dir)

        self.curl_session: Any = None
        # filename -> detail md5, so the custom download can verify the
        # bytes it actually got (the queue tuple carries no source_md5)
        self._expected_md5 = {}

    def _excluded(self, tag_names):
        if not self._exclude_norm:
            return False
        # fail closed: exclusions set but no tags readable for this post
        # means we cannot prove it is clean — skip, never download blind
        if not tag_names:
            return True
        return any(_exclude_norm(n) in self._exclude_norm for n in tag_names)

    # rating rides the base queue tuple (always None here) — arity must match
    async def _async_download_file(self,
        url,
        filepath,
        filename,
        tags_list,
        artists,
        file_size=0,
        characters=None,
        copyrights=None,
        metadata_tags=None,
        outfits=None,
        groups=None,
        hair=None,
        eyes=None,
        rating=None,
        prefetched=None):
        if self.stop_event.is_set():
            self.enqueued_count -= 1
            return False

        safe_ensure_dir(os.path.dirname(filepath))
        part_path = filepath + ".part"
        expected_md5 = self._expected_md5.pop(filename, "")
        if not (isinstance(expected_md5, str)
                and re.fullmatch(r"[0-9a-fA-F]{32}", expected_md5)):
            expected_md5 = ""

        for attempt in range(self.dl_retries):
            published = False
            try:
                # first attempt stays quiet — [SUCCESS]/[FAILED] report the
                # outcome; only retries earn a log line
                if attempt:
                    self.log(f"Downloading {filename} (attempt {attempt + 1}/{self.dl_retries})...")
                # stream to .part so the progress bar moves while bytes
                # arrive, hashing incrementally in the same thread —
                # the old path re-read the whole .part afterwards
                # (hash_file) to compute the same digests. curl
                # re-raises mid-stream failures from iter_content, so
                # a truncated body can't pass silently
                loop = asyncio.get_running_loop()
                resp = await await_thread(
                    get_following_validated_redirects,
                    self.curl_session.get,
                    url,
                    resolve=not self.net_config.get("use_proxy"),
                    # stream mode: curl_cffi maps the tuple's second value to
                    # the LOW_SPEED stall bound — a dead stream can't hang 10m
                    timeout=(10, 30),
                    stream=True,
                    headers={"Referer": "https://anime-pictures.net/"}
                )
                if resp.status_code != 200:
                    resp.close()
                    raise RuntimeError(f"HTTP {resp.status_code}")
                try:
                    total = max(0, int(resp.headers.get("Content-Length")
                                       or resp.headers.get("content-length")
                                       or 0))
                except Exception:
                    total = 0
                # an encoded body legitimately differs from Content-Length
                # (which counts wire bytes) — only verify unencoded bodies
                encoded = bool(resp.headers.get("Content-Encoding")
                               or resp.headers.get("content-encoding"))

                def _stream_body(resp=resp, total=total, loop=loop):
                    got = 0
                    digests = {algo: hashlib.new(algo)
                               for algo in ("md5", "sha1", "sha256")}
                    try:
                        with open_no_follow(part_path) as f:
                            # curl ignores chunk_size and picks its own chunking
                            for chunk in resp.iter_content():
                                if not chunk:
                                    continue
                                if self.stop_event.is_set():
                                    break
                                got += len(chunk)
                                if got > MAX_DOWNLOAD_BYTES:
                                    raise RuntimeError(
                                        f"download exceeds {MAX_DOWNLOAD_BYTES} bytes")
                                f.write(chunk)
                                for digest in digests.values():
                                    digest.update(chunk)
                                now = time.monotonic()
                                if total and now - self._last_progress_emit >= 0.2:
                                    self._last_progress_emit = now
                                    self._inflight[filepath] = got / total
                                    loop.call_soon_threadsafe(self._emit_progress)
                    finally:
                        resp.close()
                    return got, {algo: d.hexdigest()
                                 for algo, d in digests.items()}

                got, generated = await await_thread(_stream_body)
                if got <= 1000:
                    raise RuntimeError(f"file too small ({got} bytes)")
                if total and not encoded and got != total:
                    raise RuntimeError(
                        f"truncated download ({got} of {total} bytes)")

                if self.stop_event.is_set():
                    if os.path.exists(part_path): os.remove(part_path)
                    self.enqueued_count -= 1
                    return False

                # persistent perceptual-hash dedup (see core/shared.py); all
                # formats of the bytes just served are the site's own hashes
                if expected_md5 and generated["md5"] != expected_md5.lower():
                    # wrong bytes for this post — fail (and retry) rather
                    # than filing them under this post's name/tags
                    raise RuntimeError("md5 mismatch with post detail")
                if not publish_no_clobber(part_path, filepath):
                    if os.path.exists(part_path): os.remove(part_path)
                    self.enqueued_count -= 1
                    self.skipped_count += 1
                    return False
                published = True
                dup = await await_thread(check_duplicate, filepath, self.name,
                                              source_md5=generated["md5"],
                                              generated_hashes=generated)
                if dup is not None and dup.is_duplicate:
                    try:
                        os.remove(filepath)
                    except OSError:
                        pass
                    self.enqueued_count -= 1
                    self.duplicate_count += 1
                    await await_thread(self._remember_filename, filename)
                    await await_thread(absorb_duplicate, dup, self.name, tags_list,
                                            artists, characters, copyrights,
                                            metadata_tags, outfits, groups, hair, eyes)
                    return False

                return await self._finish_download(
                    filepath, filename, url, generated["md5"], tags_list,
                    artists, characters, copyrights, metadata_tags, outfits,
                    groups, hair, eyes, rating, dup)

            except Exception as e:
                if published:
                    self.enqueued_count -= 1
                    self.log(f"[FAILED] {filename}: post-download step "
                             f"failed ({e}); file kept.")
                    self.failed_count += 1
                    return False
                if self.stop_event.is_set():
                    self.enqueued_count -= 1
                    break
                over_cap = "download exceeds" in str(e)
                if attempt < self.dl_retries - 1 and not over_cap:
                    await self._sleep_or_stop(2)
                else:
                    self.enqueued_count -= 1
                    self.failed_count += 1
                    err_msg = str(e).strip()
                    if not err_msg: err_msg = "Download failed"
                    self.log(f"[FAILED] {filename}: {err_msg}")
                    if over_cap:
                        break
        # a mid-stream failure leaves a partial .part behind (the old
        # buffered get never touched disk before the body was complete)
        if os.path.exists(part_path):
            try:
                os.remove(part_path)
            except OSError:
                pass
        return False

    def _fetch_child_tags(self):
        """Resolve this tag's id, then return its child sub-tags."""
        base = self.tag.split()[0] if self.tag else ""
        if not base:
            return []
        r = self.curl_session.get(f"{API}/tags", params={"tag": base, "lang": "en"}, timeout=20)
        if r.status_code != 200:
            return []
        data = response_json(r)
        tags = data.get("tags") if isinstance(data, dict) else None
        hits = [t for t in tags if isinstance(t, dict)
                and str_field(t, "tag").lower() == base
                and _valid_post_id(t.get("id"))] if isinstance(tags, list) else []
        if not hits:
            return []
        r2 = self.curl_session.get(f"{API}/tags/{hits[0]['id']}/children", params={"lang": "en"}, timeout=20)
        if r2.status_code != 200:
            return []
        data2 = response_json(r2)
        tags2 = data2.get("tags") if isinstance(data2, dict) else None
        kind = {1: "character", 4: "artist", 5: "copyright", 7: "metadata"}
        return [{"name": t["tag"].replace("_", " "), "count": t.get("num_pub", t.get("num", 0)),
                 "kind": kind.get(cast(int, t.get("type")), "tag")}
                for t in tags2
                if isinstance(t, dict) and str_field(t, "tag")] \
            if isinstance(tags2, list) else []

    async def scraper_task(self):
        self.log(f"Initializing worker for tag: '{self.tag}'")
        if not self.tag:
            # exclusion-only/empty query would download the whole feed
            # minus the excluded tags — never what the user asked for
            self.log("No positive tag given (only exclusions/empty) — "
                     "not downloading the whole feed.")
            return

        # Init curl session
        s = curl_requests.Session()
        s.impersonate = "chrome131"
        if self.net_config.get("use_proxy"):
            p = self.net_config.get("proxy_url", "")
            s.proxies = {"http": p, "https": p}
        s.cookies.set("time_zone", "UTC", domain=".anime-pictures.net")
        s.cookies.set("sitelang", "en", domain=".anime-pictures.net")
        self.curl_session = _rate_limit_session(s)

        # ponytail: list child sub-tags once so the user can search them
        # standalone — same pattern as the zerochan worker
        try:
            kids = await await_thread(self._fetch_child_tags)
            for k in kids:
                self.log(f"🔖 Sub-tag: '{k['name']}' — {k['count']} entries "
                         f"(search '{k['name']}' to download)")
        except Exception as e:
            self.log(f"Sub-tag listing skipped: {e}")

        need = self.amount or 200
        collected = 0
        page = 0
        dead_rounds = 0

        while collected < need and not self.stop_event.is_set():
            round_start = collected
            params = {"page": page, "limit": PER_PAGE, "search_tag": self.tag, "lang": "en"}
            data = None
            # transient list errors retry the same page (up to 3 retries)
            # instead of killing a long run on one 429/5xx blip
            for attempt in range(4):
                try:
                    r = await await_thread(self.curl_session.get, f"{API}/posts", params=params, timeout=30)
                    if r.status_code == 200:
                        data = response_json(r)
                        break
                    transient = r.status_code in (403, 429) or r.status_code >= 500
                    if transient and attempt < 3 and not self.stop_event.is_set():
                        wait = 30 if r.status_code in (403, 429) else 5
                        self.log(f"API Error: HTTP {r.status_code} — "
                                 f"retrying page {page} in {wait}s")
                        await self._sleep_or_stop(wait)
                        if self.stop_event.is_set():
                            break
                        continue
                    self.log(f"API Error: HTTP {r.status_code}")
                except Exception as e:
                    self.log(f"API Exception: {e}")
                break
            if data is None:
                break
            if not isinstance(data, dict) or not isinstance(data.get("posts"), list):
                self.log("API Error: malformed posts payload.")
                break

            posts = data["posts"]
            count = data.get("posts_count", 0)
            # bool is an int subclass — True is not a post count
            total_found = count if isinstance(count, int) \
                and not isinstance(count, bool) else 0

            if page == 0 and total_found > 0:
                self.log(f"Total valid items found: {total_found}")
                if self.amount > 0 and total_found < self.amount:
                    self.log(f"⚠️ Notice: You requested {self.amount} images, but only {total_found} exist for '{self.tag}'.")

            if not posts:
                self.log("No more posts found.")
                break

            sem = asyncio.Semaphore(6)

            # bind sem as a default arg — closures must not late-bind the loop variable
            async def fetch_detail(pid, sem=sem):
                async with sem:
                    if self.stop_event.is_set():
                        return None
                    try:
                        resp = await await_thread(
                            self.curl_session.get, f"{API}/posts/{pid}",
                            params={"lang": "en"}, timeout=30)
                        if resp.status_code != 200:
                            return None
                        detail = response_json(resp)
                        return detail if isinstance(detail, dict) else None
                    except Exception as e:
                        self.log(f"Failed to get details for post {pid}: {e}")
                        return None

            async def fetch_one(pid):
                return pid, await fetch_detail(pid)

            # only int/digit ids reach the detail URL — a hostile id must
            # not reshape the path
            pending = {asyncio.create_task(fetch_one(p["id"]))
                       for p in posts
                       if isinstance(p, dict) and _valid_post_id(p.get("id"))}
            try:
                while pending and not self.stop_event.is_set() and collected < need:
                    done, pending = await asyncio.wait(
                        pending, return_when=asyncio.FIRST_COMPLETED)
                    for fut in done:
                        # the wait() condition only guards the round, so a whole
                        # batch of finished details could blow past the amount
                        if collected >= need:
                            break
                        if fut.cancelled():
                            continue
                        try:
                            post_id, detail = fut.result()
                        except Exception as e:
                            self.log(f"Detail task failed: {e}")
                            continue
                        if not detail:
                            continue
                        # backstop: one malformed post skips, never kills
                        # the run (the guards below should catch it first)
                        filename = ""
                        try:
                            detail_id = detail.get("id")
                            if detail_id is not None \
                                    and str(detail_id) != str(post_id):
                                continue
                            file_url = str_field(detail, "file_url")
                            ext = _norm_ext(file_url)
                            if not ext:
                                continue
                            names, artists, characters, copyrights, \
                                metadata_tags, general = _detail_tags(detail)
                            if self._excluded(names):
                                continue
                            filename = sanitize_filename(f"{self.tag_slug}_{post_id}.{ext}", fallback=f"anime_{post_id}.jpg")
                            filepath = os.path.join(self.tag_dir, filename)
                            md5 = detail.get("md5")
                            if isinstance(md5, str) and md5:
                                self._expected_md5[filename] = md5
                            if await self.enqueue_download(_dl_url(file_url),
                                filepath,
                                filename,
                                general,
                                artists,
                                characters,
                                copyrights,
                                metadata_tags,
                                source_md5=detail.get("md5")):
                                collected += 1
                            else:
                                self._expected_md5.pop(filename, None)
                        except Exception as e:
                            self._expected_md5.pop(filename, None)
                            self.log(f"Post {post_id} skipped: {e}")
                            continue
            finally:
                for t in pending:
                    if not t.done():
                        t.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)

            # stagnation guard (see nekosapi): a page that adds nothing
            # three rounds running means the rest is duplicates/filtered
            if collected == round_start:
                dead_rounds += 1
                if dead_rounds >= 3:
                    self.log("No new images added in 3 rounds — stopping.")
                    break
            else:
                dead_rounds = 0
            if collected >= need or not posts: break
            page += 1
            if not self.stop_event.is_set():
                await self._sleep_or_stop(self.anti_ban_pause)

        # ponytail: stopped runs wind down late — never paint summaries over the next run
        if self.stop_event.is_set():
            return
        self.finish_summary(collected, enqueued=True)


def worker_anime_dl(tag, amount, net_config, exclusions=None):
    AnimeDlWorker(tag, amount, net_config, exclusions).run()
