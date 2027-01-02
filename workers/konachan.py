import hashlib
import os

from core.database import DATABASE_DIR, DatabaseManager
from core.shared import TAG_TYPE_MAP, media_subdir
from workers import (INVALID_RATING, BaseWorker, folder_component,
                     http_url, normalize_tags, parse_rating_codes,
                     safe_ensure_dir, sanitize_filename, str_field)
from core.fastjson import aio_json

TAG_TYPES_FILE = os.path.join(DATABASE_DIR, "konachan_tag_types.json")


class KonachanWorker(BaseWorker):
    def __init__(self, tag, amount, rating, exclusions, net_config):
        super().__init__("kona", "Konachan", amount, net_config)
        self.original_tag = " ".join(normalize_tags(str(tag or "").lower()))
        self.rating = rating
        self.exclusions = exclusions if isinstance(exclusions, list) else []
        # persistent across runs — known tags never refetch (verified types only)
        cached = DatabaseManager.load_json(TAG_TYPES_FILE)
        self.tag_cache = dict(cached) if isinstance(cached, dict) else {}

        self.rating_map = {"s": "Safe", "q": "Questionable", "e": "NSFW"}
        code_of = {"rating:s": "s", "rating:q": "q", "rating:e": "e"}
        codes, invalid = parse_rating_codes(self.rating, code_of)
        # the dropdown collapses a full set to All — treat it the same defensively
        if len(codes) == len(self.rating_map):
            codes = []
        self.rating_allowed = {INVALID_RATING} if invalid else set(codes)
        self.rating_display = ", ".join(self.rating_map[c] for c in codes)

        self.api_tag = self.original_tag
        # ponytail: moebooru has no comma-OR in the rating metatag — push the
        # filter server-side only for a single rating, multi is filtered locally
        if len(codes) == 1:
            self.api_tag = f"{self.original_tag} rating:{codes[0]}".strip()

        clean_tag = " ".join(t for t in self.original_tag.split() if not t.startswith('-'))
        self.safe_tag = folder_component(clean_tag, fallback="konachan")
        self.tag_dir = os.path.join(self.site_root, self.safe_tag)
        safe_ensure_dir(self.tag_dir)

    async def _fetch_tag_types(self, tag_names):
        async def attempt_one(tag_name):
            async with self._session.get(
                "https://konachan.com/tag.json",
                params={"name": tag_name, "order": "count", "limit": 50},
                timeout=8
            ) as resp:
                if resp.status != 200:
                    return False
                tags = await aio_json(resp) or []
                if isinstance(tags, dict):
                    tags = [tags]
                if not isinstance(tags, list):
                    return False
                # ponytail: scan every row for the exact tag
                match = next((t for t in tags if isinstance(t, dict)
                              and str(t.get("name", "")).lower() == tag_name.lower()), None)
                if match is not None:
                    ttype = match.get("type")
                    # only cache a verified type — a bad value persisted
                    # here mislabels the tag forever (never refetched)
                    if isinstance(ttype, int) and not isinstance(ttype, bool) and ttype in TAG_TYPE_MAP:
                        self.tag_cache[tag_name] = TAG_TYPE_MAP[ttype]
                return True  # 200 processed: match OR genuinely absent

        await self._run_tag_fetch(tag_names, attempt_one, TAG_TYPES_FILE)

    async def scraper_task(self):
        self.log(f"Initializing worker for tag: '{self.original_tag}'" + (f" (rating: {self.rating_display})" if self.rating_display else ""))
        if INVALID_RATING in self.rating_allowed:
            self.log(f"Unrecognized rating '{self.rating}' — refusing to download unfiltered. Fix the rating selection.")
            return

        auth = {}
        kona_user = os.getenv("KONACHAN_USERNAME", "")
        kona_pass = os.getenv("KONACHAN_PASSWORD", "")
        if kona_user and kona_pass:
            pw_hash = hashlib.sha1(f"So-I-Heard-You-Like-Mupkids-?--{kona_pass}--".encode()).hexdigest()
            auth = {"login": kona_user, "password_hash": pw_hash}
            self.log(f"Authenticating as '{kona_user}' (needed for questionable/explicit).")
        else:
            self.log("No Konachan credentials loaded - running as anonymous (safe content only).")

        collected_count = 0
        page = 1
        # page number + limit on the server side: keep the size constant or
        # later pages offset back onto posts already fetched
        page_limit = min(100, self.amount) if self.amount > 0 else 100

        consecutive_errors = 0
        retried_rate_limit = False
        seen_pages = set()
        while not self.stop_event.is_set() and (self.amount == 0 or collected_count < self.amount):
            try:
                self.log(f"Scanning API... (Page {page})")

                async with self._session.get("https://konachan.com/post.json",
                    params={"tags": self.api_tag, "page": page, "limit": page_limit, **auth}) as resp:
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
                    if not text_resp or text_resp == "[]" or text_resp == "null":
                        if page == 1:
                            self.log(f"ZERO images found for '{self.api_tag}'.")
                            if self.rating_allowed & {"q", "e"}:
                                if auth:
                                    self.log("Authenticated, got 0 non-safe posts. Check 'Show explicit content' is enabled in your konachan.com "
                                        "profile settings.")
                                else:
                                    self.log("No Konachan credentials configured (Options tab) - non-safe content needs a logged-in account.")
                        break

                    raw_data = await aio_json(resp)

                if isinstance(raw_data, dict):
                    if "success" in raw_data and not raw_data["success"]:
                        self.log(f"API Alert: {raw_data.get('message', 'Unknown Error')}")
                        break
                    if "file_url" not in raw_data and "id" not in raw_data:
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
            page_sig = tuple(p.get("id") for p in posts if isinstance(p, dict))
            if page_sig and page_sig in seen_pages:
                self.log("API keeps returning the same page — stopping.")
                break
            seen_pages.add(page_sig)


            parsed_tags = []
            all_tags = set()
            for post in posts:
                tags = normalize_tags(str_field(post, "tags")) \
                    if isinstance(post, dict) else []
                parsed_tags.append(tags)
                all_tags.update(tags)
            if all_tags:
                await self._fetch_tag_types(all_tags)

            for post, parsed in zip(posts, parsed_tags):
                if self.stop_event.is_set() or (0 < self.amount <= collected_count):
                    break
                if not isinstance(post, dict):
                    continue

                post_rating = str_field(post, "rating").strip().lower()
                if self.rating_allowed and post_rating not in self.rating_allowed:
                    continue

                # the original only — never a sample variant
                url = str_field(post, "file_url").strip()
                if not http_url(url):
                    continue

                ext = str_field(post, "file_ext").lower()
                if ext in ["mp4", "webm", "zip"] and "-video" in self.exclusions:
                    continue
                if ext in ["jpg", "jpeg", "png", "webp"] and "-image" in self.exclusions:
                    continue
                if ext == "gif" and "-gif" in self.exclusions:
                    continue
                if ext not in ["jpg", "jpeg", "png", "gif", "webp", "mp4", "webm"]:
                    continue

                post_id = post.get("id") or post.get("md5")
                if not post_id:
                    continue
                filename = sanitize_filename(f"{post_id}.{ext}", fallback=f"kona_{post_id}.jpg")
                rating_label = folder_component(self.rating_map.get(post_rating, "Unknown"), fallback="Unknown")
                rating_dir = os.path.join(self.tag_dir, rating_label, media_subdir(ext))
                safe_ensure_dir(rating_dir)
                filepath = os.path.join(rating_dir, filename)

                tags_list, artists, characters, copyrights, metadata_tags = self._categorize_tags(parsed)

                if await self.enqueue_download(url, filepath, filename, tags_list, artists, characters, copyrights, metadata_tags, source_md5=post.get("md5")):
                    collected_count += 1

            page += 1
            if not self.stop_event.is_set() and (self.amount == 0 or collected_count < self.amount):
                await self._sleep_or_stop(self.anti_ban_pause)

        actual = self.enqueued_count
        # ponytail: stopped runs wind down late — never paint summaries over the next run
        if self.stop_event.is_set():
            return
        self.finish_summary(actual)


def worker_konachan(tag, amount, rating, exclusions, net_config):
    worker = KonachanWorker(tag, amount, rating, exclusions, net_config)
    worker.run()
