import os

import aiohttp

from workers import (
    INVALID_RATING,
    BaseWorker,
    folder_component,
    media_subdir,
    parse_rating_codes,
    safe_ensure_dir,
    sanitize_filename,
    str_field,
)


class DanbooruWorker(BaseWorker):
    def __init__(self, tag, amount, rating, exclusions, net_config):
        super().__init__("dan", "Danbooru", amount, net_config)
        self.original_tag = str(tag or "").strip().lower()
        self.rating = rating
        self.exclusions = exclusions if isinstance(exclusions, list) else []

        self.rating_map = {"g": "Safe", "s": "Sensitive", "q": "Questionable", "e": "NSFW"}
        code_of = {"rating:g": "g", "rating:s": "s", "rating:q": "q", "rating:e": "e",
                   "rating:general": "g", "rating:sensitive": "s",
                   "rating:questionable": "q", "rating:explicit": "e"}
        codes, invalid = parse_rating_codes(self.rating, code_of)
        self.rating_allowed = {INVALID_RATING} if invalid else set(codes)

        # ponytail: danbooru natively ORs comma lists in the rating metatag (verified live)
        if codes and len(codes) < len(self.rating_map):
            self.api_tag = f"{self.original_tag} rating:{','.join(codes)}".strip()
        else:
            self.api_tag = self.original_tag
        self.rating_display = ", ".join(self.rating_map[c] for c in codes)
        self.dan_login = os.getenv("DANBOORU_LOGIN", "")
        self.dan_api_key = os.getenv("DANBOORU_API_KEY", "")
        # BasicAuth objects are deprecated in aiohttp 3.14 — pass the encoded header instead
        self._auth = {"Authorization": aiohttp.encode_basic_auth(self.dan_login, self.dan_api_key)} if (self.dan_login and self.dan_api_key) else None

        format_words = {"video", "image"}
        clean_tag = " ".join(t for t in self.original_tag.split() if not t.startswith('-') and t not in format_words)
        self.safe_tag = folder_component(clean_tag, fallback="danbooru")
        self.tag_dir = os.path.join(self.site_root, self.safe_tag)
        safe_ensure_dir(self.tag_dir)

    async def _log_auth_status(self):
        # ponytail: one cheap call so the log states the real tier —
        # Member accounts keep the 3-tag cap, so "authenticated" alone misleads
        try:
            async with self._session.get(
                    "https://danbooru.donmai.us/profile.json",
                    headers=self._auth,
                    timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    # non-200 here means bad credentials — this must not
                    # print as a successful authentication
                    self.log(f"Could not verify Danbooru credentials (HTTP {resp.status}) — continuing as {self.dan_login} (unverified).")
                    return
                prof = await resp.json()
                if not isinstance(prof, dict):
                    prof = {}
                name = prof.get("name") if isinstance(prof.get("name"), str) else self.dan_login
                tier = prof.get("level_string") if isinstance(prof.get("level_string"), str) else ""
                if tier.lower() == "member":
                    self.log(f"Authenticated as {name} ({tier} — 3-tag search limit still applies; higher tiers raise it)")
                elif tier:
                    self.log(f"Authenticated as {name} ({tier})")
                else:
                    self.log(f"Authenticated as {name}")
        except Exception as e:
            # an exception here must not print as successful authentication
            self.log(f"Could not verify Danbooru credentials ({type(e).__name__}) — continuing as {self.dan_login} (unverified).")

    async def scraper_task(self):
        self.log(f"Initializing worker for tag: '{self.original_tag}'" + (f" (rating: {self.rating_display})" if self.rating_display else ""))
        if INVALID_RATING in self.rating_allowed:
            self.log(f"Unrecognized rating '{self.rating}' — refusing to download unfiltered. Fix the rating selection.")
            return
        if self._auth:
            await self._log_auth_status()

        collected_count = 0
        page = 1
        # page number + limit on the server side: keep the size constant or
        # later pages offset back onto posts already fetched
        page_limit = min(200, self.amount) if self.amount > 0 else 200

        consecutive_errors = 0
        retried_rate_limit = False
        made_dirs = set()
        seen_pages = set()
        while not self.stop_event.is_set() and (self.amount == 0 or collected_count < self.amount):
            try:
                self.log(f"Scanning API... (Page {page})")

                async with self._session.get("https://danbooru.donmai.us/posts.json",
                    params={"tags": self.api_tag, "page": page, "limit": page_limit},
                    headers=self._auth) as resp:
                    if resp.status in [403, 429]:
                        # one transient rate-limit hit should not kill a long
                        # run — pause once, refetch the same page
                        if not retried_rate_limit:
                            retried_rate_limit = True
                            self.log(f"HTTP {resp.status} — waiting 30s, then retrying page {page}")
                            await self._sleep_or_stop(30)
                            continue
                        self.log(f"ERROR {resp.status}. Change proxy.")
                        break
                    if resp.status == 401 and self._auth:
                        self.log("Auth failed — check your Danbooru username/API key in Options.")
                        break
                    if resp.status == 422:
                        n = len(self.original_tag.split())
                        if self._auth:
                            self.log(f"ERROR 422: query exceeds your account's tag limit — your query has {n} tags. Reduce tags and retry.")
                        else:
                            self.log(f"ERROR 422: Danbooru allows max 3 search tags without login "
                                     f"(rating excluded) — your query has {n}. Add your login + API key "
                                     f"in Options, or reduce tags.")
                        break
                    resp.raise_for_status()

                    posts = await resp.json()

                if not isinstance(posts, list):
                    self.log(f"Unexpected response shape: {str(posts)[:200]}")
                    break

                if not posts:
                    if page == 1:
                        self.log(f"ZERO images found for '{self.api_tag}'.")
                    else:
                        self.log("End of database reached.")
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
            for post in posts:
                if self.stop_event.is_set() or (0 < self.amount <= collected_count):
                    break
                if not isinstance(post, dict):
                    continue

                post_rating = str_field(post, "rating").strip().lower()
                if self.rating_allowed and post_rating not in self.rating_allowed:
                    continue

                # the original only — large_file_url is a 1280px sample
                url = str_field(post, "file_url")
                if not url:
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
                filename = sanitize_filename(f"{post_id}.{ext}")
                rating_label = folder_component(self.rating_map.get(post_rating, "Unknown"), fallback="Unknown")
                rating_dir = os.path.join(self.tag_dir, rating_label, media_subdir(ext))
                if rating_dir not in made_dirs:
                    safe_ensure_dir(rating_dir)
                    made_dirs.add(rating_dir)
                filepath = os.path.join(rating_dir, filename)

                tags_raw = str_field(post, "tag_string")
                tags_list = [t.strip() for t in tags_raw.split() if t.strip()]

                artists = [t.strip() for t in str_field(post, "tag_string_artist").split() if t.strip()]
                characters = [t.strip() for t in str_field(post, "tag_string_character").split() if t.strip()]
                copyrights = [t.strip() for t in str_field(post, "tag_string_copyright").split() if t.strip()]
                metadata_tags = [t.strip() for t in str_field(post, "tag_string_meta").split() if t.strip()]

                artist_set = set(artists)
                char_set = set(characters)
                copy_set = set(copyrights)
                meta_set = set(metadata_tags)
                tags_list = [t for t in tags_list if t not in artist_set and t not in char_set and t not in copy_set and t not in meta_set]

                if await self.enqueue_download(url, filepath, filename, tags_list, artists, characters, copyrights, metadata_tags, source_md5=post.get("md5")):
                    collected_count += 1

            page += 1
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


def worker_danbooru(tag, amount, rating, exclusions, net_config):
    worker = DanbooruWorker(tag, amount, rating, exclusions, net_config)
    worker.run()
