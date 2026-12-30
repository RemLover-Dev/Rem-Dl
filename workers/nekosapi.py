import os

from core.shared import (
    BaseDownloader,
    folder_component,
    safe_ensure_dir,
    sanitize_filename,
)
from workers import INVALID_RATING, parse_rating_codes

# API rating codes -> canonical gallery ratings (API words differ from the
# gallery's safe/sensitive/questionable/explicit: suggestive, borderline)
NEKOSAPI_RATING_CANON = {"safe": "safe", "suggestive": "sensitive",
                         "borderline": "questionable", "explicit": "explicit"}

class NekosApiWorker(BaseDownloader):
    def __init__(self, tags, amount, rating, net_config):
        super().__init__("nekosapi", "NekosAPI", amount, net_config)
        self.tags = [t.strip() for t in str(tags or "").split(",") if t.strip()]
        self.exclusions = []
        for t in self.tags[:]:
            if t.startswith("-"):
                self.exclusions.append(t[1:])
                self.tags.remove(t)
        if not self.tags:
            self.tags = ["kemonomimi"]
        self.rating_map = {"safe": "Safe", "suggestive": "Sensitive",
                           "borderline": "Questionable", "explicit": "NSFW"}
        # canonical gallery names alias onto API words; comma lists split;
        # typed-but-unrecognized rating fails closed, never open to All
        code_of = {c: c for c in self.rating_map}
        code_of.update({f"rating:{c}": c for c in self.rating_map})
        code_of.update({"sensitive": "suggestive", "questionable": "borderline",
                        "nsfw": "explicit"})
        codes, invalid = parse_rating_codes(rating, code_of)
        self.rating_codes = codes
        self.rating_allowed = {INVALID_RATING} if invalid else set(codes)
        # nekosapi natively ORs comma lists in the rating param (verified live)
        # — full set and "All Ratings" both mean no server-side filter
        self.api_rating = ",".join(codes) if len(codes) < len(self.rating_map) else ""
        self.rating_display = ", ".join(self.rating_map[c] for c in codes)

        self.api_base = "https://api.nekosapi.com/v4"
        safe_tag_folder = folder_component("_".join(self.tags), fallback="kemonomimi")
        self.tag_dir = os.path.join(self.site_root, safe_tag_folder)
        # per-image rating dirs: every file lands under its OWN API rating —
        # an All Ratings (or multi-rating) run never piles mixed ratings into
        # one folder, so the path itself always states the rating
        self.rating_dirs = {c: folder_component(lbl, fallback="All Ratings")
                            for c, lbl in self.rating_map.items()}
        # images the API gives no rating to (only an All Ratings run lets them
        # past the safety net) have nothing better to go by
        self.fallback_dir = "All Ratings"
        safe_ensure_dir(self.tag_dir)

    def _query_params(self, limit, offset):
        params = {"limit": limit, "offset": offset}
        if self.tags: params["tags"] = ",".join(self.tags)
        if self.exclusions: params["without_tags"] = ",".join(self.exclusions)
        if self.api_rating: params["rating"] = self.api_rating
        return params

    async def scraper_task(self):
        self.log(f"Initializing worker for tags: {self.tags}")
        self.log(f"Rating: {self.rating_display or 'All Ratings'}")
        if INVALID_RATING in self.rating_allowed:
            self.log("Unrecognized rating — refusing to download unfiltered. Fix the rating selection.")
            return

        need = self.amount or 200
        collected = 0
        offset = 0
        batch_size = 50
        dead_rounds = 0

        while collected < need and not self.stop_event.is_set():
            round_start = collected
            params = self._query_params(min(batch_size, need - collected), offset)

            try:
                async with self._session.get(f"{self.api_base}/images", params=params) as resp:
                    if resp.status in (403, 429):
                        self.log(f"API BAN ({resp.status}). Change VPN node.")
                        break
                    resp.raise_for_status()
                    data = await resp.json()

                images = data.get("items", []) if isinstance(data, dict) else []
                if not isinstance(images, list):
                    images = []
                if not images:
                    self.log("No new images to download.")
                    break
            except Exception as e:
                self.log(f"API error: {e}")
                break

            for img in images:
                if self.stop_event.is_set() or collected >= need: break
                if not isinstance(img, dict):
                    continue
                img_rating = img.get("rating")
                img_rating = img_rating.strip().lower() if isinstance(img_rating, str) else ""
                # safety net for anything the server-side rating filter let through
                if self.rating_allowed and img_rating not in self.rating_allowed:
                    continue
                url = img.get("url")
                if not isinstance(url, str) or not url: continue
                img_id = img.get("id")
                if not isinstance(img_id, (str, int)) or img_id == "":
                    continue
                ext = url.rsplit(".", 1)[-1].split("?")[0]
                if ext.lower() not in {"jpg", "jpeg", "png", "webp", "gif", "bmp", "tiff"}:
                    ext = "jpg"
                filename = sanitize_filename(f"{img_id}.{ext}", fallback=f"nekosapi_{img_id}.jpg")
                folder = self.rating_dirs.get(img_rating) or self.fallback_dir
                filepath = os.path.join(self.tag_dir, folder, filename)
                raw_t = img.get("tags")
                tag_list = self.tags + ([t for t in raw_t if isinstance(t, str) and t]
                                        if isinstance(raw_t, list) else [])
                artist_name = img.get("artist_name")
                artists = [artist_name] if isinstance(artist_name, str) and artist_name else []
                if await self.enqueue_download(url, filepath, filename, tag_list, artists,
                                               rating=NEKOSAPI_RATING_CANON.get(img_rating)):
                    collected += 1

            # stagnation guard: if the API ignores offset (same page
            # forever) every round is filtered/deduped and collected never
            # moves — stop instead of hammering it until manual Stop
            if collected == round_start:
                dead_rounds += 1
                if dead_rounds >= 3:
                    self.log("No new images added in 3 rounds — stopping.")
                    break
            else:
                dead_rounds = 0
            if collected >= need or not images: break
            offset += len(images)
            if not self.stop_event.is_set():
                await self._sleep_or_stop(self.anti_ban_pause)

        # ponytail: stopped runs wind down late — never paint summaries over the next run
        if self.stop_event.is_set():
            return
        if collected:
            self.log(f"Enqueued {collected} item{'s' if collected != 1 else ''}.")


def worker_nekosapi(tags, amount, rating, net_config):
    NekosApiWorker(tags, amount, rating, net_config).run()
