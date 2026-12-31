
# Adapted from gallery-dl (https://github.com/mikf/gallery-dl)
# Original: gallery_dl/extractor/pixiv.py  |  gallery_dl/text.py
#           gallery_dl/extractor/common.py  |  gallery_dl/util.py
# Copyright 2014-2026 Mike Fährmann
#
# gallery-dl is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 2 of the License, or
# (at your option) any later version.
#
# This file is part of RemGodCatcher, which incorporates GPL-2.0 licensed
# code from gallery-dl. See LICENSE for details.
#
# Modifications: adapted to BaseDownloader pattern, removed gallery-dl
# CLI/config/Job/postprocessor machinery, switched to the shared session
# proxy/TLS framework, added ugoira-to-GIF conversion via Pillow.

import asyncio
import hashlib
import io
import os
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timezone
from urllib.parse import parse_qsl

import requests
from PIL import Image

from core.pixiv_notify import _log_token_hint  # token steps, logged once per app run
from core.shared import (
    await_thread,
    get_following_validated_redirects,
    absorb_duplicate,
    check_duplicate,
    folder_component,
    media_subdir,
    pace_session,
    publish_no_clobber,
    safe_ensure_dir,
    sanitize_filename,
)
from workers import BaseWorker
from core.fastjson import response_json

CLIENT_ID = "MOBrBDS8blbauoSck0ZfDbtuzpyT"
CLIENT_SECRET = "lsACyCD94FhDUtGTXi3QzcFE2uU1hqtDaKeqrdwj"
HASH_SECRET = "28c1fdd170a5204386cb1313c7077b34f83e4aaf4aa829ce78c231e05b0bae2c"
RATING_CODES = {0: "General", 1: "R18", 2: "R18G"}
# gallery-canonical rating per x_restrict — R18 is pixiv's questionable tier
RATING_CANON = {0: "safe", 1: "questionable", 2: "explicit"}

# booru rating token -> allowed pixiv x_restrict values; mirrors
# core/watchers/pixiv.py X_BY_CODE (s is still all-ages on pixiv, q is
# R-18, e covers R-18G since the shared rating box has no separate code)
_X_BY_TOKEN = {
    "g": {0}, "general": {0}, "safe": {0},
    "s": {0}, "sensitive": {0},
    "q": {1}, "questionable": {1}, "r18": {1},
    "e": {1, 2}, "explicit": {1, 2},
    "r18g": {2},
}
_IMAGE_EXTS = {"jpg", "jpeg", "png", "gif", "webp"}


def _allowed_x_restrict(rating):
    """Union of every rating token ("rating:g", "rating:r18", comma/space
    separated). Empty = all; typed-but-none-recognized = empty set
    (fail closed, match nothing) — the old last-token logic let a
    trailing space or unknown word open the filter to everything."""
    if not isinstance(rating, str):
        rating = "" if rating is None else str(rating)
    toks = [t.rsplit(":", 1)[-1] for t in rating.lower().replace(",", " ").split() if t]
    if not toks:
        return {0, 1, 2}
    allowed = set()
    for t in toks:
        allowed |= _X_BY_TOKEN.get(t, set())
    return allowed


def _url_ext(url):
    """Extension from a URL with fragment+query stripped first, so
    "x.jpg?token=.php" cannot steer the saved filename."""
    basename = url.split("#", 1)[0].split("?", 1)[0].rstrip("/").split("/")[-1]
    return basename.rpartition(".")[2].lower() if "." in basename else ""


