import asyncio  # noqa: F401  (monkeypatch seam for tag-fetch pacing tests)
import html
import os

from core.database import DATABASE_DIR, DatabaseManager
from core.shared import TAG_TYPE_MAP, media_subdir
from workers import (INVALID_RATING, BaseWorker, folder_component,
                     http_url, normalize_tags, parse_rating_codes,
                     safe_ensure_dir, sanitize_filename, str_field)
from core.fastjson import aio_json

TAG_TYPES_FILE = os.path.join(DATABASE_DIR, "gelbooru_tag_types.json")

RATING_CODE_MAP = {"g": "general", "s": "sensitive", "q": "questionable", "e": "explicit"}
RATING_LABEL_MAP = {"general": "Safe", "sensitive": "Sensitive", "questionable": "Questionable", "explicit": "NSFW"}
_CODE_OF = {"rating:g": "g", "rating:s": "s", "rating:q": "q", "rating:e": "e",
            "rating:general": "g", "rating:sensitive": "s",
            "rating:questionable": "q", "rating:explicit": "e"}


def build_query(tag, rating):
    """One AND query string for the dapi `tags` param plus the allowed-rating
    set. Shared by the downloader and the tag watcher — single source of
    truth for how tags+ratings serialize."""
    original_tag = " ".join(normalize_tags(str(tag or "").lower()))
    codes, invalid = parse_rating_codes(rating, _CODE_OF)
    if invalid:
        # typed-but-unrecognized rating: fail closed (impossible server
        # clause + sentinel local set), never open to All Ratings
        return (f"{original_tag} rating:{INVALID_RATING}".strip(),
                {INVALID_RATING}, "Invalid rating")
    rating_allowed = {RATING_CODE_MAP[c] for c in codes}
    # ponytail: gelbooru ANDs rating tags (g+s returns count 0, no OR keyword),
    # so a multi-rating subset is expressed by negating the complement instead
    api_tag = original_tag
    if codes and len(codes) < len(RATING_CODE_MAP):
        if len(codes) == 1:
            api_tag = f"{original_tag} rating:{RATING_CODE_MAP[codes[0]]}".strip()
        else:
            neg = " ".join(f"-rating:{label}" for c, label in RATING_CODE_MAP.items() if c not in codes)
            api_tag = f"{original_tag} {neg}".strip()
    rating_display = ", ".join(RATING_LABEL_MAP[RATING_CODE_MAP[c]] for c in codes)
    return api_tag, rating_allowed, rating_display


