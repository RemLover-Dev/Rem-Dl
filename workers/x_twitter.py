import asyncio
import io
import os
import re

import aiohttp
from PIL import Image, ImageChops

from core.database import DATABASE_DIR
from core.shared import (
    BaseDownloader,
    folder_component,
    media_subdir,
    validated_session_get,
)

# session store lives with the other per-install runtime state, not the cwd
TWSCRAPE_DB = os.path.join(DATABASE_DIR, "x_accounts.db")

_HANDLE_RE = re.compile(r"(?:twitter\.com|x\.com)/@?([A-Za-z0-9_]+)", re.IGNORECASE)

# Artists upload one wide artwork as a post of vertical strips (X caps image
# size, so slicing preserves detail). Seams are continuous (mean edge diff
# ~3-25); unrelated images score ~70+, so 35 separates them cleanly.
_SEAM_MAX_DIFF = 35
_STITCH_MAX_BYTES = 80 * 1024 * 1024


def stitch_strips(blobs):
    """Return one image (PNG bytes) when blobs are vertical strips of the same
    picture, else None. Conservative: equal heights and every seam continuous."""
    if len(blobs) < 2:
        return None
    try:
        ims = [Image.open(io.BytesIO(b)).convert("RGB") for b in blobs]
    except Exception:
        return None
    if len({im.height for im in ims}) != 1:
        return None
    for left, right in zip(ims, ims[1:]):
        edge = ImageChops.difference(
            left.crop((left.width - 1, 0, left.width, left.height)),
            right.crop((0, 0, 1, right.height))).convert("L")
        hist = edge.histogram()
        if sum(i * n for i, n in enumerate(hist)) / left.height > _SEAM_MAX_DIFF:
            return None
    out = Image.new("RGB", (sum(im.width for im in ims), ims[0].height))
    x = 0
    for im in ims:
        out.paste(im, (x, 0))
        x += im.width
    buf = io.BytesIO()
    out.save(buf, format="PNG")  # lossless: the strips are already X's JPEGs
    return buf.getvalue()