class PixivAppAPI:
    """Minimal Pixiv App API (adapted from gallery-dl PixivAppAPI)."""

    def __init__(self, session, log_fn, refresh_token, stop_event=None):
        self.session = session
        self.log = log_fn
        self.refresh_token = refresh_token
        self.stop_event = stop_event
        self.user = None
        self._token = None
        self._token_expires = 0
        # login() mutates session.headers["Authorization"] while other
        # threads may be mid-_call/ugoira on the same session
        self._login_lock = threading.Lock()
        self.session.headers.update({
            "App-OS": "ios",
            "App-OS-Version": "16.7.2",
            "App-Version": "7.19.1",
            "User-Agent": "PixivIOSApp/7.19.1 (iOS 16.7.2; iPhone12,8)",
            "Referer": "https://app-api.pixiv.net/",
        })

    def login(self):
        with self._login_lock:
            self._login_locked()

    def _login_locked(self):
        now = time.time()
        if self._token and now < self._token_expires:
            return
        if not self.refresh_token:
            _log_token_hint()
            raise ValueError("PIXIV_REFRESH_TOKEN missing — Settings → Pixiv → 'Get login URL' → log in → paste the code from Network 'callback?state=...' "
                "→ 'Get token'")

        self.log("Refreshing access token")
        url = "https://oauth.secure.pixiv.net/auth/token"
        data = {
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "grant_type": "refresh_token",
            "refresh_token": self.refresh_token,
            "get_secure_url": "1",
        }
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        headers = {
            "X-Client-Time": ts,
            "X-Client-Hash": hashlib.md5(
                (ts + HASH_SECRET).encode()).hexdigest(),
        }
        # no redirects on the token POST: a 30x must not replay the
        # refresh token to wherever Location points
        resp = self.session.post(url, data=data, headers=headers, timeout=30,
                                 allow_redirects=False)
        if resp.status_code >= 400:
            # status only — never log raw response bodies verbatim
            self.log(f"Auth failed: HTTP {resp.status_code}")
            _log_token_hint()
            raise ValueError("Invalid refresh token — get a new one in Settings → Pixiv (steps above / in the pixiv log)")

        try:
            payload = response_json(resp)
        except Exception:
            payload = None
        body = payload.get("response") if isinstance(payload, dict) else None
        token = body.get("access_token") if isinstance(body, dict) else None
        if not isinstance(token, str) or not token:
            self.log("Auth failed: unexpected token response")
            _log_token_hint()
            raise ValueError("Invalid refresh token — get a new one in Settings → Pixiv (steps above / in the pixiv log)")
        user = body.get("user")
        self.user = user if isinstance(user, dict) else {}
        self._token = token
        self._token_expires = now + 3300
        self.session.headers["Authorization"] = f"Bearer {self._token}"
        name = self.user.get("name")
        self.log(f"Logged in as {name if isinstance(name, str) and name else '?'}")

    def _call(self, endpoint, params=None):
        url = "https://app-api.pixiv.net" + endpoint
        rate_strikes = 0

        def rate_limited():
            # stop_event-aware 300s wait — a blocking time.sleep(300) here
            # made stop take up to 5 min; 3 strikes and we give up for good
            nonlocal rate_strikes
            rate_strikes += 1
            if rate_strikes > 3:
                raise RuntimeError("Pixiv rate limited repeatedly — giving up.")
            self.log("Rate limited - waiting 300s")
            deadline = time.time() + 300
            while time.time() < deadline:
                if self.stop_event is not None and self.stop_event.is_set():
                    return True
                time.sleep(5)
            return False

        retried_auth = False
        while True:
            self.login()
            resp = self.session.get(url, params=params, timeout=30)
            if resp.status_code in (403, 429):
                if rate_limited():
                    return {}
                continue
            if resp.status_code == 401 and not retried_auth:
                # access token expired/revoked mid-run: clear it and
                # re-login once instead of failing the whole scan
                retried_auth = True
                with self._login_lock:
                    self._token = None
                    self._token_expires = 0
                    self.session.headers.pop("Authorization", None)
                continue
            resp.raise_for_status()
            data = response_json(resp)
            if not isinstance(data, dict):
                raise RuntimeError("Pixiv API error: unexpected payload")
            if "error" not in data:
                rate_strikes = 0
                return data
            err = data["error"]
            msg = (
                err.get("user_message") or err.get("message") or str(err)
                if isinstance(err, dict) else str(err))
            if "rate limit" in msg.lower():
                if rate_limited():
                    return {}
                continue
            raise RuntimeError(f"Pixiv API error: {msg}")

    def ugoira_meta(self, illust_id):
        data = self._call("/v1/ugoira/metadata",
                          {"illust_id": str(illust_id)})
        meta = data.get("ugoira_metadata") if isinstance(data, dict) else None
        return meta if isinstance(meta, dict) else {}


_UGOIRA_MAX_FRAMES = 300
_UGOIRA_MAX_SIDE = 720
_UGOIRA_MAX_ZIP_BYTES = 200 * 1024 * 1024
_UGOIRA_MAX_ENTRY_BYTES = 50 * 1024 * 1024
_UGOIRA_MAX_PIXELS = 4096 * 4096