class GelbooruWorker(BaseWorker):
    def __init__(self, tag, amount, rating, exclusions, net_config):
        super().__init__("gelbooru", "Gelbooru", amount, net_config)
        self.original_tag = " ".join(normalize_tags(str(tag or "").lower()))
        self.rating = rating
        self.exclusions = exclusions if isinstance(exclusions, list) else []
        self.rating_code_map = RATING_CODE_MAP
        self.rating_label_map = RATING_LABEL_MAP
        self.api_tag, self.rating_allowed, self.rating_display = build_query(self.original_tag, rating)

        clean_tag = " ".join(t for t in self.original_tag.split() if not t.startswith('-'))
        self.safe_tag_name = folder_component(clean_tag, fallback="gelbooru")
        self.tag_dir = os.path.join(self.site_root, self.safe_tag_name)
        safe_ensure_dir(self.tag_dir)

        # persistent across runs: verified tag types are stored, so known tags
        # never refetch (was re-querying up to 150 tags per page every run)
        cached = DatabaseManager.load_json(TAG_TYPES_FILE)
        self.tag_cache = dict(cached) if isinstance(cached, dict) else {}

    async def _fetch_tag_types(self, tag_names):
        api_key = os.getenv("GELBOORU_API_KEY", "")
        user_id = os.getenv("GELBOORU_USER_ID", "")
        # ponytail: fetch EVERY uncached tag of this page. The old [:150] cap
        # (v1-migration era) silently left the rest uncategorized — and that
        # state got frozen into image metadata, image_history and the gallery
        # at download time, so later cache heals never repaired those files

        async def attempt_one(tag_name):
            params = {"page": "dapi", "s": "tag", "q": "index", "name": tag_name, "json": 1, "limit": 50}
            if api_key and user_id:
                params["api_key"] = api_key
                params["user_id"] = user_id
            async with self._session.get("https://gelbooru.com/index.php", params=params, timeout=8) as resp:
                if resp.status != 200:
                    return False
                data = await aio_json(resp)
                tags = data.get("tag") or [] if isinstance(data, dict) else []
                if isinstance(tags, dict):
                    tags = [tags]  # single-result bare dict, same as posts
                if not isinstance(tags, list):
                    return False
                # ponytail: only trust the exact tag, never a near miss
                # gelbooru entity-encodes response names (kal&#039;tsit_...)
                match = next((t for t in tags if isinstance(t, dict)
                              and html.unescape(str(t.get("name", ""))).lower() == tag_name.lower()), None)
                if match is not None:
                    ttype = match.get("type")
                    # only cache a verified type: string/missing/unknown
                    # types cached as "tag" mislabel the tag forever
                    if isinstance(ttype, int) and not isinstance(ttype, bool) and ttype in TAG_TYPE_MAP:
                        self.tag_cache[tag_name] = TAG_TYPE_MAP[ttype]
                return True  # 200 processed: match OR genuinely absent

        await self._run_tag_fetch(tag_names, attempt_one, TAG_TYPES_FILE, sem_limit=32)
        still = [t for t in tag_names if t not in self.tag_cache]
        if still:
            self.log(f"⚠️ {len(still)} tag(s) still uncategorized after 3 retries "
                     f"— downloads this run will store them as general tags.")

    async def scraper_task(self):
        self.log(f"Initializing worker for tag: '{self.original_tag}'" + (f" (rating: {self.rating_display})" if self.rating_display else ""))
        if INVALID_RATING in self.rating_allowed:
            self.log(f"Unrecognized rating '{self.rating}' — refusing to download unfiltered. Fix the rating selection.")
            return
        api_key = os.getenv("GELBOORU_API_KEY", "")
        user_id = os.getenv("GELBOORU_USER_ID", "")

        collected_count = 0
        pid = 0
        # pid is a page number and the server offsets by limit: a per-page
        # limit that shrank with the remaining amount made later pages
        # re-serve earlier posts. Keep one size for the whole run.
        page_limit = min(100, self.amount) if self.amount > 0 else 100

        consecutive_errors = 0
        retried_rate_limit = False
        made_dirs = set()
        seen_pages = set()
        while not self.stop_event.is_set() and (self.amount == 0 or collected_count < self.amount):
            try:
                self.log(f"Scanning API... (Page {pid})")
                params = {"page": "dapi", "s": "post", "q": "index", "tags": self.api_tag, "pid": pid, "limit": page_limit, "json": 1}
                if api_key and user_id:
                    params["api_key"] = api_key
                    params["user_id"] = user_id

                async with self._session.get("https://gelbooru.com/index.php", params=params) as resp:
                    if resp.status == 401:
                        self.log("ERROR 401: Unauthorized! Enter API Key in Options.")
                        break
                    if resp.status in [403, 429]:
                        # one transient rate-limit hit should not kill a long
                        # run — pause once, refetch the same page
                        if not retried_rate_limit:
                            retried_rate_limit = True
                            self.log(f"HTTP {resp.status} — waiting 30s, then retrying page {pid}")
                            await self._sleep_or_stop(30)
                            continue
                        self.log(f"ERROR {resp.status}. Change proxy or slow down.")
                        break

                    resp.raise_for_status()
                    data = await aio_json(resp)

                posts = data.get("post", []) if isinstance(data, dict) else []
                # gelbooru returns a bare dict for a single-result page
                if isinstance(posts, dict):
                    posts = [posts]
                if not isinstance(posts, list):
                    self.log(f"Unexpected response shape: {str(posts)[:200]}")
                    break

                if not posts:
                    if pid == 0: self.log(f"ZERO images found for '{self.original_tag}'.")
                    else: self.log("End of database reached.")
                    break

            except Exception as e:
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
            # parse each post's tags once: the cache-lookup pass and the
            # enqueue pass used to split+unescape the same string twice
            parsed_tags = []
            all_tags = set()
            for post in posts:
                if isinstance(post, dict):
                    # post tags arrive entity-encoded (kal&#039;tsit_...) — normalize before cache lookup
                    tags = [html.unescape(t) for t in str_field(post, "tags").split()]
                else:
                    tags = []
                parsed_tags.append(tags)
                all_tags.update(tags)
            if all_tags:
                await self._fetch_tag_types(all_tags)

            for post, raw_tag_tokens in zip(posts, parsed_tags):
                if self.stop_event.is_set() or (0 < self.amount <= collected_count): break
                if not isinstance(post, dict): continue

                post_rating = str_field(post, "rating").strip().lower()
                if self.rating_allowed and post_rating not in self.rating_allowed:
                    continue

                file_url = str_field(post, "file_url").strip()
                if not http_url(file_url): continue

                # strip query/fragment first: "file.jpg?client=1" must yield
                # jpg, not "jpg?client=1" (exclusion filters then never match)
                ext = file_url.split('?')[0].split('#')[0].rsplit('.', 1)[-1].lower()
                if ext not in ["jpg", "jpeg", "png", "gif", "webp", "mp4", "webm", "zip"]:
                    continue
                if ext in ["mp4", "webm", "zip"] and "-video" in self.exclusions: continue
                if ext in ["jpg", "jpeg", "png", "webp"] and "-image" in self.exclusions: continue
                if ext == "gif" and "-gif" in self.exclusions: continue

                if not (post.get("id") or post.get("md5")):
                    continue  # id-less posts collide on the fallback name
                raw_filename = file_url.split('/')[-1].split('?')[0].split('#')[0]
                filename = sanitize_filename(raw_filename, fallback=f"gelbooru_{post.get('id') or post.get('md5')}.jpg")
                rating_label = folder_component(self.rating_label_map.get(post_rating, "Unknown"), fallback="Unknown")

                raw_tags = normalize_tags(raw_tag_tokens)
                tags_list, artists, characters, copyrights, metadata_tags = self._categorize_tags(raw_tags)

                rating_dir = os.path.join(self.tag_dir, rating_label, media_subdir(ext))
                if rating_dir not in made_dirs:
                    safe_ensure_dir(rating_dir)
                    made_dirs.add(rating_dir)
                filepath = os.path.join(rating_dir, filename)

                if await self.enqueue_download(file_url,
                    filepath,
                    filename,
                    tags_list,
                    artists,
                    characters,
                    copyrights,
                    metadata_tags,
                    source_md5=post.get("md5")):
                    collected_count += 1

            pid += 1
            if not self.stop_event.is_set() and (self.amount == 0 or collected_count < self.amount):
                await self._sleep_or_stop(self.anti_ban_pause)

        actual = self.enqueued_count
        # ponytail: stopped runs wind down late — never paint summaries over the next run
        if self.stop_event.is_set():
            return
        self.finish_summary(actual)


def worker_gelbooru(tag, amount, rating, exclusions, net_config):
    worker = GelbooruWorker(tag, amount, rating, exclusions, net_config)
    worker.run()
