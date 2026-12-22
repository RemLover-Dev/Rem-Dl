import asyncio
from abc import ABC, abstractmethod

from core.database import DatabaseManager
from core.shared import (
    BaseDownloader,
    folder_component,
    media_subdir,
    safe_ensure_dir,
    safe_filepath,
    sanitize_filename,
    sanitize_path_component,
)

__all__ = [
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

    @abstractmethod
    async def scraper_task(self):
        """Core scraping logic. Must be an async coroutine."""
        ...

    def _categorize_tags(self, tag_names):
        artists, characters, copyrights, metadata_tags, general = [], [], [], [], []
        for t in tag_names:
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
        uncached = [t for t in tag_names
                    if t not in self.tag_cache and t not in self._absent_tags]
        if not uncached:
            return self.tag_cache
        # ponytail: concurrent — sequential per-tag requests stalled every page
        sem = asyncio.Semaphore(sem_limit)

        async def query_one(tag_name):
            async with sem:
                # ponytail: 3 attempts — a transient failure must not leave
                # a tag miscategorized for this whole run
                fetched = False
                for attempt in range(3):
                    fetched = False
                    try:
                        fetched = await attempt_one(tag_name)
                    except Exception:
                        fetched = False
                    if fetched:
                        break
                    await asyncio.sleep(0.5 * (attempt + 1))
                # ponytail: a tag that never comes back stays uncached —
                # caching a failure would mislabel it forever; only a 200
                # that processed-and-found-nothing counts as absent
                if fetched and tag_name not in self.tag_cache:
                    self._absent_tags.add(tag_name)
                await asyncio.sleep(0.2)

        await asyncio.gather(*[query_one(t) for t in uncached])
        # merge-on-save: concurrent same-site workers each save their whole
        # cache — union with what's on disk so nobody's fetches are lost
        def _merge_save():
            existing = DatabaseManager.load_json(types_file)
            if isinstance(existing, dict):
                self.tag_cache = {**existing, **self.tag_cache}
            DatabaseManager.save_json(types_file, self.tag_cache)
        await asyncio.to_thread(_merge_save)
        return self.tag_cache
