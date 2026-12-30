import os
from urllib.parse import quote, urlsplit

from workers import BaseWorker, folder_component, safe_ensure_dir, sanitize_filename


class NekosBestWorker(BaseWorker):
    def __init__(self, category, amount, net_config):
        super().__init__("neko", "Nekos.best", amount, net_config)
        # the dropdown sends a space-joined list; single strings still work
        # dedupe: a duplicated category survived exhaustion removal and
        # kept polling a dead pool
        self.categories = list(dict.fromkeys(
            c for c in str(category or "").replace(",", " ").split() if c)) or ["neko"]
        safe_cat = folder_component(self.categories[0], fallback="neko")
        self.cat_dir = os.path.join(self.site_root, safe_cat)
        safe_ensure_dir(self.cat_dir)

    async def scraper_task(self):
        self.log(f"Initializing worker for categories: {', '.join(self.categories)}")

        collected_count = 0
        max_retries = 3
        # per-category failures: one bad category must not poison the rest
        failures = {}
        cats = list(self.categories)
        idx = 0
        # the API returns random images with no cursor: track all-duplicate
        # rounds per category so one exhausted pool cannot end the others
        dead_rounds = {cat: 0 for cat in cats}

        while not self.stop_event.is_set() and cats and (self.amount == 0 or collected_count < self.amount):
            # round-robin: spread batches across the selected categories
            cat = cats[idx % len(cats)]
            idx += 1
            batch_size = min(20, self.amount - collected_count if self.amount > 0 else 20)
            fetch_url = f"https://nekos.best/api/v2/{quote(cat, safe='')}?amount={batch_size}"

            try:
                self.log("Scanning API...")
                async with self._session.get(fetch_url) as resp:
                    if resp.status in [403, 429]:
                        self.log(f"API BAN ({resp.status}). Change VPN node.")
                        break
                    resp.raise_for_status()
                    data = await resp.json()

                results = data.get("results", []) if isinstance(data, dict) else []
                if not isinstance(results, list):
                    results = []
                failures[cat] = 0
                if not results:
                    self.log(f"End of database reached for '{cat}'.")
                    cats.remove(cat)
                    dead_rounds.pop(cat, None)
                    if cats:
                        idx = 0
                        await self._sleep_or_stop(self.anti_ban_pause)
                    continue
            except Exception as e:
                failures[cat] = failures.get(cat, 0) + 1
                self.log(f"Network delay, retrying... ({failures[cat]}/{max_retries}) ({e})")
                if failures[cat] >= max_retries:
                    self.log(f"Category '{cat}' unreachable after {max_retries} attempts. Skipping it.")
                    if cat in cats:
                        cats.remove(cat)
                    dead_rounds.pop(cat, None)
                    if cats:
                        idx = 0
                    continue
                await self._sleep_or_stop(5)
                continue

            cat_dir = os.path.join(self.site_root, folder_component(cat, fallback="neko"))
            safe_ensure_dir(cat_dir)
            before = collected_count
            for item in results:
                if self.stop_event.is_set() or (0 < self.amount <= collected_count):
                    break
                if not isinstance(item, dict):
                    continue
                url = item.get("url")
                if not isinstance(url, str) or not url:
                    continue
                raw_filename = urlsplit(url).path.rsplit('/', 1)[-1]
                filename = sanitize_filename(raw_filename, fallback="neko.jpg")
                filepath = os.path.join(cat_dir, filename)
                # image categories carry artist_name; GIF categories only anime_name
                artist_name = item.get("artist_name")
                artists = [artist_name] if isinstance(artist_name, str) and artist_name else []
                # anime_name is the series title — copyright bucket, GIFs only
                anime_name = item.get("anime_name")
                copyrights = [anime_name] if isinstance(anime_name, str) and anime_name else []
                if await self.enqueue_download(url, filepath, filename, [cat],
                                               artists, copyrights=copyrights):
                    collected_count += 1

            if before == collected_count:
                dead_rounds[cat] = dead_rounds.get(cat, 0) + 1
                if dead_rounds[cat] >= 20:
                    self.log(f"API keeps returning duplicates for '{cat}' — pool exhausted, skipping.")
                    cats.remove(cat)
                    dead_rounds.pop(cat, None)
                    if cats:
                        idx = 0
                    continue
            else:
                dead_rounds[cat] = 0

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


def worker_nekos_best(category, amount, net_config):
    worker = NekosBestWorker(category, amount, net_config)
    worker.run()
