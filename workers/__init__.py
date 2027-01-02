import asyncio
from abc import ABC, abstractmethod
from urllib.parse import urlsplit

from core.database import DatabaseManager
from core.shared import (
    await_thread,
    BaseDownloader,
    folder_component,
    media_subdir,
    safe_ensure_dir,
    safe_filepath,
    sanitize_filename,
    sanitize_path_component,
)

INVALID_RATING = "__invalid__"


def parse_rating_codes(rating, code_of):
    """(codes, invalid) for a rating filter string.

    Tokens are lowercased, comma/space split and deduped — duplicates used
    to inflate len(codes) so "rating:s rating:s rating:s" collapsed to the
    full set = All Ratings, leaking explicit into a Safe-only run.
    invalid=True when the user typed something but no token was recognized:
    that must fail closed (match nothing), never open to All."""
    if not isinstance(rating, str):
        rating = "" if rating is None else str(rating)
    toks = [t for t in rating.lower().replace(",", " ").split() if t]
    codes = list(dict.fromkeys(code_of[t] for t in toks if t in code_of))
    return codes, bool(toks) and not codes


def normalize_tags(value):
    """Tag tokens deduped (case-insensitive, first spelling kept),
    whitespace/comma split for strings, junk entries dropped."""
    if isinstance(value, str):
        items = value.replace(",", " ").split() if "," in value else value.split()
    elif isinstance(value, (list, tuple, set)):
        items = value
    else:
        return []
    out, seen = [], set()
    for t in items:
        if not isinstance(t, str):
            continue
        t = t.strip()[:200]
        key = t.lower()
        if t and key not in seen:
            seen.add(key); out.append(t)
        if len(out) >= 500:
            break
    return out


def http_url(url):
    """True only for absolute http(s) URLs with a host — API-supplied
    file URLs must never smuggle file:/ftp:/data: or scheme-relative
    targets into the download queue."""
    if not isinstance(url, str):
        return False
    url = url.strip()
    if not url or any(ord(c) <= 32 for c in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") \
        and bool(parts.hostname) and not parts.username \
        and not parts.password  # no credential-bearing file URLs


def str_field(post, key):
    """Payload field as str — explicit null / list / int from a hostile or
    buggy API must not crash post processing outside the fetch try."""
    v = post.get(key)
    return v if isinstance(v, str) else ""


__all__ = [
    "INVALID_RATING",
    "http_url",
    "normalize_tags",
    "parse_rating_codes",
    "str_field",
    "BaseDownloader",
    "BaseWorker",
    "folder_component",
    "media_subdir",
    "safe_ensure_dir",
    "safe_filepath",
    "sanitize_filename",
    "sanitize_path_component"
]


class BaseWorker(BaseDownloader, ABC):
    """Abstract base class for all site-specific scrapers.

    Inherits download-engine capabilities from BaseDownloader and adds
    abstract interface methods that every worker must implement.

    Required overrides:
      - scraper_task()     : async – core scraping logic (inherited from BaseDownloader pattern)

    run() is concrete — every worker shares the same sync entry point.
    Override only if the worker needs setup/teardown (e.g. proxy env save/restore).
    """

    def __init__(self, name, site_folder, amount, net_config):
        super().__init__(name, site_folder, amount, net_config)
        self.tag_cache: dict[str, str | int] = {}
        # tags confirmed absent by a 200 response this run: never persisted
        # (a later run rechecks), but refetching them every page is waste
        self._absent_tags: set[str] = set()
        # tags whose fetch failed all attempts this run: refetching them on
        # every page is hundreds of doomed requests; retry next run instead
        self._failed_tags: set[str] = set()

    @abstractmethod
    async def scraper_task(self):
        """Core scraping logic. Must be an async coroutine."""

    def _categorize_tags(self, tag_names):
        artists, characters, copyrights, metadata_tags, general = [], [], [], [], []
        if isinstance(tag_names, str) or not isinstance(tag_names, (list, tuple, set)):
            tag_names = []
        for t in tag_names:
            if not isinstance(t, str):
                continue
            cat = self.tag_cache.get(t, "tag")
            if cat == "artist": artists.append(t)
            elif cat == "character": characters.append(t)
            elif cat == "copyright": copyrights.append(t)
            elif cat == "metadata": metadata_tags.append(t)
            else: general.append(t)
        return general, artists, characters, copyrights, metadata_tags

    async def _run_tag_fetch(self, tag_names, attempt_one, types_file, sem_limit=4):
        """Shared tag-fetch skeleton (yande/safebooru/konachan/gelbooru):
        uncached filter → Semaphore(sem_limit) → 3-attempt retry with backoff
        → gather → persist. attempt_one(tag) returns True once a 200 was
        processed (exact match stored or genuinely absent); non-200/exception
        retries and a tag that never comes back stays uncached."""
        # no cap: capping made every tag past #150 feed the folder
        # classifier as a miscategorized "tag"; the semaphore keeps the pace
        uncached = list(dict.fromkeys(
            t for t in tag_names
            if isinstance(t, str) and t not in self.tag_cache
            and t not in self._absent_tags and t not in self._failed_tags))
        if not uncached:
            return self.tag_cache
        # ponytail: concurrent — sequential per-tag requests stalled every page
        sem = asyncio.Semaphore(max(1, sem_limit))

        async def query_one(tag_name):
            # ponytail: 3 attempts — a transient failure must not leave
            # a tag miscategorized for this whole run. The semaphore wraps
            # one attempt only: backoff sleeps used to hold a slot (plus a
            # flat 0.2s tail per tag), so a slow host serialized the whole
            # page behind sleeping tasks. Request pacing is the trace
            # hook's job (core.shared pace), not a per-tag sleep.
            fetched = False
            for attempt in range(3):
                fetched = False
                try:
                    async with sem:
                        fetched = await attempt_one(tag_name)
                except Exception as e:
                    # a bug in attempt_one must not look like a network
                    # failure in the logs
                    self.log(f"Tag-type fetch error for '{tag_name}': {type(e).__name__}: {e}")
                    fetched = False
                if fetched:
                    break
                if attempt < 2:
                    await asyncio.sleep(0.5 * (attempt + 1))
            # ponytail: a tag that never comes back stays uncached —
            # caching a failure would mislabel it forever; only a 200
            # that processed-and-found-nothing counts as absent
            if fetched and tag_name not in self.tag_cache:
                self._absent_tags.add(tag_name)
            elif not fetched:
                self._failed_tags.add(tag_name)

        await asyncio.gather(*[query_one(t) for t in uncached])
        # merge-on-save: concurrent same-site workers each save their whole
        # cache — union with what's on disk so nobody's fetches are lost
        def _merge_save():
            self.tag_cache = DatabaseManager.merge_save_json(
                types_file, self.tag_cache)
        await await_thread(_merge_save)
        return self.tag_cache
