import asyncio
import os
import random

from core.shared import await_thread, pace_requests, pace_session
from workers import (BaseWorker, folder_component, http_url,
                     normalize_tags, safe_ensure_dir, sanitize_filename)

# Safeguard importlib.metadata in frozen bundles (e.g. PyInstaller standalone / portable builds)
try:
    import importlib.metadata
    _orig_meta_version = importlib.metadata.version
    _orig_meta_distribution = importlib.metadata.distribution

    class _SafeDistribution:
        def __init__(self, name="rule34Py", ver="4.2.0"):
            self.version = ver
            self.metadata = {"Version": ver, "Name": name}

    def _safe_meta_version(distribution_name):
        try:
            return _orig_meta_version(distribution_name)
        except Exception:
            if distribution_name and str(distribution_name).lower() in (
                "rule34py", "gallery-dl", "gallery_dl"
            ):
                return "4.2.0"
            raise

    def _safe_meta_distribution(distribution_name):
        try:
            return _orig_meta_distribution(distribution_name)
        except Exception:
            if distribution_name and str(distribution_name).lower() in (
                "rule34py", "gallery-dl", "gallery_dl"
            ):
                return _SafeDistribution(str(distribution_name))
            raise

    importlib.metadata.version = _safe_meta_version
    importlib.metadata.distribution = _safe_meta_distribution
except Exception:
    pass

from rule34Py import rule34Py
from rule34Py.tag import TagType


