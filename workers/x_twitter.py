import asyncio
import io
import threading
import math
import os
import re

import aiohttp
from PIL import Image, ImageChops

from core import fastjson as json
from core.database import DATABASE_DIR
from core.shared import (
    await_thread,
    folder_component,
    media_subdir,
    validated_session_get,
)
from workers import BaseWorker, http_url, normalize_tags

# session store lives with the other per-install runtime state, not the cwd
TWSCRAPE_DB = os.path.join(DATABASE_DIR, "x_accounts.db")
# One twscrape pool DB, two users (this download worker and the X
# tag watcher): concurrent add_account_cookies/search sessions on
# the same account row corrupt each other's session state, so every
# pool use serializes on this lock. Held across the scan: the pool
# session, not just the sqlite file, is the shared resource.
TWSCRAPE_DB_LOCK = threading.Lock()

_HANDLE_RE = re.compile(r"(?:twitter\.com|x\.com)/@?([A-Za-z0-9_]+)", re.IGNORECASE)
_HANDLE_OK_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
# X serves photos only in these formats; anything else in a media URL
# (exe/svg/html from a hostile or corrupted payload) must never reach disk
_PHOTO_EXTS = frozenset({"jpg", "jpeg", "png", "webp", "gif"})
# twscrape's cookie auth needs exactly these two; importing a whole browser
# export would park unrelated sites' session cookies in the pool DB
_COOKIE_NAMES = frozenset({"auth_token", "ct0"})
_COOKIE_DOMAINS = ("x.com", "twitter.com")

# Artists upload one wide artwork as a post of vertical strips (X caps image
# size, so slicing preserves detail). Seams are continuous (mean edge diff
# ~3-25); unrelated images score ~70+, so 35 separates them cleanly.
_SEAM_MAX_DIFF = 35
_STITCH_MAX_BYTES = 80 * 1024 * 1024
_STITCH_MAX_PIXELS = 100_000_000
# a near-constant edge column (solid sky/border) matches ANY neighbour with
# a similar border, so a low seam diff there proves nothing — stddev below
# this is "no signal", and the pieces download separately instead
_SEAM_MIN_EDGE_STDDEV = 2.0


def _edge_stddev(im, x):
    hist = im.crop((x, 0, x + 1, im.height)).convert("L").histogram()
    n = sum(hist) or 1
    mean = sum(i * c for i, c in enumerate(hist)) / n
    return math.sqrt(sum(c * (i - mean) ** 2 for i, c in enumerate(hist)) / n)


def stitch_strips(blobs):
    """Return one image (PNG bytes) when blobs are vertical strips of the same
    picture, else None. Conservative: equal heights and every seam continuous.
    Any failure returns None — the caller downloads the pieces separately."""
    try:
        if not blobs or len(blobs) < 2:
            return None
        opened = [Image.open(io.BytesIO(b)) for b in blobs]
        if len({im.height for im in opened}) != 1:
            return None
        # cap before convert()/Image.new allocate: a decompression bomb in
        # one strip must not OOM the worker (bytes were already capped)
        if sum(im.width * im.height for im in opened) > _STITCH_MAX_PIXELS:
            return None
        ims = [im.convert("RGB") for im in opened]
        for left, right in zip(ims, ims[1:]):
            if (_edge_stddev(left, left.width - 1) < _SEAM_MIN_EDGE_STDDEV
                    or _edge_stddev(right, 0) < _SEAM_MIN_EDGE_STDDEV):
                return None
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
    except Exception:
        return None


