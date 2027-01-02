import asyncio
import os

from workers import (
    INVALID_RATING,
    BaseWorker,
    folder_component,
    media_subdir,
    parse_rating_codes,
    safe_ensure_dir,
    sanitize_filename,
    http_url,
    normalize_tags,
    str_field,
)
from core.fastjson import aio_json
from core.shared import await_thread

API_BASE = "https://sankakuapi.com"

# canonical gallery rating per sankaku post rating code
RATING_CANON = {"s": "safe", "q": "questionable", "e": "explicit"}


class SankakuWorker(BaseWorker):
    def __init__(self, tag, amount, rating, exclusions, net_config):
        super().__init__("sankaku", "Sankaku", amount, net_config)
        self.original_tag = str(tag or "").strip().lower()
        self.rating = rating
        self.exclusions = exclusions if isinstance(exclusions, list) else []

        self.rating_map = {"s": "Safe", "q": "Questionable", "e": "NSFW"}
        code_of = {"rating:s": "s", "rating:q": "q", "rating:e": "e"}
        codes, invalid = parse_rating_codes(self.rating, code_of)
        # the dropdown collapses a full set to All — treat it the same defensively
        if len(codes) == len(self.rating_map):
            codes = []
        self.rating_allowed = {INVALID_RATING} if invalid else set(codes)
        self.rating_display = ", ".join(self.rating_map[c] for c in codes)

        self.api_tag = self.original_tag
        # ponytail: sankaku has no comma-OR in rating (verified live —
        # 'rating:s,rating:e' is ignored, 'rating:s rating:e' = last wins) —
        # a single rating goes server-side, multi is filtered locally
        if len(codes) == 1:
            self.api_tag = f"{self.original_tag} rating:{codes[0]}".strip()

        clean_tag = " ".join(t for t in self.original_tag.split() if not t.startswith('-'))
        # Prohibited characters (colon, slashes, etc.) are safely stripped
        self.safe_tag = folder_component(clean_tag, fallback="")
        self.tag_dir = os.path.join(self.site_root, self.safe_tag) if self.safe_tag else self.site_root
        safe_ensure_dir(self.tag_dir)

    async def _create_session(self):
        session = await super()._create_session()
        session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Referer": "https://www.sankakucomplex.com/",
        })

        access_token = (os.getenv("SANKA_ACCESS_TOKEN") or "").strip() or None
        sanka_login = (os.getenv("SANKA_LOGIN") or "").strip()
        sanka_password = os.getenv("SANKA_PASSWORD") or ""

        if not access_token and sanka_login and sanka_password:
            for login_url in (f"{API_BASE}/auth/token", "https://login.sankakucomplex.com/auth/token"):
                try:
                    async with session.post(login_url, json={"login": sanka_login, "password": sanka_password}) as r:
                        if r.ok:
                            data = await aio_json(r)
                            tok = data.get("token") or data.get("access_token") if isinstance(data, dict) else None
                            access_token = tok if isinstance(tok, str) else ""
                            if access_token:
                                self.log("Logged in via credentials")
                                break
                            self.log("Login response missing token")
                        else:
                            try:
                                err_body = await aio_json(r)
                                err_msg = err_body.get('error', str(r.status))
                            except Exception:
                                err_msg = str(r.status)
                            self.log(f"Login at {login_url.split('/')[2]}: {err_msg}")
                except Exception as e:
                    self.log(f"Login error at {login_url.split('/')[2]}: {e}")

        # Auth rides only the API requests below, never the session: the
        # same session downloads API-supplied CDN URLs, and a session-level
        # Bearer would leak to whatever host the API names.
        self._auth_headers = (
            {"Authorization": f"Bearer {access_token}"} if access_token else {})
        if not access_token:
            self.log("No auth token - API may reject requests")

        return session

    async def enqueue_download(self,
        url,
        filepath,
        filename,
        tags_list,
        artists=None,
        characters=None,
        copyrights=None,
        metadata_tags=None,
        outfits=None,
        groups=None,
        hair=None,
        eyes=None,
        rating=None,
        source_md5=None,
        prefetched=None):
        if artists is None: artists = []
        if filename in self.dl_history or filename in self.queued_items or os.path.exists(filepath):
            self.skipped_count += 1
            return False
        # claim does SQLite DML under a lock — off the event loop, and
        # shielded so cancellation cannot orphan the claim (base
        # enqueue_download does the same; this override bypassed it)
        if not await await_thread(
                self._claim_source_md5, filepath, source_md5, tags_list,
                artists, characters, copyrights, metadata_tags,
                outfits, groups, hair, eyes):
            self.skipped_count += 1
            return False
        self.queued_items.add(filename)
        self.enqueued_count += 1
        # Download immediately — Sankaku signed URLs expire before queued download starts
        try:
            return await self._async_download_file(
                url, filepath, filename, tags_list, artists, 0,
                characters, copyrights, metadata_tags, outfits, groups,
                hair, eyes, rating, prefetched=prefetched)
        finally:
            # no worker loop owns this item — the outcome is known right here
            await await_thread(self._release_source_claims, (filepath,))

    def _tags_param(self):
        # live-verified: sankaku's API honors '-tag' exclusion
        # ("1girl -long_hair" -> 0/18 long_hair vs 26/28 plain) — keep dashes
        tag_list = [t.strip() for t in self.original_tag.split() if t.strip()]
        if len(self.rating_allowed) == 1:
            tag_list.append(f"rating:{next(iter(self.rating_allowed))}")
        if "-video" in self.exclusions and "-image" not in self.exclusions:
            tag_list.append("file_type:image")
        elif "-image" in self.exclusions and "-video" not in self.exclusions:
            tag_list.append("file_type:video")
        return " ".join(tag_list)

    async def scraper_task(self):
        self.log(f"Initializing worker for tag: '{self.original_tag}'" + (f" (rating: {self.rating_display})" if self.rating_display else ""))
        if INVALID_RATING in self.rating_allowed:
            self.log(f"Unrecognized rating '{self.rating}' — refusing to download unfiltered. Fix the rating selection.")
            return

        collected_count = 0
        page = 1
        # page number + limit on the server side: keep the size constant or
        # later pages offset back onto posts already fetched
        page_limit = min(40, self.amount) if self.amount > 0 else 40

        consecutive_errors = 0
        retried_rate_limit = False
        made_dirs = set()
        seen_pages = set()
        while not self.stop_event.is_set() and (self.amount == 0 or collected_count < self.amount):
            try:
                self.log(f"Scanning API... (Page {page})")

                params: dict[str, str | int] = {"limit": page_limit, "page": page}
                if self.net_config.get("hide_pools", False):
                    params["hide_posts_in_books"] = "always"

                tags_param = self._tags_param()
                if tags_param:
                    params["tags"] = tags_param

                async with self._session.get(f"{API_BASE}/posts", params=params,
                                             headers=getattr(self, "_auth_headers", {})) as resp:
                    if resp.status in [403, 429]:
                        # one transient rate-limit hit should not kill a long
                        # run — pause once, refetch the same page
                        if not retried_rate_limit:
                            retried_rate_limit = True
                            self.log(f"HTTP {resp.status} — waiting 30s, then retrying page {page}")
                            await self._sleep_or_stop(30)
                            continue
                        try:
                            err = await aio_json(resp)
                            self.log(f"API error: {err.get('error') or err.get('errors', [str(resp.status)])[0]}")
                        except Exception:
                            self.log(f"ERROR {resp.status}. Check proxy/credentials.")
                        break
                    resp.raise_for_status()

                    data = await aio_json(resp)

                if isinstance(data, dict):
                    posts = data.get("data") or data.get("posts") or []
                    if isinstance(posts, dict):
                        posts = [posts]
                elif isinstance(data, list):
                    posts = data
                else:
                    self.log(f"Unexpected response: {str(data)[:200]}")
                    break

                if not isinstance(posts, list):
                    self.log(f"Unexpected response shape: {str(posts)[:200]}")
                    break
                if not posts:
                    if page == 1:
                        self.log(f"ZERO images found for '{self.api_tag}'. Auth: {'yes' if getattr(self, '_auth_headers', None) else 'none'}")
                    break

            except Exception as e:
                err_str = str(e)
                if "403" in err_str:
                    self.log("ERROR 403: Access denied.")
                else:
                    self.log(f"API Error: {e}")
                consecutive_errors += 1
                if consecutive_errors >= 3:
                    self.log("API failed 3 times in a row — giving up.")
                    break
                await self._sleep_or_stop(5)
                continue

            consecutive_errors = 0
            retried_rate_limit = False
            page_sig = tuple(p.get("id") for p in posts if isinstance(p, dict))
            if page_sig and page_sig in seen_pages:
                self.log("API keeps returning the same page — stopping.")
                break
            seen_pages.add(page_sig)
            await asyncio.sleep(0.25)

            for post in posts:
                if self.stop_event.is_set() or (0 < self.amount <= collected_count):
                    break
                if not isinstance(post, dict):
                    continue

                post_rating = str_field(post, "rating").strip().lower()
                if self.rating_allowed and post_rating not in self.rating_allowed:
                    continue

                url = str_field(post, "file_url")
                if not http_url(url):
                    continue

                ext = str_field(post, "file_ext").lower()
                if ext not in ["jpg", "jpeg", "png", "gif", "webp", "mp4", "webm"]:
                    continue
                if ext in ["mp4", "webm"] and "-video" in self.exclusions:
                    continue
                if ext in ["jpg", "jpeg", "png", "webp"] and "-image" in self.exclusions:
                    continue
                if ext == "gif" and "-gif" in self.exclusions:
                    continue

                post_id = post.get("id") or post.get("md5")
                if not post_id:
                    continue
                filename = sanitize_filename(f"{post_id}.{ext}", fallback=f"sankaku_{post_id}.jpg")

                rating_label = folder_component(self.rating_map.get(post_rating, "Unknown"), fallback="Unknown")
                subfolder = "books" if post.get("in_visible_pool") else media_subdir(ext)
                rating_dir = os.path.join(self.tag_dir, rating_label, subfolder)
                if rating_dir not in made_dirs:
                    safe_ensure_dir(rating_dir)
                    made_dirs.add(rating_dir)
                filepath = os.path.join(rating_dir, filename)

                raw_tags = post.get("tags", [])
                if isinstance(raw_tags, list) and raw_tags and isinstance(raw_tags[0], dict):
                    # single pass: five filtered scans -> one bucketing
                    buckets = {1: [], 4: [], 3: [], 7: [], 0: []}
                    for t in raw_tags:
                        if not isinstance(t, dict):
                            continue
                        name = t.get("name")
                        if not isinstance(name, str) or not name:
                            continue
                        bucket = buckets.get(t.get("type") or 0)
                        if bucket is not None:
                            bucket.append(name)
                    artists = buckets[1]
                    characters = buckets[4]
                    copyrights = buckets[3]
                    metadata_tags = buckets[7]
                    tags_list = buckets[0]
                else:
                    tn = post.get("tag_names", [])
                    tags_list = [t for t in tn if isinstance(t, str) and t] if isinstance(tn, list) else []
                    artists = []
                    characters = []
                    copyrights = []
                    metadata_tags = []

                if await self.enqueue_download(url, filepath, filename, normalize_tags(tags_list), normalize_tags(artists), normalize_tags(characters), normalize_tags(copyrights), normalize_tags(metadata_tags), rating=RATING_CANON.get(post_rating), source_md5=post.get("md5")):
                    collected_count += 1

            page += 1
            if not self.stop_event.is_set() and (self.amount == 0 or collected_count < self.amount):
                await self._sleep_or_stop(self.anti_ban_pause)

        actual = self.enqueued_count
        # ponytail: stopped runs wind down late — never paint summaries over the next run
        if self.stop_event.is_set():
            return
        self.finish_summary(actual)



def worker_sankaku(tag, amount, rating, exclusions, net_config):
    worker = SankakuWorker(tag, amount, rating, exclusions, net_config)
    worker.run()
