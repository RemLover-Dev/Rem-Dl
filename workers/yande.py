import os
import xml.etree.ElementTree as ET

from core import shared
from core.database import DATABASE_DIR, DatabaseManager
from workers import (INVALID_RATING, BaseWorker, folder_component,
                     parse_rating_codes, safe_ensure_dir, sanitize_filename,
                     str_field)

TAG_TYPES_FILE = os.path.join(DATABASE_DIR, "yande_tag_types.json")


class YandeWorker(BaseWorker):
    def __init__(self, tag, amount, rating, net_config):
        super().__init__("yande", "Yande.re", amount, net_config)
        self.original_tag = str(tag or "").strip().lower()
        self.rating = rating

        self.rating_map = {"s": "Safe", "q": "Questionable", "e": "NSFW"}
        code_of = {"rating:s": "s", "rating:q": "q", "rating:e": "e"}
        codes, invalid = parse_rating_codes(self.rating, code_of)
        # the dropdown collapses a full set to All — treat it the same defensively
        if len(codes) == len(self.rating_map):
            codes = []
        # unrecognized rating text fails closed, never open to All
        self.rating_allowed = {INVALID_RATING} if invalid else set(codes)
        self.rating_display = ", ".join(self.rating_map[c] for c in codes)

        self.api_tag = self.original_tag
        # ponytail: moebooru has no comma-OR in the rating metatag (verified live —
        # 'rating:s,rating:e' returns only the first) — a single rating goes
        # server-side, multi is filtered locally
        if len(codes) == 1:
            self.api_tag = f"{self.original_tag} rating:{codes[0]}".strip()

        format_words = {"video", "image"}
        clean_tag = " ".join(t for t in self.original_tag.split() if not t.startswith('-') and t not in format_words)
        self.safe_tag = folder_component(clean_tag, fallback="yande")
        self.tag_dir = os.path.join(self.site_root, self.safe_tag)
        safe_ensure_dir(self.tag_dir)
        # persistent across runs — known tags never refetch (verified types only)
        cached = DatabaseManager.load_json(TAG_TYPES_FILE)
        self.tag_cache = dict(cached) if isinstance(cached, dict) else {}

    async def _fetch_tag_types(self, tag_names):
        async def attempt(tag_name):
            async with self._session.get("https://yande.re/tag.xml", params={
                "name": tag_name, "limit": 50
            }, timeout=8) as resp:
                if resp.status != 200:
                    return False
                # bytes straight into the XML parser — resp.text() decoded
                # the whole payload to str first for no gain
                root = ET.fromstring(await resp.read())
            # ponytail: name= matches substrings and the exact
            # row can bury below row 1, so scan every row
            for tag_el in root.findall("tag"):
                if tag_el.get("name", "").lower() == tag_name.lower():
                    try:
                        ttype = int(tag_el.get("type", 0))
                    except (TypeError, ValueError):
                        break  # unusable type: leave uncached, retry next run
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
        self.log(f"Initializing worker for tag: '{self.original_tag}'" + (f" (rating: {self.rating_display})" if self.rating_display else ""))
        if INVALID_RATING in self.rating_allowed:
            self.log(f"Unrecognized rating '{self.rating}' — refusing to download unfiltered. Fix the rating selection.")
            return

        collected_count = 0
        page = 1
        # page number + limit on the server side: keep the size constant or
        # later pages offset back onto posts already fetched
        page_limit = min(100, self.amount) if self.amount > 0 else 100

        consecutive_errors = 0
        retried_rate_limit = False
        made_dirs = set()
        seen_pages = set()
        while not self.stop_event.is_set() and (self.amount == 0 or collected_count < self.amount):
            try:
                self.log(f"Scanning API... (Page {page})")

                async with self._session.get("https://yande.re/post.json", params={"tags": self.api_tag, "page": page, "limit": page_limit}) as resp:
                    if resp.status in [403, 429]:
                        if not retried_rate_limit:
                            retried_rate_limit = True
                            self.log(f"HTTP {resp.status} — waiting 30s, then retrying page {page}")
                            await self._sleep_or_stop(30)
                            continue
                        self.log(f"ERROR {resp.status}. Change proxy.")
                        break
                    resp.raise_for_status()

                    text_resp = (await resp.text()).strip()
                    if not text_resp or text_resp == "[]":
                        if page == 1:
                            self.log(f"ZERO images found for '{self.api_tag}'.")
                        break

                    raw_data = await resp.json()

                if isinstance(raw_data, dict):
                    if "success" in raw_data and not raw_data["success"]:
                        self.log(f"API Alert: {raw_data.get('message', 'Unknown Error')}")
                        break
                    if "file_url" not in raw_data and "id" not in raw_data:
                        # an error dict wrapped as a post pages forever
                        self.log(f"API Alert: unexpected response {str(raw_data)[:200]}")
                        break
                    posts = [raw_data]
                elif isinstance(raw_data, list):
                    posts = raw_data
                else:
                    break

                if not posts:
                    break

            except Exception as e:
                err_str = str(e)
                if "403" in err_str:
                    self.log("ERROR 403: Cloudflare/ISP block. You need a proxy.")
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
            # a proxy/API repeating the same page must not page forever
            page_sig = tuple(p.get("id") for p in posts if isinstance(p, dict))
            if page_sig and page_sig in seen_pages:
                self.log("API keeps returning the same page — stopping.")
                break
            seen_pages.add(page_sig)
            all_tag_names = set()
            for post in posts:
                if not isinstance(post, dict):
                    continue
                all_tag_names.update(t.strip() for t in str_field(post, "tags").split() if t.strip())

            cache = await self._fetch_tag_types(all_tag_names)

            for post in posts:
                if self.stop_event.is_set() or (0 < self.amount <= collected_count):
                    break
                if not isinstance(post, dict):
                    continue

                post_rating = str_field(post, "rating").strip().lower()
                if self.rating_allowed and post_rating not in self.rating_allowed:
                    continue

                # the original only — never a sample variant
                url = str_field(post, "file_url")
                if not url:
                    continue

                ext = str_field(post, "file_ext").lower()
                if ext not in ["jpg", "jpeg", "png"]:
                    continue

                post_id = post.get("id") or post.get("md5")
                if not post_id:
                    continue  # id-less posts all collide as None.<ext>
                filename = sanitize_filename(f"{post_id}.{ext}", fallback=f"yande_{post_id}.jpg")
                rating_label = folder_component(self.rating_map.get(post_rating, "Unknown"), fallback="Unknown")
                rating_dir = os.path.join(self.tag_dir, rating_label, "Images")
                if rating_dir not in made_dirs:
                    safe_ensure_dir(rating_dir)
                    made_dirs.add(rating_dir)
                filepath = os.path.join(rating_dir, filename)

                tag_names = [t.strip() for t in str_field(post, "tags").split() if t.strip()]
                cats = self._categorize_tags_dict(tag_names, cache)
                artists = cats["artist"]
                characters = cats["character"]
                copyrights = cats["copyright"]
                metadata_tags = cats["metadata"]
                tags_list = cats["tag"]

                if await self.enqueue_download(url, filepath, filename, tags_list, artists, characters, copyrights, metadata_tags, source_md5=post.get("md5")):
                    collected_count += 1

            page += 1
            # pause after every fetched page, not only productive ones —
            # filtered/duplicate pages used to hammer the API back-to-back
            if not self.stop_event.is_set() and (self.amount == 0 or collected_count < self.amount):
                await self._sleep_or_stop(self.anti_ban_pause)

        actual = self.enqueued_count
        # ponytail: stopped runs wind down late — never paint summaries over the next run
        if self.stop_event.is_set():
            return
        if actual == 0:
            self.log("No new images to download.")
        else:
            self.check_amount_warning(actual)


def worker_yande(tag, amount, rating, net_config):
    worker = YandeWorker(tag, amount, rating, net_config)
    worker.run()
