import html
import os
import xml.etree.ElementTree as ET

from core import shared
from core.database import DATABASE_DIR, DatabaseManager
from workers import (BaseWorker, folder_component, http_url,
                     normalize_tags, safe_ensure_dir, sanitize_filename,
                     str_field)
from core.fastjson import aio_json

TAG_TYPES_FILE = os.path.join(DATABASE_DIR, "safebooru_tag_types.json")


class SafebooruWorker(BaseWorker):
    def __init__(self, tag, amount, exclusions, net_config):
        super().__init__("safe", "Safebooru", amount, net_config)
        self.original_tag = " ".join(normalize_tags(str(tag or "").lower()))
        self.exclusions = exclusions if isinstance(exclusions, list) else []

        clean_tag = " ".join(t for t in self.original_tag.split() if not t.startswith('-'))
        self.safe_tag = folder_component(clean_tag, fallback="safebooru")
        self.tag_dir = os.path.join(self.site_root, self.safe_tag)
        safe_ensure_dir(self.tag_dir)
        # persistent across runs — known tags never refetch (verified types only)
        cached = DatabaseManager.load_json(TAG_TYPES_FILE)
        self.tag_cache = dict(cached) if isinstance(cached, dict) else {}

    async def _fetch_tag_types(self, tag_names):
        async def attempt(tag_name):
            async with self._session.get("https://safebooru.org/index.php", params={
                "page": "dapi", "s": "tag", "q": "index",
                # safebooru tag search needs entity-encoded names (kal&#039;tsit_...); &#x27; doesn't match
                "name": html.escape(tag_name, quote=False).replace("'", "&#039;"), "limit": 50
            }, timeout=8) as resp:
                if resp.status != 200:
                    return False
                root = ET.fromstring(await resp.read())
            # ponytail: scan every row for the exact tag
            for tag_el in root.findall("tag"):
                if tag_el.get("name", "").lower() == tag_name.lower():
                    try:
                        ttype = int(tag_el.get("type", 0))
                    except (TypeError, ValueError):
                        break
                    if ttype in shared.TAG_TYPE_MAP:
                        self.tag_cache[tag_name] = ttype
                    break
            return True  # 200 processed: match OR genuinely absent
        return await self._run_tag_fetch(tag_names, attempt, TAG_TYPES_FILE)

    def _categorize_tags_dict(self, tag_names, cache):
        result = {"artist": [], "character": [], "copyright": [], "metadata": [], "tag": []}
        for t in tag_names:
            tag_type = cache.get(t, 0)
            if isinstance(tag_type, bool) or not isinstance(tag_type, int):
                tag_type = 0
            category = shared.TAG_TYPE_MAP.get(tag_type, "tag")
            result[category].append(t)
        return result

    async def scraper_task(self):
        self.log(f"Initializing worker for tag: '{self.original_tag}'")

        collected_count = 0
        pid = 0
        # pid is a page number and the server offsets by limit: a shrinking
        # limit shifted later pages back onto earlier posts
        page_limit = min(100, self.amount) if self.amount > 0 else 100

        consecutive_errors = 0
        retried_rate_limit = False
        seen_pages = set()
        while not self.stop_event.is_set() and (self.amount == 0 or collected_count < self.amount):
            try:
                self.log(f"Scanning API... (Page {pid})")

                async with self._session.get("https://safebooru.org/index.php", params={
                    "page": "dapi", "s": "post", "q": "index",
                    "tags": self.original_tag, "pid": pid, "limit": page_limit, "json": 1
                }) as resp:
                    if resp.status in [403, 429]:
                        if not retried_rate_limit:
                            retried_rate_limit = True
                            self.log(f"HTTP {resp.status} — waiting 30s, then retrying page {pid}")
                            await self._sleep_or_stop(30)
                            continue
                        self.log(f"ERROR {resp.status}. Change proxy.")
                        break
                    resp.raise_for_status()

                    data = await aio_json(resp)

                if isinstance(data, dict):
                    posts = data.get("post", [])
                    # single-result pages come back as a bare dict
                    if isinstance(posts, dict):
                        posts = [posts]
                elif isinstance(data, list):
                    posts = data
                else:
                    posts = []
                if not isinstance(posts, list):
                    self.log(f"Unexpected response shape: {str(posts)[:200]}")
                    break
                if not posts:
                    if pid == 0:
                        self.log(f"ZERO images found for '{self.original_tag}'.")
                    else:
                        self.log("End of database reached.")
                    break

            except Exception as e:
                err_str = str(e)
                if "403" in err_str:
                    self.log("ERROR 403: Cloudflare/ISP block. You need a VPN.")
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
            # parse once (see gelbooru): lookup + enqueue shared the split
            parsed_tags = []
            all_tag_names = set()
            for post in posts:
                if not isinstance(post, dict):
                    parsed_tags.append([])
                    continue
                tags_raw = str_field(post, "tag_string") or str_field(post, "tags")
                # post tags arrive entity-encoded (kal&#039;tsit_...) — normalize before cache lookup
                tags = [html.unescape(t) for t in tags_raw.split()]
                parsed_tags.append(tags)
                all_tag_names.update(tags)

            cache = await self._fetch_tag_types(all_tag_names)

            for post, raw_tag_tokens in zip(posts, parsed_tags):
                if self.stop_event.is_set() or (0 < self.amount <= collected_count):
                    break
                if not isinstance(post, dict):
                    continue

                # the original only — never a sample variant
                file_url = str_field(post, "file_url").strip()
                if not http_url(file_url):
                    continue
                # defense in depth: never file a non-safe post under
                # Safe — a missing/unknown rating is not proof of safe
                post_rating = str_field(post, "rating").strip().lower()
                if post_rating not in ("s", "g", "safe", "general"):
                    continue

                ext = file_url.split('?')[0].split('#')[0].rsplit('.', 1)[-1].lower()
                if ext not in ["jpg", "jpeg", "png", "gif", "webp", "mp4", "webm", "zip"]:
                    continue
                if ext in ["mp4", "webm", "zip"] and "-video" in self.exclusions:
                    continue
                if ext in ["jpg", "jpeg", "png", "webp"] and "-image" in self.exclusions:
                    continue
                if ext == "gif" and "-gif" in self.exclusions:
                    continue

                post_id = post.get("id") or post.get("hash")
                if not post_id:
                    continue
                filename = sanitize_filename(f"{post_id}.{ext}", fallback=f"safebooru_{post_id}.jpg")
                safe_dir = os.path.join(self.tag_dir, "Safe", shared.media_subdir(ext))
                safe_ensure_dir(safe_dir)
                filepath = os.path.join(safe_dir, filename)

                tag_names = normalize_tags(raw_tag_tokens)
                cats = self._categorize_tags_dict(tag_names, cache)
                artists = cats["artist"]
                characters = cats["character"]
                copyrights = cats["copyright"]
                metadata_tags = cats["metadata"]
                tags_list = cats["tag"]

                if await self.enqueue_download(file_url,
                    filepath,
                    filename,
                    tags_list,
                    artists,
                    characters,
                    copyrights,
                    metadata_tags,
                    rating="safe",
                    source_md5=post.get("hash")):
                    collected_count += 1

            pid += 1
            if not self.stop_event.is_set() and (self.amount == 0 or collected_count < self.amount):
                await self._sleep_or_stop(self.anti_ban_pause)

        actual = self.enqueued_count
        # ponytail: stopped runs wind down late — never paint summaries over the next run
        if self.stop_event.is_set():
            return
        self.finish_summary(actual)


def worker_safebooru(tag, amount, exclusions, net_config):
    worker = SafebooruWorker(tag, amount, exclusions, net_config)
    worker.run()
