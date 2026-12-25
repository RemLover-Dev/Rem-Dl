import asyncio
import os
import random

from core.shared import pace_requests
from workers import BaseWorker, folder_component, safe_ensure_dir, sanitize_filename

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
        self.original_tag = tag.strip().lower()
        self.exclude_ai = exclude_ai
        self.method = method
        self.sort_type = sort_type
        self.sort_order = sort_order
        self.exclusions = exclusions

        tag_list = [t.strip() for t in self.original_tag.split() if t.strip()]
        if len(tag_list) > 10:
            self.log("Warning: Max 10 tags allowed! Truncating your list...")
            tag_list = tag_list[:10]

        self.tag_list = tag_list
        tags = []
        if method == "or":
            if any(t.startswith('-') for t in tag_list):
                self.log("Error: Cannot use negative (-tag) in OR method.")
                self.log("Auto-switching to AND method...")
                tags.extend(tag_list)
            else:
                tags.append(" ~ ".join(tag_list))
        else:
            tags.extend(tag_list)

        if sort_order == "desc":
            tags.append(f"sort:{sort_type}")
        else:
            tags.append(f"sort:{sort_type}:{sort_order}")

        if exclusions:
            tags.extend(exclusions)

        self.api_tags = tags
        self.log(f"Final Payload sent to rule34Py: {tags}")

        clean_folder_name = " ".join([t for t in tag_list if not t.startswith('-')])
        self.safe_tag = folder_component(clean_folder_name.replace("~", ""), fallback="mixed_tags")
        self.tag_dir = os.path.join(self.site_root, self.safe_tag)
        safe_ensure_dir(self.tag_dir)

    async def _create_session(self):
        session = await super()._create_session()
        client = rule34Py()
        api_key = os.getenv("RULE34_API_KEY", "")
        user_id_raw = os.getenv("RULE34_USER_ID", "0")
        user_id = int(user_id_raw) if user_id_raw.isdigit() else 0

        if api_key and user_id:
            client.api_key = api_key
            setattr(client, "user_id", user_id)
            self.log("API credentials loaded from .env")
        else:
            self.log("No API credentials found. Running in anonymous mode.")

        if self.net_config.get("use_proxy"):
            p = self.net_config.get("proxy_url")
            client.session.proxies = {"http": p, "https": p}
            client.session.verify = self.net_config.get("verify_tls", True)
        else:
            client.session.proxies = {"http": "", "https": "", "no_proxy": "*"}
            client.session.verify = self.net_config.get("verify_tls", True)

        self.client = client
        return session

    async def scraper_task(self):
        self.log("Initializing worker... [RULE34PY LIBRARY MODE]")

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
                    results = await asyncio.to_thread(self.client.search, self.api_tags, page_id=page, limit=page_limit, exclude_ai=self.exclude_ai)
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

            had_valid = False
            for result in results:
                if self.stop_event.is_set() or (0 < self.amount <= collected_count):
                    break
                file_url = result.image
                if not file_url:
                    continue

                # strip the query first: "file.jpg?client=1" must yield jpg,
                # not "jpg?client=1" (exclusion filters then never match)
                ext = file_url.split('?')[0].split('.')[-1].lower()

                if ext in ["mp4", "webm", "zip"] and "-video" in self.exclusions:
                    continue
                if ext in ["jpg", "jpeg", "png", "webp"] and "-image" in self.exclusions:
                    continue
                if ext == "gif" and "-gif" in self.exclusions:
                    continue

                post_id = getattr(result, 'id', random.randint(1000, 99999))
                filename = sanitize_filename(f"{post_id}.{ext}", fallback=f"r34_{post_id}.jpg")
                filepath = os.path.join(self.tag_dir, filename)

                tags_raw = getattr(result, 'tags', [])
                if isinstance(tags_raw, list):
                    artists = [t.tag for t in tags_raw if hasattr(t, 'type') and t.type == TagType.ARTIST]
                    characters = [t.tag for t in tags_raw if hasattr(t, 'type') and t.type == TagType.CHARACTER]
                    copyrights = [t.tag for t in tags_raw if hasattr(t, 'type') and t.type == TagType.COPYRIGHT]
                    metadata_tags = [t.tag for t in tags_raw if hasattr(t, 'type') and t.type == TagType.METADATA]
                    tags_list = [t.tag for t in tags_raw if hasattr(t, 'type') and t.type == TagType.TAG]
                elif isinstance(tags_raw, str):
                    tags_list = [t.strip() for t in tags_raw.split() if t.strip()]
                    artists = [t.replace("artist:", "", 1) for t in tags_list if t.startswith("artist:")]
                    tags_list = [t for t in tags_list if not t.startswith("artist:")]
                    characters = [t.replace("character:", "", 1) for t in tags_list if t.startswith("character:")]
                    tags_list = [t for t in tags_list if not t.startswith("character:")]
                    copyrights = [t.replace("copyright:", "", 1) for t in tags_list if t.startswith("copyright:")]
                    tags_list = [t for t in tags_list if not t.startswith("copyright:")]
                    metadata_tags = [t.replace("meta:", "", 1) for t in tags_list if t.startswith("meta:")]
                    tags_list = [t for t in tags_list if not t.startswith("meta:")]
                else:
                    tags_list = [str(t).strip() for t in tags_raw if str(t).strip()]
                    artists, characters, copyrights, metadata_tags = [], [], [], []

                # rule34Py maps the API's JSON `hash` (the source md5) to the
                # Post.hash property — `pHash` in the lib is a local variable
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
                    had_valid = True

            page += 1
            if had_valid and not self.stop_event.is_set() and (self.amount == 0 or collected_count < self.amount):
                delay = random.uniform(self.anti_ban_pause, self.anti_ban_pause + 2.0)
                self.log(f"Anti-ban pause... ({delay:.1f}s)")
                await self._sleep_or_stop(delay)

        actual = self.enqueued_count
        # ponytail: stopped runs wind down late — never paint summaries over the next run
        if self.stop_event.is_set():
            return
        if actual == 0:
            self.log("No new images to download.")
        else:
            self.check_amount_warning(actual)


def worker_rule34(tag, amount, method, sort_type, sort_order, exclusions, net_config, exclude_ai=False):
    worker = Rule34Worker(tag, amount, method, sort_type, sort_order, exclusions, net_config, exclude_ai)
    worker.run()