class Rule34Worker(BaseWorker):
    def __init__(self, tag, amount, method, sort_type, sort_order, exclusions, net_config, exclude_ai=False):
        super().__init__("rule34", "Rule34", amount, net_config)
        self.client = None  # created lazily in _create_session
        self.original_tag = str(tag or "").strip().lower()
        self.exclude_ai = exclude_ai
        self.method = method if method in ("and", "or") else "and"
        # sort values are interpolated into the query by rule34Py — allowlist
        # them so a payload can't smuggle extra metatags
        self.sort_type = sort_type if sort_type in ("id", "score") else "id"
        self.sort_order = sort_order if sort_order in ("asc", "desc") else "desc"
        self.exclusions = exclusions if isinstance(exclusions, list) else []

        # rule34Py interpolates tags into the URL unencoded: strip the
        # characters that would inject/overwrite query params
        tag_list = [t.strip().translate(str.maketrans("", "", "&#={}"))
                    for t in self.original_tag.split() if t.strip()]
        tag_list = [t for t in tag_list if t]
        if len(tag_list) > 10:
            self.log("Warning: Max 10 tags allowed! Truncating your list...")
            tag_list = tag_list[:10]

        self.tag_list = tag_list
        tags = []
        if self.method == "or":
            if any(t.startswith('-') for t in tag_list):
                self.log("Error: Cannot use negative (-tag) in OR method.")
                self.log("Auto-switching to AND method...")
                tags.extend(tag_list)
            else:
                tags.append(" ~ ".join(tag_list))
        else:
            tags.extend(tag_list)

        if self.sort_order == "desc":
            tags.append(f"sort:{self.sort_type}")
        else:
            tags.append(f"sort:{self.sort_type}:{self.sort_order}")

        if self.exclusions:
            tags.extend(e for e in self.exclusions if isinstance(e, str))

        self.api_tags = tags
        self.log(f"Final Payload sent to rule34Py: {tags}")

        clean_folder_name = " ".join([t for t in tag_list if not t.startswith('-')])
        self.safe_tag = folder_component(clean_folder_name.replace("~", ""), fallback="mixed_tags")
        self.tag_dir = os.path.join(self.site_root, self.safe_tag)
        safe_ensure_dir(self.tag_dir)

    async def _create_session(self):
        session = await super()._create_session()
        client = rule34Py()
        api_key = (os.getenv("RULE34_API_KEY") or "").strip()
        user_id_raw = (os.getenv("RULE34_USER_ID") or "0").strip()
        try:
            user_id = int(user_id_raw)
        except ValueError:
            user_id = 0

        # rule34Py refuses every request without both credentials — there is
        # no anonymous mode; fail fast with the real requirement instead of
        # 5 retries and a misleading "check your VPN"
        self._has_creds = bool(api_key and user_id)
        if self._has_creds:
            client.api_key = api_key
            setattr(client, "user_id", user_id)
            self.log("API credentials loaded from .env")
        else:
            self.log("Rule34 requires an API key + user ID (Options tab) — "
                     "the API rejects anonymous requests.")

        if self.net_config.get("use_proxy"):
            p = self.net_config.get("proxy_url")
            client.session.proxies = {"http": p, "https": p}
            client.session.verify = self._verify_tls()
        else:
            client.session.proxies = {"http": "", "https": "", "no_proxy": "*"}
            client.session.verify = self._verify_tls()

        # rule34Py's sync session is shared across search threads:
        # pace + serialize request initiation like every other worker
        pace_session(client.session)
        self.client = client
        return session

    async def scraper_task(self):
        self.log("Initializing worker... [RULE34PY LIBRARY MODE]")
        # _create_session sets _has_creds; default True keeps direct
        # scraper_task calls with an injected client (tests) working
        if not getattr(self, "_has_creds", True):
            self.log("Aborting: set RULE34_API_KEY and RULE34_USER_ID first.")
            return

        collected_count = 0
        page = 0
        # page_id is a page number and the API offsets by limit: a shrinking
        # per-page limit made later pages re-serve earlier posts
        page_limit = min(1000, self.amount) if self.amount > 0 else 100

        while not self.stop_event.is_set() and (self.amount == 0 or collected_count < self.amount):
            self.log(f"Scanning via rule34Py... (Page {page})")
            results = None
            malformed = False
            max_retries = 5

            for attempt in range(max_retries):
                try:
                    await pace_requests()
                    results = await await_thread(self.client.search, self.api_tags, page_id=page, limit=page_limit, exclude_ai=self.exclude_ai)
                    break
                except TypeError as e:
                    # malformed API payload (lib choking on shape): never
                    # report this as "zero images" — that's a different lie
                    self.log(f"Rule34 returned a malformed response ({e}) — treating as error, not empty.")
                    malformed = True
                    results = []
                    break
                except Exception as e:
                    if attempt < max_retries - 1:
                        self.log(f"Search error (attempt {attempt+1}/{max_retries}): {e} — retrying in 3s...")
                        await self._sleep_or_stop(3)
                    else:
                        self.log(f"Search error after {max_retries} attempts: {e}")
                        results = None

            if malformed:
                break

            if results is None:
                self.log("Failed to connect to Rule34 after 5 attempts. Check your VPN/Proxy.")
                break

            if not results:
                if page == 0:
                    self.log(f"ZERO images found for {self.api_tags}.")
                else:
                    self.log("End of database reached.")
                break

            for result in results:
                if self.stop_event.is_set() or (0 < self.amount <= collected_count):
                    break
                # rule34Py puts mp4s in .video with .image empty — without
                # the fallback every mp4 post was silently skipped
                file_url = getattr(result, "image", "") or getattr(result, "video", "")
                if not http_url(file_url):
                    continue

                # strip query/fragment first: "file.jpg?client=1" must yield
                # jpg, not "jpg?client=1" (exclusion filters then never match)
                ext = file_url.split('?')[0].split('#')[0].rsplit('.', 1)[-1].lower()
                if ext not in ["jpg", "jpeg", "png", "gif", "webp", "mp4", "webm", "zip"]:
                    continue

                if ext in ["mp4", "webm", "zip"] and "-video" in self.exclusions:
                    continue
                if ext in ["jpg", "jpeg", "png", "webp"] and "-image" in self.exclusions:
                    continue
                if ext == "gif" and "-gif" in self.exclusions:
                    continue

                post_id = getattr(result, 'id', None) or getattr(result, "hash", None) \
                    or random.randint(1000, 99999)
                filename = sanitize_filename(f"{post_id}.{ext}", fallback=f"r34_{post_id}.jpg")
                filepath = os.path.join(self.tag_dir, filename)

                tags_raw = getattr(result, 'tags', [])
                if isinstance(tags_raw, list) and tags_raw and all(isinstance(t, str) for t in tags_raw):
                    # old lib shape: plain strings — keep them as general tags
                    # instead of silently losing every tag
                    tags_list = [t.strip() for t in tags_raw if t.strip()]
                    artists, characters, copyrights, metadata_tags = [], [], [], []
                elif isinstance(tags_raw, list):
                    buckets = {TagType.ARTIST: [], TagType.CHARACTER: [],
                               TagType.COPYRIGHT: [], TagType.METADATA: [],
                               TagType.TAG: []}
                    for t in tags_raw:
                        bucket = buckets.get(getattr(t, 'type', None))
                        if bucket is not None and isinstance(
                                getattr(t, 'tag', None), str) and t.tag:
                            bucket.append(t.tag)
                    artists = buckets[TagType.ARTIST]
                    characters = buckets[TagType.CHARACTER]
                    copyrights = buckets[TagType.COPYRIGHT]
                    metadata_tags = buckets[TagType.METADATA]
                    tags_list = buckets[TagType.TAG]
                    if not (tags_list or artists or characters or copyrights):
                        # tag_info missing upstream: fall back to the raw
                        # tag string the lib kept, if any
                        raw_str = getattr(result, "_tags_str", None)
                        if isinstance(raw_str, list):
                            tags_list = [t for t in raw_str if isinstance(t, str) and t]
                elif isinstance(tags_raw, str):
                    # single pass; prefix order artist>character>copyright
                    # >meta matches the old sequential strip chain
                    artists, characters, copyrights, metadata_tags = [], [], [], []
                    tags_list = []
                    for t in tags_raw.split():
                        if t.startswith("artist:"):
                            artists.append(t[7:])
                        elif t.startswith("character:"):
                            characters.append(t[10:])
                        elif t.startswith("copyright:"):
                            copyrights.append(t[10:])
                        elif t.startswith("meta:"):
                            metadata_tags.append(t[5:])
                        else:
                            tags_list.append(t)
                else:
                    tags_list = []
                    artists, characters, copyrights, metadata_tags = [], [], [], []

                # rule34Py maps the API's JSON `hash` (the source md5) to the
                # Post.hash property — `pHash` in the lib is a local variable
                tags_list = normalize_tags(tags_list)
                artists = normalize_tags(artists)
                characters = normalize_tags(characters)
                copyrights = normalize_tags(copyrights)
                metadata_tags = normalize_tags(metadata_tags)
                if await self.enqueue_download(file_url,
                    filepath,
                    filename,
                    tags_list,
                    artists,
                    characters,
                    copyrights,
                    metadata_tags,
                    source_md5=getattr(result, "hash", None)):
                    collected_count += 1

            page += 1
            if not self.stop_event.is_set() and (self.amount == 0 or collected_count < self.amount):
                delay = random.uniform(self.anti_ban_pause, self.anti_ban_pause + 2.0)
                self.log(f"Anti-ban pause... ({delay:.1f}s)")
                await self._sleep_or_stop(delay)

        actual = self.enqueued_count
        # ponytail: stopped runs wind down late — never paint summaries over the next run
        if self.stop_event.is_set():
            return
        self.finish_summary(actual)


def worker_rule34(tag, amount, method, sort_type, sort_order, exclusions, net_config, exclude_ai=False):
    worker = Rule34Worker(tag, amount, method, sort_type, sort_order, exclusions, net_config, exclude_ai)
    worker.run()