class XWorker(BaseDownloader):
    """Downloads original-size photos from an X (Twitter) profile via twscrape.

    Login uses the user's own account credentials, stored once in
    x_accounts.db (twscrape's session store) — never pasted cookies, never
    the official API. Later runs reuse the stored session.
    """

    def __init__(self, tag, amount, net_config):
        super().__init__("x", "X", amount, net_config)
        self.handle = self.normalize_handle(tag)
        self.profile_dir = os.path.join(
            self.site_root, folder_component(self.handle, fallback=self.handle))

    @staticmethod
    def normalize_handle(raw):
        """Accept profile URLs (twitter.com/x.com) or bare handles."""
        raw = (raw or "").strip()
        if not raw:
            return ""
        m = _HANDLE_RE.search(raw)
        if m:
            return m.group(1)
        return raw.lstrip("@").rstrip("/")

    @staticmethod
    def orig_photo_url(url):
        """Force ?name=orig (original size). Returns (extension, url)."""
        base, _, query = (url or "").partition("?")
        ext = None
        _, _, suffix = base.rpartition(".")
        if suffix and "/" not in suffix and 1 <= len(suffix) <= 5:
            ext = suffix.lower()
        if ext is None:
            m = re.search(r"format=([a-z0-9]+)", query, re.IGNORECASE)
            if m:
                ext = m.group(1).lower()
        ext = ext or "jpg"
        path = base if base.rpartition(".")[2].lower() == ext else f"{base}.{ext}"
        return ext, f"{path}?name=orig"

    @staticmethod
    def build_filename(tweet_id, index, ext):
        return f"{tweet_id}_{index}.{(ext or 'jpg').lower().lstrip('.')}"

    @staticmethod
    def build_tags(tweet):
        """Hashtags (lowercase, no #, deduped). The artist pill already
        carries the creator, so no artist tag here."""
        tags, seen = [], set()
        for t in (tweet.hashtags or []):
            t = (t or "").strip().lstrip("#").lower()
            if t and t not in seen:
                seen.add(t)
                tags.append(t)
        return tags

    def _loguru_sink(self, message):
        # forward twscrape's own logger (rate-limit waits, login failures,
        # blocks) into the worker console so waiting is visible
        self.log(message.record["message"])

    async def _fetch(self, url):
        """Bytes for one photo, or None (the pipeline retries it by URL)."""
        session = getattr(self, "_session", None) or self.session
        for _ in range(2):
            try:
                async with validated_session_get(
                        session, url,
                        timeout=aiohttp.ClientTimeout(total=60, connect=10, sock_read=30),
                        resolve=not getattr(self, "proxy", None)) as r:
                    r.raise_for_status()
                    return await r.read()
            except Exception:
                await asyncio.sleep(1)
        return None

    async def _fetch_all(self, urls):
        return await asyncio.gather(*(self._fetch(u) for u in urls))

    @staticmethod
    def auth_mode(net_config):
        if (net_config.get("x_cookies") or "").strip():
            return "cookies"
        return "none"

    @staticmethod
    def load_cookie_string(val):
        """Accept a cookies file path, a Netscape cookies.txt export, or a
        raw `auth_token=...; ct0=...` / JSON cookie string. Returns the
        string twscrape's parse_cookies understands."""
        val = (val or "").strip()
        if os.path.isfile(val):
            # cookie files are Netscape .txt or JSON exports — an extension
            # gate keeps this paste-a-path feature from opening anything else
            if os.path.splitext(val)[1].lower() not in ('.txt', '.json'):
                return val
            try:
                with open(val, "r", encoding="utf-8", errors="replace") as f:
                    val = f.read().strip()
            except OSError:
                return val
        # Netscape format: domain<TAB>flag<TAB>path<TAB>secure<TAB>expiry<TAB>name<TAB>value
        if "\t" in val and "auth_token=" not in val.split("\n", 1)[0]:
            pairs = []
            for line in val.splitlines():
                line = line.removeprefix("#HttpOnly_")
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) >= 7:
                    pairs.append(f"{parts[5]}={parts[6]}")
            if pairs:
                return "; ".join(pairs)
        return val

    async def _ensure_account(self, pool):
        """Add the .env account to the pool store (idempotent). twscrape
        never updates an existing row, so cookie changes replace the stored
        copy — that forces one fresh session."""
        username = (self.net_config.get("x_username") or "").strip()
        if not username:
            raise ValueError("cookies also need the X Username field "
                             "(the account the cookies belong to)")
        # upsert: refreshes cookies each run, invalidates the stored
        # session when the user rotates them
        await pool.add_account_cookies(
            username, self.load_cookie_string(self.net_config["x_cookies"]))
        # the pool store holds live session cookies (auth_token/ct0) —
        # sqlite creates it world-readable under a normal umask, so tighten
        # it (and any WAL sidecars) like the staged import file and .env
        for suffix in ("", "-wal", "-shm"):
            try:
                os.chmod(TWSCRAPE_DB + suffix, 0o600)
            except OSError:
                pass

    async def scraper_task(self):
        if not self.handle:
            self.log("Enter a username first (e.g. @rem or x.com/rem).")
            return
        try:
            from twscrape import GqlFeaturesOutdatedError
        except ImportError:
            self.log("twscrape is not installed — run: pip install twscrape")
            return

        from loguru import logger as tw_logger
        sink_id = tw_logger.add(self._loguru_sink, level="INFO")
        try:
            from twscrape import API, AccountsPool

            mode = self.auth_mode(self.net_config)
            if mode == "none":
                self.log("No X account configured — set X_COOKIES and X_USERNAME "
                         "in Settings or .env, then run again.")
                return

            pool = AccountsPool(db_file=TWSCRAPE_DB)
            try:
                await self._ensure_account(pool)
            except ValueError as e:
                self.log(f"X cookies not set up: {e}")
                return
            api = API(pool=pool, proxy=self.proxy or None)
            self.log(f"Using cookies for @{self.handle} session.")

            info = await pool.accounts_info()
            if not any(x["logged_in"] for x in info):
                self.log("No X account could log in — fix credentials and run again.")
                return

            self.log(f"Resolving @{self.handle} ...")
            user = await api.user_by_login(self.handle)
            if user is None:
                self.log(f"Profile @{self.handle} not found, private, or suspended.")
                return
            if getattr(user, "protected", False):
                self.log(f"Profile @{self.handle} is private — media is not accessible.")
                return
            self.log(f"Found @{user.username} (id {user.id}) — scanning media tweets...")

            # X's media-tab timeline truncates after a few pages and silently
            # drops the profile's older art (seen live: 27 photos vs 40).
            # SearchTimeline paginates the full history — this query is the
            # media tab's exact equivalent (own media, no retweets).
            q = f"from:{self.handle} filter:media -filter:retweets"
            need = self.amount or 10 ** 9
            collected = 0
            scanned = 0
            async for tweet in api.search(q, limit=-1):
                if self.stop_event.is_set():
                    break
                # the amount counts posts; without this the scan kept paging
                # the whole profile after the last wanted post
                if collected >= need:
                    break
                scanned += 1
                author = (tweet.user.username or "").lower()
                if author != self.handle.lower() or tweet.retweetedTweet is not None:
                    continue  # retweets / quotes of other people
                photos = tweet.media.photos if tweet.media else []
                if not photos:
                    continue
                tags = self.build_tags(tweet)
                pieces = [self.orig_photo_url(p.url) for p in photos]
                # fetch a multi-photo post once: strips of one artwork get
                # stitched into a single image; otherwise each piece is handed
                # to the pipeline as already-fetched bytes (no second transfer)
                blobs = None
                if len(pieces) > 1:
                    blobs = await self._fetch_all([u for _, u in pieces])
                    if sum(len(b) for b in blobs if b) > _STITCH_MAX_BYTES:
                        blobs = None  # shortcut: huge posts stream normally
                stitched = stitch_strips(blobs) if blobs and all(blobs) else None
                if stitched is not None:
                    filename = f"{tweet.id}_1.png"
                    filepath = os.path.join(self.profile_dir, media_subdir("png"), filename)
                    got = await self.enqueue_download(
                        pieces[0][1], filepath, filename, tags,
                        artists=[user.username], prefetched=stitched)
                else:
                    got = False
                    for i, (ext, url) in enumerate(pieces, 1):
                        filename = self.build_filename(tweet.id, i, ext)
                        filepath = os.path.join(self.profile_dir, media_subdir(ext), filename)
                        got |= await self.enqueue_download(
                            url, filepath, filename, tags, artists=[user.username],
                            prefetched=blobs[i - 1] if blobs else None)
                # the amount counts posts, not photos: one sliced artwork is one
                # post, and its pieces must not eat the rest of the limit
                if got:
                    collected += 1
                if scanned % 25 == 0:
                    self.log(f"Scanned {scanned} media tweets ({collected} posts enqueued).")

            if self.stop_event.is_set():
                return
            self.check_amount_warning(collected, "posts")
            self.log(f"Scanned {scanned} media tweets; enqueued {collected} "
                     f"post{'s' if collected != 1 else ''} from @{self.handle}.")
        except GqlFeaturesOutdatedError:
            self.log("twscrape's internal API definitions are outdated — run: pip install -U twscrape")
        finally:
            tw_logger.remove(sink_id)


def worker_x(tag, amount, net_config):
    XWorker(tag, amount, net_config).run()
