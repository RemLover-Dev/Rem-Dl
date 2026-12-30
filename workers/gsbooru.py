import asyncio
import os
from typing import cast

import aiohttp

try:
    from workers import INVALID_RATING, BaseWorker, parse_rating_codes, str_field
except ImportError:
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from workers import INVALID_RATING, BaseWorker, parse_rating_codes, str_field

from core.database import DATABASE_DIR, DatabaseManager
from core.shared import (
    TAG_TYPE_MAP,
    folder_component,
    media_subdir,
    safe_ensure_dir,
    sanitize_filename,
)

POSTS_API = "https://gsbooru.org/api/posts"
TAGS_API = "https://gsbooru.org/api/tags"
TAG_TYPES_FILE = os.path.join(DATABASE_DIR, "gsbooru_tag_types.json")

# API schema: rating is an integer {0: g, 1: s, 2: q, 3: e}
RATING_WORD_BY_INT = {0: "general", 1: "sensitive", 2: "questionable", 3: "explicit"}


class GsbooruWorker(BaseWorker):

    def __init__(self, tag, amount, rating, exclusions, net_config):
        super().__init__("gsbooru", "Gsbooru", amount, net_config)

        self.original_tag = str(tag or "").strip().lower()
        self.rating = rating
        self.exclusions = exclusions if isinstance(exclusions, list) else []
        self._rating_param_rejected = False
        self.api_key = os.getenv("GSBOORU_API_KEY", "")
        # persistent across runs — known tags never refetch (verified types only)
        cached = DatabaseManager.load_json(TAG_TYPES_FILE)
        self.tag_cache = dict(cached) if isinstance(cached, dict) else {}
        self._last_api_launch = 0.0

        # UI sends rating:g / rating:s / rating:q (space-separated when multi).
        # Site has General, Sensitive, and Questionable (rating=e is empty live).
        self.rating_label_map = {
            "general": "Safe",
            "sensitive": "Sensitive",
            "questionable": "Questionable",
            "explicit": "NSFW"
        }
        code_of = {"rating:g": "g", "rating:s": "s", "rating:q": "q",
                   "rating:general": "g", "rating:sensitive": "s",
                   "rating:questionable": "q"}
        code_word = {"g": "general", "s": "sensitive", "q": "questionable"}
        codes, invalid = parse_rating_codes(self.rating, code_of)

        # ponytail: gsbooru ORs comma lists in its rating param (verified live:
        # rating=g,s -> mixed page of g and s). All three needs no param, but
        # the client-side filter stays: explicit (rating=3) must not leak
        # into an explicit g+s+q selection. Typed-but-unrecognized fails
        # closed (sentinel matches nothing), never open to All.
        if invalid:
            self.filter_code = ""
            self.filter_words = {INVALID_RATING}
            self.rating_display = "Invalid"
        elif codes:
            self.filter_code = ",".join(codes) if len(codes) < 3 else ""
            self.filter_words = {code_word[c] for c in codes}
            self.rating_display = ", ".join(
                self.rating_label_map[code_word[c]] for c in codes)
        else:
            self.filter_code = ""
            self.filter_words = set()
            self.rating_display = ""

        # live-verified: gsbooru's tags param has no '-' exclusion
        # ("1girl -bogus_xyz" -> 0 posts) — send positives only and drop
        # excluded tags per-post in the scrape loop
        parts = self.original_tag.split()
        self.exclude_tags = [t[1:].lower() for t in parts if t.startswith("-") and t[1:]]
        self.api_tag = " ".join(t for t in parts if not t.startswith("-"))

        self.safe_tag_name = folder_component(self.api_tag, fallback="all")

        self.tag_dir = os.path.join(
            self.site_root,
            self.safe_tag_name
        )

        safe_ensure_dir(self.tag_dir)

    async def _api_get(self, params, url=POSTS_API):
        """GET a JSON API endpoint with Bearer auth. Returns the parsed dict,
        or None after logging a whitelisted 'API error' line (console-visible)."""
        if not self.api_key:
            self.log("API error: GSBOORU_API_KEY missing in .env — generate one in gsbooru account settings.")
            return None
        headers = {"Authorization": f"Bearer {self.api_key}"}
        last = "unknown error"
        loop = asyncio.get_running_loop()
        for _attempt in range(4):
            if self.stop_event.is_set():
                return None
            # global pacing for this worker: every launch (posts + tags, all
            # concurrent tasks) ≥ 1.1 s after the previous one — the limit is
            # now 1 request/s, held just under it so jitter can't trip 429s
            while True:
                if self.stop_event.is_set():
                    return None
                wait = self._last_api_launch + 1.1 - loop.time()
                if wait <= 0:
                    self._last_api_launch = loop.time()
                    break
                await self._sleep_or_stop(wait)
            try:
                async with self._session.get(
                        url, params=params, headers=headers,
                        timeout=aiohttp.ClientTimeout(total=30)) as resp:
                    if resp.status == 200:
                        data = await resp.json(content_type=None)
                        if isinstance(data, dict) and data.get("status") == "ok":
                            return data
                        # status only — never log raw API bodies verbatim
                        last = f"HTTP {resp.status} (unexpected payload)"
                    elif resp.status == 401:
                        self.log("API error: auth failed (401) — check GSBOORU_API_KEY in .env.")
                        return None
                    elif resp.status == 400 and "rating" in params:
                        # server rejected the comma list (undocumented) — drop it;
                        # the client-side filter still enforces the selection
                        self.log("Notice: API rejected the rating parameter — filtering locally instead.")
                        # remember it: later pages must not resend the param
                        self._rating_param_rejected = True
                        params.pop("rating", None)
                        continue
                    elif resp.status == 429:
                        last = "429 rate limited"
                    else:
                        last = f"HTTP {resp.status}"
            except Exception as e:
                last = type(e).__name__
            await self._sleep_or_stop(5)
        self.log(f"API error: {last}")
        return None

    async def _throttled_get(self, params_list):
        """Run several GETs with up to 3 in flight (the server parallel-handles);
        launch pacing lives in _api_get so every call shares one gate."""
        sem = asyncio.Semaphore(3)

        async def one(p):
            async with sem:
                return await self._api_get(p, url=TAGS_API)

        return await asyncio.gather(*[one(p) for p in params_list])

    async def _fetch_tag_types(self, tag_names):
        had = len(self.tag_cache)
        try:
            await self._fetch_tag_types_impl(tag_names)
        finally:
            # ponytail: save even partial fetches (impl bails on API failure);
            # skip the write when nothing new landed
            if len(self.tag_cache) > had:
                await asyncio.to_thread(DatabaseManager.merge_save_json, TAG_TYPES_FILE, self.tag_cache)

    async def _fetch_tag_types_impl(self, tag_names):
        """Categorize tags via batched prefix lookups on /api/tags (the server
        takes ~3 s per exact query, so group by first letter)."""
        # absent/failed tags are not refetched this run — without this,
        # every page re-ran the whole prefix+exact storm for the same
        # unresolvable tags
        remaining = {t for t in tag_names
                     if isinstance(t, str) and t
                     and t not in self.tag_cache
                     and t not in self._absent_tags
                     and t not in self._failed_tags}
        if not remaining:
            return
        by_char = {}
        for t in remaining:
            by_char.setdefault(t[0].lower(), []).append(t)
        # tags the API named but with an unverifiable type: don't cache a
        # bogus "tag" forever, and don't refetch them this run either
        uncacheable = set()

        def absorb(data, wanted):
            """Cache verified types from one /api/tags payload; wanted maps
            lower-name -> original name and is drained as matches land."""
            tags = data.get("tags")
            if not isinstance(tags, list):
                return
            for t in tags:
                if not isinstance(t, dict) or not isinstance(t.get("name"), str):
                    continue
                orig = wanted.pop(t["name"].lower(), None)
                if orig is None:
                    continue
                ttype = t.get("type")
                if (isinstance(ttype, int) and not isinstance(ttype, bool)
                        and ttype in TAG_TYPE_MAP):
                    self.tag_cache[orig] = TAG_TYPE_MAP[ttype]
                else:
                    uncacheable.add(orig)

        # prefix pages: top 300 per first letter (3 rounds of parallel
        # calls) — much cheaper than one exact query per leftover
        if self.stop_event.is_set():
            return
        for page in (1, 2, 3):
            chars = [ch for ch, names_ in by_char.items()
                     if any(n not in self.tag_cache and n not in uncacheable
                            for n in names_)]
            if not chars:
                break
            results = await self._throttled_get(
                [{"tag_string": f"{ch}*", "limit": 100, "page": page,
                  "sort": "post_count"}
                 for ch in chars])
            failed = False
            for ch, data in zip(chars, results):
                if data is None:
                    failed = True
                    continue
                absorb(data, {n.lower(): n for n in by_char[ch]
                              if n not in self.tag_cache
                              and n not in uncacheable})
            if failed:
                # API failure: everything still unresolved counts as failed
                # this run (retried next run), not absent
                self._failed_tags |= {n for n in remaining
                                      if n not in self.tag_cache
                                      and n not in uncacheable}
                self._absent_tags |= uncacheable
                return

        # final fallback: exact lookups for anything past rank 300
        leftovers = [n for n in remaining
                     if n not in self.tag_cache and n not in uncacheable]
        if leftovers and not self.stop_event.is_set():
            results = await self._throttled_get(
                [{"tag_string": n, "limit": 50} for n in leftovers])
            for name, data in zip(leftovers, results):
                if data is None:
                    self._failed_tags.add(name)
                    continue
                absorb(data, {name.lower(): name})
                if name not in self.tag_cache and name not in uncacheable:
                    # successful fetch, genuinely not there: absent this run
                    self._absent_tags.add(name)
        self._absent_tags |= uncacheable

    def _excluded(self, tag_names):
        return any(isinstance(t, str) and t.lower() in self.exclude_tags
                   for t in tag_names)

    async def scraper_task(self):

        self.log(
            f"Initializing worker for tag: '{self.api_tag}'"
            + (f" (rating: {self.rating_display})" if self.rating_display else "")
        )
        if INVALID_RATING in self.filter_words:
            self.log(f"Unrecognized rating '{self.rating}' — refusing to download unfiltered. Fix the rating selection.")
            return

        page = 1
        seen_pages = set()
        enqueued_total = 0

        # Scan page by page until the requested number of UNIQUE
        # images has been enqueued. Bound on enqueued-this-run only:
        # downloaded_count is a subset of it (completions), so adding
        # the two double-counts a mid-page completion and stops early.
        while (
            not self.stop_event.is_set()
            and (
                self.amount == 0
                or enqueued_total < self.amount
            )
        ):

            params = {
                "tags": self.api_tag,
                "page": page,
                "limit": 100,
            }

            if self.filter_code and not self._rating_param_rejected:
                params["rating"] = self.filter_code

            data = await self._api_get(params)

            if data is None:
                break

            posts = data.get("posts")
            if not isinstance(posts, list):
                posts = []

            if not posts:
                if page == 1:
                    self.log(
                        f"ZERO images found for "
                        f"'{self.original_tag}'."
                    )
                else:
                    self.log("End of database reached.")
                break

            # a server ignoring `page` would loop the same posts forever
            page_sig = tuple(p.get("id") for p in posts if isinstance(p, dict))
            if page_sig and page_sig in seen_pages:
                self.log("API keeps returning the same page — stopping.")
                break
            seen_pages.add(page_sig)

            page_enqueued = 0

            for post in posts:

                if (
                    self.stop_event.is_set()
                    or (0 < self.amount <= enqueued_total)
                ):
                    break

                if not isinstance(post, dict):
                    continue

                if post.get("is_soft_deleted"):
                    continue

                post_id = post.get("id")
                if not post_id:
                    # id-less posts collide on the fallback filename
                    continue

                raw_rating = post.get("rating")
                word = (RATING_WORD_BY_INT.get(raw_rating)
                        if isinstance(raw_rating, int)
                        and not isinstance(raw_rating, bool) else None)

                if (
                    self.filter_words
                    and word not in self.filter_words
                ):
                    continue

                file_url = str_field(post, "file_url")
                if not file_url:
                    continue

                # strip fragment+query before parsing any extension, or
                # "x.jpg?token=.php" / "x.jpg#.php" steer the saved name
                clean_url = file_url.split("#", 1)[0].split("?", 1)[0]
                basename = clean_url.rstrip("/").split("/")[-1]
                ext = (
                    str_field(post, "file_ext").strip().lower().lstrip(".")
                    .split("#", 1)[0].split("?", 1)[0]
                    or (basename.rpartition(".")[2].lower()
                        if "." in basename else "")
                )

                if (
                    ext in ["mp4", "webm", "zip"]
                    and "-video" in self.exclusions
                ):
                    continue

                if (
                    ext in ["jpg", "jpeg", "png", "webp"]
                    and "-image" in self.exclusions
                ):
                    continue

                if (
                    ext == "gif"
                    and "-gif" in self.exclusions
                ):
                    continue

                if ext not in [
                    "jpg", "jpeg", "png", "gif",
                    "webp", "mp4", "webm"
                ]:
                    continue

                # force the validated ext onto the saved name: a basename
                # like "evil.php" must not survive just because file_ext
                # said jpg
                stem = basename.rpartition(".")[0] if "." in basename else basename
                if stem:
                    candidate = sanitize_filename(
                        basename, fallback=f"gsbooru_{post_id}.{ext}")
                    filename = f"{os.path.splitext(candidate)[0]}.{ext}"
                else:
                    filename = f"gsbooru_{post_id}.{ext}"

                rating_label = folder_component(
                    self.rating_label_map.get(
                        cast(str, word),
                        "Unknown"
                    ),
                    fallback="Unknown"
                )

                rating_dir = os.path.join(
                    self.tag_dir,
                    rating_label,
                    media_subdir(ext)
                )

                safe_ensure_dir(rating_dir)

                filepath = os.path.join(
                    rating_dir,
                    filename
                )

                # cheap dupe check first — don't pay tag lookups for posts
                # we won't enqueue anyway (enqueue re-checks below)
                if (filename in self.dl_history
                        or filename in self.queued_items
                        or os.path.exists(filepath)):
                    continue

                # ponytail: the API returns one flat tag_string —
                # categories come from the cached /api/tags lookups
                tag_names = [
                    t
                    for t in str_field(post, "tag_string").split()
                    if t
                ]
                if self._excluded(tag_names):
                    continue
                await self._fetch_tag_types(tag_names)
                (tags_list, artists, characters,
                 copyrights, metadata_tags) = self._categorize_tags(tag_names)

                if await self.enqueue_download(
                    file_url,
                    filepath,
                    filename,
                    tags_list,
                    artists,
                    characters,
                    copyrights,
                    metadata_tags,
                    source_md5=str_field(post, "md5") or None
                ):
                    page_enqueued += 1
                    enqueued_total += 1

            # Wait for this page's downloads and pHash
            # deduplication to finish.
            queue = self.download_queue
            # poll join() so Stop is not stuck behind a hung download
            while (page_enqueued and queue is not None
                   and not self.stop_event.is_set()):
                try:
                    await asyncio.wait_for(queue.join(), 0.5)
                    break
                except asyncio.TimeoutError:
                    continue

            page += 1

            total_pages = data.get("total_pages")

            if (isinstance(total_pages, int)
                    and not isinstance(total_pages, bool)
                    and total_pages and page > total_pages):
                self.log("End of database reached.")
                break

            if (
                not self.stop_event.is_set()
                and (
                    self.amount == 0
                    or enqueued_total < self.amount
                )
            ):
                # API limit: 3 queries / 5 s — never go faster
                await self._sleep_or_stop(
                    max(self.anti_ban_pause, 1.7)
                )

        actual = self.enqueued_count

        # ponytail: stopped runs wind down late — never paint summaries over the next run
        if self.stop_event.is_set():
            return

        if actual == 0:

            self.log(
                "No new images to download."
            )

        else:

            self.check_amount_warning(
                actual
            )




def worker_gsbooru(
    tag,
    amount,
    rating,
    exclusions,
    net_config
):
    worker = GsbooruWorker(
        tag,
        amount,
        rating,
        exclusions,
        net_config
    )

    worker.run()