class XWorker(BaseWorker):
    """Downloads original-size photos from an X (Twitter) profile via twscrape.

    Login uses the user's own account credentials, stored once in
    x_accounts.db (twscrape's session store) — never pasted cookies, never
    the official API. Later runs reuse the stored session.
    """

    def __init__(self, tag, amount, net_config):
        super().__init__("x", "X", amount, net_config)
        self.handle = self.normalize_handle(tag)
        # fallback is a constant, never the raw handle: an invalid handle
        # must not become a folder name
        self.profile_dir = os.path.join(
            self.site_root, folder_component(self.handle, fallback="misc"))

    @staticmethod
    def normalize_handle(raw):
        """Accept profile URLs (twitter.com/x.com) or bare handles.
        Anything that is not a legal X handle (1-15 word chars) -> ""
        so the caller's empty-tag guard aborts instead of searching junk."""
        if not isinstance(raw, str):
            return ""
        raw = raw.strip()
        if not raw:
            return ""
        m = _HANDLE_RE.search(raw)
        handle = m.group(1) if m else raw.lstrip("@").rstrip("/")
        return handle if _HANDLE_OK_RE.match(handle) else ""

    @staticmethod
    def orig_photo_url(url):
        """Force ?name=orig (original size). Returns (extension, url), or
        (None, None) when the URL names a non-photo extension — callers
        skip those pieces instead of saving an exe/svg/html as a photo."""
        if not http_url(url):
            return None, None
        # fragment first: ".../AbC.jpg#x" / "?format=exe#y" must not smuggle
        # an extension past the allowlist (or into the filename)
        base, _, query = url.strip().split("#", 1)[0].partition("?")
        ext = None
        _, _, suffix = base.rpartition(".")
        if suffix and "/" not in suffix and 1 <= len(suffix) <= 5:
            ext = suffix.lower()
        if ext is None:
            m = re.search(r"format=([a-z0-9]+)", query, re.IGNORECASE)
            if m:
                ext = m.group(1).lower()
        if ext is not None and ext not in _PHOTO_EXTS:
            return None, None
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
        for t in (getattr(tweet, "hashtags", None) or []):
            if not isinstance(t, str):
                continue  # a malformed payload must not kill the tweet
            t = t.strip().lstrip("#").lower()[:200]
            if t and t not in seen:
                seen.add(t)
                tags.append(t)
            if len(tags) >= 100:
                break
        return normalize_tags(tags)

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
                    # cap while streaming, not after: r.read() would buffer
                    # an unbounded body before the stitch byte check saw it
                    chunks, got = [], 0
                    async for chunk in r.content.iter_chunked(65536):
                        got += len(chunk)
                        if got > _STITCH_MAX_BYTES:
                            return None
                        chunks.append(chunk)
                    return b"".join(chunks)
            except Exception:
                await self._sleep_or_stop(1)
        return None

    async def _fetch_all(self, urls):
        return await asyncio.gather(*(self._fetch(u) for u in urls))

    @staticmethod
    def auth_mode(net_config):
        cookies = (net_config or {}).get("x_cookies")
        if isinstance(cookies, str) and cookies.strip():
            return "cookies"
        return "none"

    @staticmethod
    def _cookie_domain_ok(domain):
        domain = str(domain or "").strip().lower().lstrip(".")
        return any(domain == d or domain.endswith("." + d)
                   for d in _COOKIE_DOMAINS)

    @staticmethod
    def load_cookie_string(val):
        """Accept a cookies file path, a Netscape cookies.txt export, or a
        raw `auth_token=...; ct0=...` / JSON cookie string. Returns the
        string twscrape's parse_cookies understands — only the two cookies
        it needs, and only from x.com/twitter.com rows: a full browser
        export must not park other sites' sessions in the pool DB."""
        if not isinstance(val, str):
            return ""
        val = val.strip()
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
            found = {}
            for line in val.splitlines():
                line = line.removeprefix("#HttpOnly_")
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if (len(parts) >= 7 and parts[5] in _COOKIE_NAMES
                        and XWorker._cookie_domain_ok(parts[0])):
                    # exports often carry both .twitter.com and .x.com
                    # rows; emit each name once, x.com winning
                    dom0 = parts[0].strip().lower().lstrip(".")
                    prio = 2 if dom0 == "x.com" or dom0.endswith(".x.com") else 1
                    if prio >= found.get(parts[5], (0, ""))[0]:
                        found[parts[5]] = (prio, parts[6])
            return "; ".join(f"{k}={v}" for k, (_p, v) in found.items())
        # JSON export: [{"name":..,"value":..,"domain":..}, ...] (or a
        # {"cookies": [...]} wrapper / plain {name: value} map)
        if val[:1] in ("[", "{"):
            try:
                data = json.loads(val)
            except ValueError:
                data = None
            entries = None
            if isinstance(data, list):
                entries = data
            elif isinstance(data, dict) and isinstance(data.get("cookies"), list):
                entries = data["cookies"]
            elif isinstance(data, dict):
                entries = [{"name": k, "value": v} for k, v in data.items()]
            if entries is not None:
                found = {}
                for e in entries:
                    if not isinstance(e, dict) or e.get("name") not in _COOKIE_NAMES:
                        continue
                    # domainless entries (name/value map) have no site to
                    # check; a stated domain must be X's
                    if e.get("domain") and not XWorker._cookie_domain_ok(e["domain"]):
                        continue
                    if e.get("value") is not None:
                        dom = str(e.get("domain") or "").strip().lower().lstrip(".")
                        prio = 2 if dom == "x.com" or dom.endswith(".x.com") else 1 if dom else 0
                        if prio >= found.get(e["name"], (-1, ""))[0]:
                            found[e["name"]] = (prio, e["value"])
                return "; ".join(f"{k}={v}" for k, (_p, v) in found.items())
        # raw header string: keep only the two twscrape cookies
        if "=" in val:
            found = {}
            for part in val.split(";"):
                name, sep, value = part.strip().partition("=")
                if sep and name.strip() in _COOKIE_NAMES:
                    found[name.strip()] = value.strip()  # last wins, once
            return "; ".join(f"{k}={v}" for k, v in found.items())
        return val

    @staticmethod
    def _tighten_pool_db(create=False):
        """The pool store holds live session cookies (auth_token/ct0) —
        sqlite creates it world-readable under a normal umask, so pre-create
        it owner-only and tighten it (and any WAL sidecars) after pool use,
        like the staged import file and .env."""
        if create:
            try:
                os.makedirs(os.path.dirname(TWSCRAPE_DB), exist_ok=True)
                fd = os.open(TWSCRAPE_DB, os.O_CREAT | os.O_WRONLY, 0o600)
                os.close(fd)
            except OSError:
                pass
        for suffix in ("", "-wal", "-shm"):
            try:
                os.chmod(TWSCRAPE_DB + suffix, 0o600)
            except OSError:
                pass

    async def _ensure_account(self, pool):
        """Add the .env account to the pool store (idempotent). twscrape
        never updates an existing row, so cookie changes replace the stored
        copy — that forces one fresh session."""
        username = self.net_config.get("x_username")
        username = username.strip() if isinstance(username, str) else ""
        if not username:
            raise ValueError("cookies also need the X Username field "
                             "(the account the cookies belong to)")
        self._tighten_pool_db(create=True)
        # upsert: refreshes cookies each run, invalidates the stored
        # session when the user rotates them
        await pool.add_account_cookies(
            username, self.load_cookie_string(self.net_config.get("x_cookies")))
        self._tighten_pool_db()

    async def scraper_task(self):
        # Serialize against the X watcher (and other X downloads) on
        # the shared twscrape pool; see TWSCRAPE_DB_LOCK. Acquired
        # off the event loop so a waiting scan does not stall it.
        await asyncio.to_thread(TWSCRAPE_DB_LOCK.acquire)
        try:
            if self.stop_event.is_set():
                return
            await self._scraper_task_locked()
        finally:
            TWSCRAPE_DB_LOCK.release()

    async def _scraper_task_locked(self):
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

            self._tighten_pool_db(create=True)
            pool = AccountsPool(db_file=TWSCRAPE_DB)
            try:
                await self._ensure_account(pool)
            except ValueError as e:
                self.log(f"X cookies not set up: {e}")
                return
            api = API(pool=pool, proxy=self.proxy or None)
            self.log(f"Using cookies for @{self.handle} session.")

            info = await pool.accounts_info()
            if not any(isinstance(x, dict) and x.get("logged_in") for x in info or []):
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
            seen_ids = set()
            repeated = 0
            async for tweet in api.search(q, limit=-1):
                if self.stop_event.is_set():
                    break
                # the amount counts posts; without this the scan kept paging
                # the whole profile after the last wanted post
                if collected >= need:
                    break
                scanned += 1
                # a cursor that stops advancing re-yields the same window
                # forever; 50 already-seen tweets in a row means no new
                # posts are coming, whatever the cursor claims
                try:
                    if tweet.id in seen_ids:
                        repeated += 1
                        if repeated >= 50:
                            self.log("Search stopped returning new tweets — ending scan.")
                            break
                        continue
                    seen_ids.add(tweet.id)
                    repeated = 0
                except TypeError:
                    pass  # unhashable id: dedup just doesn't apply
                try:
                    got = await self._handle_tweet(tweet, user)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    # one malformed tweet must not kill the whole scan
                    self.log(f"Skipping tweet {getattr(tweet, 'id', '?')}: {e}")
                    continue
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
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # clean log, not a traceback death in the worker thread
            self.log(f"X scan failed: {e}")
        finally:
            self._tighten_pool_db()
            tw_logger.remove(sink_id)

    async def _handle_tweet(self, tweet, user):
        """Enqueue one media tweet's photos. True when anything enqueued."""
        author = ""
        if getattr(tweet, "user", None) is not None:
            author = (tweet.user.username or "").lower()
        if author != self.handle.lower() or tweet.retweetedTweet is not None:
            return False  # retweets / quotes of other people
        photos = tweet.media.photos if tweet.media else []
        if not photos:
            return False
        tags = self.build_tags(tweet)
        pieces = [p for p in (self.orig_photo_url(getattr(ph, "url", None))
                              for ph in photos) if p[0] is not None]
        if not pieces:
            return False
        filenames = [self.build_filename(tweet.id, i, ext)
                     for i, (ext, _u) in enumerate(pieces, 1)]
        # fetch a multi-photo post once: strips of one artwork get
        # stitched into a single image; otherwise each piece is handed
        # to the pipeline as already-fetched bytes (no second transfer).
        # Skip the prefetch when every piece is already known — enqueue
        # would only drop them after we paid for the bytes.
        blobs = None
        if len(pieces) > 1 and not all(
                name in self.dl_history or name in self.queued_items
                for name in filenames):
            blobs = await self._fetch_all([u for _e, u in pieces])
            if sum(len(b) for b in blobs if b) > _STITCH_MAX_BYTES:
                blobs = None  # shortcut: huge posts stream normally
        # PIL decode/stitch/encode is CPU-heavy — off the event loop
        stitched = await await_thread(stitch_strips, blobs) \
            if blobs and all(blobs) else None
        if stitched is not None:
            filename = f"{tweet.id}_1.png"
            filepath = os.path.join(self.profile_dir, media_subdir("png"), filename)
            return await self.enqueue_download(
                pieces[0][1], filepath, filename, tags,
                artists=[user.username], prefetched=stitched)
        got = False
        for i, ((ext, url), filename) in enumerate(zip(pieces, filenames)):
            filepath = os.path.join(self.profile_dir, media_subdir(ext), filename)
            got |= await self.enqueue_download(
                url, filepath, filename, tags, artists=[user.username],
                prefetched=blobs[i] if blobs else None)
        return got


def worker_x(tag, amount, net_config):
    XWorker(tag, amount, net_config).run()
