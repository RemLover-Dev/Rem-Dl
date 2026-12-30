import os
from urllib.parse import quote

from core.shared import (
    folder_component,
    safe_ensure_dir,
    sanitize_filename,
)
from workers import BaseWorker
from core.fastjson import aio_json


class NekosiaWorker(BaseWorker):
    def __init__(self, tag, amount, rating, net_config):
        super().__init__("nekosia", "Nekosia", amount, net_config)
        self.tag = str(tag or "").strip().lower() or "catgirl"
        toks = self.tag.split()
        non_dash = [t for t in toks if not t.startswith('-')]
        self.category = non_dash[0] if non_dash else "catgirl"
        self.additional = non_dash[1:]
        self.blacklisted = [t[1:] for t in toks if t.startswith('-') and len(t) > 1]
        # the UI sends safe/suggestive; the old map keyed on "sensitive",
        # so every Suggestive run was filed under Safe. Whitelist-normalize:
        # unknown values become safe for BOTH the API param and the folder.
        r = str(rating or "").strip().lower()
        self.rating = {"safe": "safe", "suggestive": "suggestive",
                       "sensitive": "suggestive"}.get(r, "safe")
        self.rating_label = "Sensitive" if self.rating == "suggestive" else "Safe"
        self.rating_canon = "sensitive" if self.rating == "suggestive" else "safe"
        # per-image dirs: the API stamps each image with its own rating
        # and a suggestive run may still return safe images (docs), so
        # the requested rating must never be stamped onto a file
        self._rating_dirs = {}
        self.api_base = "https://api.nekosia.cat/api/v1/images"
        safe_tag_folder = folder_component(self.tag, fallback="catgirl")
        self.tag_dir = os.path.join(self.site_root, safe_tag_folder)
        safe_rating_label = folder_component(self.rating_label, fallback="Safe")
        self.rating_dir = os.path.join(self.tag_dir, safe_rating_label)
        safe_ensure_dir(self.rating_dir)

    async def scraper_task(self):
        self.log(f"Initializing worker for tag: {self.tag}")
        self.log(f"Rating: {self.rating}")

        need = self.amount or 200
        collected = 0
        batch_size = 50
        # ponytail: one category per request — several tags go through the
        # "nothing" category with every tag as additionalTags (docs' mechanism)
        if self.additional:
            endpoint_cat = "nothing"
            wanted = [self.category] + self.additional
        else:
            endpoint_cat = self.category
            wanted = []
        seen_ids = set()
        dead_rounds = 0

        while collected < need and not self.stop_event.is_set():
            round_start = collected
            # ponytail: nekosia.cat returns an empty array for count=1; always ask for >=2
            params: dict[str, str | int] = {"count": max(2, min(batch_size, need - collected))}
            if self.rating:
                params["rating"] = self.rating
            if wanted:
                params["additionalTags"] = ",".join(wanted)
            if self.blacklisted:
                params["blacklistedTags"] = ",".join(self.blacklisted)

            try:
                # The endpoint is /api/v1/images/{category/tag}
                async with self._session.get(f"{self.api_base}/{quote(endpoint_cat, safe='')}", params=params) as resp:
                    if resp.status in (403, 429):
                        self.log(f"API BAN ({resp.status}).")
                        break
                    if resp.status == 400:
                        self.log(f"Tag '{self.tag}' not found or invalid criteria.")
                        break
                    resp.raise_for_status()
                    data = await aio_json(resp)

                images = data.get("images", []) if isinstance(data, dict) else []
                if not isinstance(images, list):
                    images = []
                images = [im for im in images if isinstance(im, dict)]
                if not images:
                    self.log("No new images to download.")
                    break
                # ponytail: additionalTags only ranks — enforce the AND
                # ourselves and stop when the API starts repeating images
                def _iid(im):
                    v = im.get("id")
                    return v if isinstance(v, (str, int)) else None
                fresh = [im for im in images if _iid(im) is None or _iid(im) not in seen_ids]
                seen_ids.update(_iid(im) for im in images if _iid(im) is not None)
                if not fresh:
                    dead_rounds += 1
                    if dead_rounds >= 3:
                        self.log("No more new images matching all tags.")
                        break
                    # refetches the API — pause like the normal round end, a
                    # continue here used to hammer the endpoint back-to-back
                    if not self.stop_event.is_set():
                        await self._sleep_or_stop(self.anti_ban_pause)
                    continue
            except Exception as e:
                self.log(f"API error: {e}")
                break

            for img in fresh:
                if self.stop_event.is_set() or collected >= need: break

                # the image's OWN rating decides folder + stored rating;
                # missing/unknown fails closed, and suggestive never
                # passes a Safe run even if the API leaks it
                img_rating = img.get("rating")
                img_rating = img_rating.strip().lower() \
                    if isinstance(img_rating, str) else ""
                if img_rating not in ("safe", "suggestive"):
                    continue
                if self.rating == "safe" and img_rating != "safe":
                    continue
                img_label = "Sensitive" if img_rating == "suggestive" else "Safe"
                img_canon = "sensitive" if img_rating == "suggestive" else "safe"
                img_dir = self._rating_dirs.get(img_label)
                if img_dir is None:
                    img_dir = os.path.join(
                        self.tag_dir,
                        folder_component(img_label, fallback="Safe"))
                    safe_ensure_dir(img_dir)
                    self._rating_dirs[img_label] = img_dir

                if wanted:
                    raw_t = img.get("tags")
                    img_tags = [t.lower() for t in raw_t if isinstance(t, str)] \
                        if isinstance(raw_t, list) else []
                    if not all(w in img_tags for w in wanted):
                        continue

                # Try getting the original image URL, fallback to compressed
                img_data = img.get("image")
                if not isinstance(img_data, dict):
                    continue
                url_data = img_data.get("original") or img_data.get("compressed")
                if not isinstance(url_data, dict):
                    continue
                url = url_data.get("url")
                if not isinstance(url, str) or not url:
                    continue

                img_id = img.get("id")
                if not isinstance(img_id, (str, int)) or img_id == "":
                    continue  # id-less images collide as unknown.<ext>
                ext = url_data.get("extension")
                ext = ext.lower() if isinstance(ext, str) else "jpg"
                if ext not in {"jpg", "jpeg", "png", "webp", "gif", "bmp", "tiff"}:
                    ext = "jpg"
                filename = sanitize_filename(f"{img_id}.{ext}", fallback=f"nekosia_{img_id}.jpg")
                filepath = os.path.join(img_dir, filename)

                raw_t = img.get("tags")
                tags = [t for t in raw_t if isinstance(t, str) and t] \
                    if isinstance(raw_t, list) else []
                attr = img.get("attribution")
                attr = attr if isinstance(attr, dict) else {}
                artist_obj = attr.get("artist")
                artist_name = artist_obj.get("username") if isinstance(artist_obj, dict) else None
                artists = [artist_name] if isinstance(artist_name, str) and artist_name else []
                copyright_str = attr.get("copyright")
                copyrights = [copyright_str] if isinstance(copyright_str, str) and copyright_str else []

                if await self.enqueue_download(url, filepath, filename, tags, artists,
                                               copyrights=copyrights, rating=img_canon):
                    collected += 1

            # fresh IDs that are all already on disk: progress-based stop,
            # the repeated-ID check above never fires on unique IDs
            if collected == round_start:
                dead_rounds += 1
                if dead_rounds >= 3:
                    self.log("No new images added in 3 rounds — stopping.")
                    break
            else:
                dead_rounds = 0
            if collected >= need or not images: break
            if not self.stop_event.is_set():
                await self._sleep_or_stop(self.anti_ban_pause)

        # ponytail: stopped runs wind down late — never paint summaries over the next run
        if self.stop_event.is_set():
            return
        self.finish_summary(collected, enqueued=True)


def worker_nekosia(tag, amount, rating, net_config):
    NekosiaWorker(tag, amount, rating, net_config).run()