def _encode_ugoira(resp, frames, gif_path, stop_event=None):
    # Every frame is decoded and held until the GIF is written, so bound the
    # total pixels: a 200-frame 3000px ugoira would otherwise take ~14 GB of
    # RGBA frames and OOM the whole app. GIFs are preview-sized anyway.
    # The zip itself streams to a temp file first — resp.content would hold
    # the whole archive in RAM before the frame cap ever applies.
    if not isinstance(frames, list):
        return False
    frame_images = []
    delays = []
    tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    tmp_path = tmp.name
    try:
        total = 0
        with tmp:
            if hasattr(resp, "iter_content"):
                for chunk in resp.iter_content(1 << 20):
                    if stop_event is not None and stop_event.is_set():
                        return False
                    if chunk:
                        total += len(chunk)
                        if total > _UGOIRA_MAX_ZIP_BYTES:
                            return False
                        tmp.write(chunk)
            elif getattr(resp, "content", None):
                if len(resp.content) > _UGOIRA_MAX_ZIP_BYTES:
                    return False
                tmp.write(resp.content)
        with zipfile.ZipFile(tmp_path) as zf:
            names = set(zf.namelist())
            for f in frames:
                if len(frame_images) >= _UGOIRA_MAX_FRAMES:
                    break
                if stop_event is not None and stop_event.is_set():
                    return False
                if not isinstance(f, dict):
                    continue
                fname = f.get("file")
                delay = f.get("delay", 50)
                if not isinstance(delay, (int, float)) or isinstance(delay, bool) or delay <= 0:
                    delay = 50
                if not isinstance(fname, str) or not fname or fname not in names:
                    continue
                try:
                    # per-entry cap: a zip bomb entry must not expand
                    # unbounded into RAM via zf.read
                    if zf.getinfo(fname).file_size > _UGOIRA_MAX_ENTRY_BYTES:
                        continue
                    img = Image.open(io.BytesIO(zf.read(fname)))
                    try:
                        # pixel cap checked from the header, before load
                        if img.width * img.height > _UGOIRA_MAX_PIXELS:
                            continue
                        img.thumbnail((_UGOIRA_MAX_SIDE, _UGOIRA_MAX_SIDE))
                        frame_images.append(img.convert("RGBA"))
                        delays.append(delay)
                    finally:
                        img.close()
                except Exception:
                    continue
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass

    if not frame_images:
        return False
    frame_images[0].save(
        gif_path,
        save_all=True,
        append_images=frame_images[1:],
        duration=delays,
        loop=0,
    )
    return True


