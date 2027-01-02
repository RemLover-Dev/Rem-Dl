import os
from urllib.parse import quote, urlsplit

from workers import (BaseWorker, folder_component, http_url,
                     safe_ensure_dir, sanitize_filename)
from core.fastjson import aio_json

GIF_ONLY = {"ngif", "hug", "pat", "cuddle", "tickle", "feed", "slap", "kiss", "smug"}
STATIC_ONLY = {"gecg", "meow", "neko", "lewd", "gasm", "8ball", "avatar", "woof", "fox_girl", "waifu"}
MIXED = {"goose", "wallpaper", "lizard", "span"}


class NekosLifeWorker(BaseWorker):
    def __init__(self, category, amount, net_config, fmt="both"):
        super().__init__("nekos_life", "Nekos.life", amount, net_config)
        self.category = str(category or "").strip().split()[0][:64] \
            if str(category or "").strip() else "neko"
        self.safe_category = folder_component(self.category, fallback="neko")
        self.fmt = fmt if fmt in ("both", "gif", "image") else "both"
        # lewd/gasm are adult categories — stored rating beats the
        # inherently-safe gallery rule for nekos.life
        self.rating_canon = "explicit" if self.category in ("lewd", "gasm") else "safe"

        self.gifs_root = os.path.join(self.site_root, "Gifs")
        self.images_root = os.path.join(self.site_root, "Images")
        self.api_base = "https://nekos.life/api/v2"
        self.fetch_url = f"{self.api_base}/img/{quote(self.category, safe='')}"

    async def scraper_task(self):
        if self.category in GIF_ONLY:
            self.log(f"Initializing worker for category: '{self.category}' [GIF ONLY]")
        elif self.category in STATIC_ONLY:
            self.log(f"Initializing worker for category: '{self.category}' [STATIC ONLY]")
        elif self.category in MIXED:
            self.log(f"Initializing worker for category: '{self.category}' [MIXED] [Format: {self.fmt}]")
        else:
            self.log(f"Initializing worker for category: '{self.category}' [UNKNOWN TYPE]")

        collected_count = 0
        consecutive_failures = 0
        max_retries = 3
        # random API, no cursor: end after 20 consecutive all-duplicate rounds
        dead_rounds = 0

        while not self.stop_event.is_set() and (self.amount == 0 or collected_count < self.amount):
            try:
                self.log("Scanning API...")
                async with self._session.get(self.fetch_url) as resp:
                    if resp.status in [403, 429]:
                        self.log(f"API BAN ({resp.status}). Change VPN node.")
                        break
                    resp.raise_for_status()
                    data = await aio_json(resp)

                url = data.get("url") if isinstance(data, dict) else None
                if not http_url(url):
                    self.log("No URL in response.")
                    break
                consecutive_failures = 0
            except Exception as e:
                consecutive_failures += 1
                self.log(f"Network delay, retrying... ({consecutive_failures}/{max_retries}) ({e})")
                if consecutive_failures >= max_retries:
                    self.log(f"API unreachable after {max_retries} attempts. Skipping.")
                    break
                await self._sleep_or_stop(5)
                continue

            if self.stop_event.is_set():
                break

            before = collected_count
            raw_filename = urlsplit(url).path.rsplit('/', 1)[-1]
            filename = sanitize_filename(raw_filename, fallback="neko.jpg")
            is_gif = filename.lower().endswith(".gif")

            if self.category in MIXED:
                # filtered rounds count as dead rounds — an API that only
                # serves the other format used to loop forever
                if self.fmt == "gif" and not is_gif or self.fmt == "image" and is_gif:
                    dead_rounds += 1
                    if dead_rounds >= 20:
                        self.log("API keeps returning the wrong format — stopping.")
                        break
                    if not self.stop_event.is_set():
                        await self._sleep_or_stop(self.anti_ban_pause)
                    continue

            type_dir = os.path.join(self.gifs_root if is_gif else self.images_root, self.safe_category)
            safe_ensure_dir(type_dir)
            filepath = os.path.join(type_dir, filename)

            if await self.enqueue_download(url, filepath, filename, [self.category], [],
                                           rating=self.rating_canon):
                collected_count += 1

            if before == collected_count:
                dead_rounds += 1
                if dead_rounds >= 20:
                    self.log("API keeps returning duplicates — pool exhausted, skipping.")
                    break
            else:
                dead_rounds = 0

            if not self.stop_event.is_set() and (self.amount == 0 or collected_count < self.amount):
                await self._sleep_or_stop(self.anti_ban_pause)

        actual = self.enqueued_count
        # ponytail: stopped runs wind down late — never paint summaries over the next run
        if self.stop_event.is_set():
            return
        self.finish_summary(actual)


def worker_nekos_life(category, amount, net_config, fmt="both"):
    worker = NekosLifeWorker(category, amount, net_config, fmt)
    worker.run()