class PixivWorker(BaseWorker):
    def __init__(self, tag, amount, rating, exclusions, net_config, exclude_ai=False):
        super().__init__("pixiv", "Pixiv", amount, net_config)
        self.raw_tag = str(tag or "").strip()
        self.exclude_ai = exclude_ai
        self.rating_filter = rating
        self.rating_allowed = _allowed_x_restrict(rating)
        self.exclusions = exclusions if isinstance(exclusions, list) else []
        token = net_config.get("pixiv_refresh_token") if isinstance(net_config, dict) else None
        self.refresh_token = token if isinstance(token, str) and token else os.getenv("PIXIV_REFRESH_TOKEN", "")
        self._api = None

        self.api_session = requests.Session()
        p = self.net_config.get("proxy_url") if self.net_config.get("use_proxy") else None
        if isinstance(p, str) and p.strip():
            self.api_session.proxies = {"http": p, "https": p}
        # shared parser: a stray "false" string must not become verify=True
        # by bool() accident, nor junk spellings disable verification
        self.api_session.verify = self._verify_tls()
        # login/_call/ugoira zip all funnel through this session — pace it
        pace_session(self.api_session)

        self.exclude_manga = "-manga" in self.exclusions
        self.only_ugoira = "-image" in self.exclusions and "-ugoira" not in self.exclusions
        self.only_images = "-ugoira" in self.exclusions and "-image" not in self.exclusions

        if ":" in self.raw_tag and not self.raw_tag.startswith("http"):
            self.mode, self.value = self.raw_tag.split(":", 1)
        else:
            self.mode = "artworks"
            self.value = self.raw_tag
        # pixiv search has no '-' exclusion (word is a plain tag AND) —
        # strip dashes from the query, drop matching works client-side
        self.exclude_tags = []
        if self.mode == "search":
            words = self.value.split()
            self.exclude_tags = [w[1:].lower() for w in words
                                 if w.startswith("-") and w[1:]]
            kept = " ".join(w for w in words if not w.startswith("-"))
            if self.exclude_tags:
                self.value = kept  # may be "": exclusion-only search
        safe_mode = folder_component(self.mode, fallback="artworks")
        safe_value = folder_component(self.value, fallback="pixiv")
        self.tag_dir = os.path.join(self.site_root, safe_mode, safe_value)
        safe_ensure_dir(self.tag_dir)

    def _api_instance(self):
        if self._api is None:
            self._api = PixivAppAPI(self.api_session, self.log, self.refresh_token, self.stop_event)
        return self._api

    async def scraper_task(self):
        self.log(f"Pixiv mode: {self.mode}, value: {self.value}")
        api = self._api_instance()
        need = self.amount or 0

        if self.mode == "bookmark":
            endpoint, params = "/v1/user/bookmarks/illust", {"user_id": str(self.value), "restrict": "public"}
        elif self.mode == "search":
            endpoint, params = "/v1/search/illust", {"word": self.value, "sort": "date_desc",
                                                     "search_target": "partial_match_for_tags"}
        elif self.mode == "ranking":
            endpoint, params = "/v1/illust/ranking", {"mode": self.value}
        else:
            endpoint, params = "/v1/user/illusts", {"user_id": str(self.value)}

        collected = 0
        page = 0
        max_pages = 100
        no_new_pages = 0
        while (need == 0 or collected < need) and not self.stop_event.is_set() and page < max_pages:
            data = None
            try:
                # ponytail: 3 attempts — a transient API blip must not kill
                # a whole 50-item run; auth ValueError stays fatal
                for attempt in range(3):
                    try:
                        data = await await_thread(api._call, endpoint, params)
                        break
                    except ValueError as e:
                        self.log(f"Auth error: {e}")
                        return
                    except Exception as e:
                        if attempt == 2:
                            self.log(f"API error: {e}")
                            return
                        self.log(f"API error (attempt {attempt + 1}/3): {e}")
                        await self._sleep_or_stop(2 * (attempt + 1))
            except Exception as e:
                self.log(f"API error: {e}")
                return

            raw_works = data.get("illusts") if isinstance(data, dict) else None
            works = ([w for w in raw_works if isinstance(w, dict)]
                     if isinstance(raw_works, list) else [])
            if not works:
                self.log("No more posts found.")
                break
            # stop when the tag has nothing left this run doesn't already
            # have: two consecutive pages that added zero new images mean
            # the rest is duplicates — don't page through all of them
            page_new = 0
            # page-local index: `collected < len(works)` compared the RUNNING
            # total against one page's size, so pacing stopped entirely after
            # page 1 and later pages downloaded with no anti-ban pause
            for page_i, work in enumerate(works):
                if self.stop_event.is_set() or (need and collected >= need):
                    break
                # pass the running headroom down: a 40-page manga work must
                # not march past the quota on its own file list
                try:
                    added = await self._process_work(
                        work, (need - collected) if need else 0)
                    collected += added
                    page_new += added
                except Exception as e:
                    # one malformed work must not kill the whole scan
                    wid = work.get("id") if isinstance(work, dict) else None
                    self.log(f"Skipped malformed work {wid}: {e}")
                    continue
                if page_i + 1 < len(works) and (need == 0 or collected < need):
                    await self._sleep_or_stop(self.anti_ban_pause)
            if need and collected >= need:
                break
            if page_new == 0:
                no_new_pages += 1
                if no_new_pages >= 2:
                    self.log("No new images left for this tag — stopping (rest are duplicates).")
                    break
            else:
                no_new_pages = 0
            nxt = data.get("next_url") if isinstance(data, dict) else None
            if not isinstance(nxt, str) or not nxt:
                break
            # whitelist pagination keys only, merged over the current
            # params: a hostile next_url must not retarget the query
            # (user_id/word/...) or smuggle extra params into the API call
            qs = nxt.partition("?")[2].partition("#")[0]
            new_params = dict(params)
            for k, v in parse_qsl(qs, keep_blank_values=True):
                if k in ("offset", "max_bookmark_id"):
                    new_params[k] = v
            if new_params == params:
                break
            params = new_params
            page += 1
            if not self.stop_event.is_set():
                await self._sleep_or_stop(self.anti_ban_pause)

        # ponytail: stopped runs wind down late — never paint summaries over the next run
        if self.stop_event.is_set():
            return
        self.finish_summary(collected, enqueued=True)

    async def _process_work(self, work, allowance=0):
        """allowance = running headroom (0 = unlimited) for the per-file loop."""
        if not isinstance(work, dict):
            return 0
        work_id = work.get("id")
        if isinstance(work_id, bool) or not isinstance(work_id, (int, str)) or not work_id:
            return 0

        if self.exclude_ai and work.get("illust_ai_type") == 2:
            self.log(f"Skipped AI-generated illust {work_id}")
            return 0

        if self.exclude_manga and work.get("type") == "manga":
            return 0

        raw_tags = work.get("tags")
        tags = [t["name"] for t in raw_tags
                if isinstance(t, dict) and isinstance(t.get("name"), str)] \
            if isinstance(raw_tags, list) else []
        if self.exclude_tags and any(t.lower() in self.exclude_tags
                                     for t in tags):
            return 0
        if "-ai" in self.exclusions or "ai" in self.exclusions:
            if any(tag in ("ai_generated", "ai") for tag in tags):
                return 0

        # missing/invalid x_restrict fails closed (deliberate: it used to
        # default to general/"safe", leaking unrated works into Safe runs)
        x_restrict = work.get("x_restrict")
        if (isinstance(x_restrict, bool) or not isinstance(x_restrict, int)
                or x_restrict not in (0, 1, 2)):
            return 0
        if x_restrict not in self.rating_allowed:
            return 0

        user = work.get("user")
        if not isinstance(user, dict):
            user = {}
        uname = user.get("name")
        artists = [uname] if user.get("id") and isinstance(uname, str) and uname else []

        files = self._extract_files(work)
        if not files:
            return 0

        is_u = work.get("type") == "ugoira"

        if self.only_ugoira and not is_u:
            return 0
        if self.only_images and is_u:
            return 0

        count = 0
        if is_u and "-ugoira" in self.exclusions:
            return 0
        # ugoira output is a GIF, so -gif excludes it too
        if is_u and "-gif" in self.exclusions:
            return 0

        for file_info in files:
            if self.stop_event.is_set(): break
            if 0 < allowance <= count: break

            url = file_info["url"]
            ext = file_info.get("ext")
            if ext == "gif" and "-gif" in self.exclusions:
                continue
            if ext in ("mp4", "webm", "mov") and "-video" in self.exclusions:
                continue
            num = file_info.get("num", 0)
            suffix = f"_p{num:02}" if num > 0 else ""
            filename = sanitize_filename(f"{work_id}{suffix}.{ext}", fallback=f"pixiv_{work_id}{suffix}.{ext}")

            rating_label = folder_component(RATING_CODES[x_restrict], fallback="Unknown")
            # ugoira zips become .gif below — route them with the gif, not the zip
            rating_dir = os.path.join(self.tag_dir, rating_label,
                                      "Gifs" if is_u else media_subdir(str(ext or "")))
            safe_ensure_dir(rating_dir)
            filepath = os.path.join(rating_dir, filename)

            if is_u and ext == "zip":
                ok = await self._process_ugoira(work_id, tags, artists, rating_dir,
                                                RATING_CANON[x_restrict])
                if ok: count += 1
                continue

            if await self.enqueue_download(url, filepath, filename,
                                           tags, artists,
                                           rating=RATING_CANON[x_restrict]):
                count += 1

        return count

    def _extract_files(self, work):
        """Extract file URLs from a work. Adapted from
        PixivExtractor._extract_files."""
        if not isinstance(work, dict):
            return []
        mp = work.get("meta_pages")
        ms = work.get("meta_single_page")
        if not isinstance(ms, dict):
            ms = {}

        if isinstance(mp, list) and mp:
            result = []
            for img in mp:
                if not isinstance(img, dict):
                    continue
                urls = img.get("image_urls")
                url = urls.get("original") if isinstance(urls, dict) else None
                if not isinstance(url, str) or not url:
                    continue
                ext = _url_ext(url)
                if ext not in _IMAGE_EXTS:
                    continue
                result.append({"url": url, "ext": ext, "num": len(result)})
            return result

        url = ms.get("original_image_url")
        if not isinstance(url, str) or not url:
            image_urls = work.get("image_urls")
            url = image_urls.get("original") if isinstance(image_urls, dict) else None
            if not isinstance(url, str) or not url:
                return []

        if work.get("type") == "ugoira":
            # zip only on the ugoira path (converted to GIF, never saved raw)
            return [{"url": url, "ext": "zip", "num": 0}]

        ext = _url_ext(url)
        if ext not in _IMAGE_EXTS:
            return []
        return [{"url": url, "ext": ext, "num": 0}]

    async def _process_ugoira(self, work_id, tags,
                              artists, rating_dir, rating):
        gif_name = sanitize_filename(f"{work_id}.gif", fallback=f"pixiv_{work_id}.gif")
        gif_path = os.path.join(rating_dir, gif_name)
        # dupe pre-check before any fetch/encode: re-encoding over an
        # existing good GIF (then deleting it on a dedup verdict) lost it
        if (gif_name in self.dl_history or gif_name in self.queued_items
                or os.path.exists(gif_path)):
            self.skipped_count += 1
            return False
        tmp_gif = None
        try:
            api = self._api_instance()
            meta = await await_thread(api.ugoira_meta, work_id)
            if not isinstance(meta, dict):
                meta = {}
            frames = meta.get("frames")
            if not isinstance(frames, list) or not frames:
                self.log(f"No frame data for ugoira {work_id}")
                return False

            zip_src = meta.get("originalSrc")
            if not isinstance(zip_src, str) or not zip_src:
                zip_urls = meta.get("zip_urls")
                zip_src = zip_urls.get("medium") if isinstance(zip_urls, dict) else None
            if not isinstance(zip_src, str) or not zip_src:
                self.log(f"No zip URL for ugoira {work_id}")
                return False

            self.log(f"Converting ugoira {work_id} -> GIF "
                     f"({len(frames)} frames)")

            # zip_src is API-supplied: SSRF-validate it and every redirect
            # hop, and strip the session Bearer (requests drops a header
            # set to None) — the token belongs to app-api.pixiv.net only.
            # resolve is derived from the actual proxy in effect, not
            # config intent: proxies={} means direct, so resolve-check.
            proxies = getattr(self.api_session, "proxies", None)
            has_proxy = (any(proxies.values()) if isinstance(proxies, dict)
                         else bool(proxies))
            resp = await await_thread(
                get_following_validated_redirects, self.api_session.get,
                zip_src, resolve=not has_proxy,
                stream=True, timeout=120,
                headers={"Referer": "https://www.pixiv.net/",
                         "Authorization": None})
            try:
                resp.raise_for_status()

                safe_ensure_dir(rating_dir)
                # encode to a temp file in the same dir; only os.replace
                # onto gif_path after the dedup verdict, so an existing
                # GIF is never overwritten or deleted by this run
                fd, tmp_gif = tempfile.mkstemp(
                    dir=rating_dir, prefix=f".{work_id}.", suffix=".tmp.gif")
                os.close(fd)

                if not await await_thread(
                        _encode_ugoira, resp, frames, tmp_gif, self.stop_event):
                    self.log(f"No frames extracted from ugoira {work_id}")
                    return False

                # persistent perceptual-hash dedup (see core/shared.py)
                dup = await await_thread(check_duplicate, tmp_gif, self.name, work_id)
                if dup is not None and dup.is_duplicate:
                    self.duplicate_count += 1
                    await await_thread(self._remember_filename, gif_name)
                    await await_thread(absorb_duplicate, dup, self.name, tags, artists)
                    return False

                # atomic no-clobber publish: an exists()-then-replace
                # pair clobbered a GIF that landed between the two
                if not publish_no_clobber(tmp_gif, gif_path):
                    self.skipped_count += 1
                    return False
                tmp_gif = None

                return await self._finish_download(
                    gif_path, gif_name, zip_src, None, tags, artists,
                    rating=rating, dup=dup)
            finally:
                try:
                    resp.close()
                except Exception:
                    pass

        except Exception as e:
            self.log(f"Ugoira conversion failed for {work_id}: {e}")
            return False
        finally:
            if tmp_gif:
                try:
                    os.unlink(tmp_gif)
                except OSError:
                    pass


def worker_pixiv(tag, amount, rating, exclusions, net_config, exclude_ai=False):
    worker = PixivWorker(tag, amount, rating, exclusions, net_config, exclude_ai)
    worker.run()
