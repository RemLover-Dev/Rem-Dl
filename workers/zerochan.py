import asyncio
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from typing import Any

import urllib3
from curl_cffi import requests as curl_requests

from core import fastjson as _json
from core import media_sandbox
from core.shared import (
    await_thread,
    MAX_DOWNLOAD_BYTES,
    get_following_validated_redirects,
    open_no_follow,
    publish_no_clobber,
    validate_public_url,
    absorb_duplicate,
    check_duplicate,
    folder_component,
    pace_session,
    safe_ensure_dir,
    sanitize_filename,
)
from workers import BaseWorker, http_url

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


class _ZerochanSubtagParser(HTMLParser):
    """Parse sub-tag browser boxes from a Zerochan tag page.

    Targets ``<section class="carousel thumbs"><ul><li>`` entries:
        <li><a href="/Reze+%28Default+Outfit%29" title="235 entries">
        <div class="thumb" data-src="..."></div>
        <p class="outfit">Default Outfit</p></a><i>235</i></li>
    """

    def __init__(self):
        super().__init__()
        self.subtags = []
        self._in_carousel = False
        self._current = None
        self._in_name = False
        self._in_count = False

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        if tag == "section" and "carousel" in (attrs_dict.get("class") or "").split():
            self._in_carousel = True
            return
        if not self._in_carousel:
            return
        if tag == "li":
            self._current = {"name": "", "short": "", "url": "",
                             "count": 0, "thumb": "", "kind": ""}
        elif tag == "a" and self._current is not None and not self._current["url"]:
            href = attrs_dict.get("href") or ""
            if href.startswith("/"):
                self._current["url"] = "https://www.zerochan.net" + href
                self._current["name"] = urllib.parse.unquote_plus(
                    href.rsplit("/", 1)[-1])
            title = attrs_dict.get("title") or ""
            m = re.search(r"(\d+)", title)
            if m:
                self._current["count"] = int(m.group(1))
        elif tag == "div" and self._current is not None:
            if "thumb" in (attrs_dict.get("class") or "").split():
                self._current["thumb"] = attrs_dict.get("data-src", "")
        elif tag == "p" and self._current is not None:
            self._current["kind"] = attrs_dict.get("class", "")
            self._in_name = True
        elif tag == "i" and self._current is not None:
            self._in_count = True

    def handle_data(self, data):
        if self._current is None:
            return
        if self._in_name:
            self._current["short"] += data.strip()
        elif self._in_count:
            m = re.search(r"(\d+)", data)
            if m:
                self._current["count"] = int(m.group(1))

    def handle_endtag(self, tag):
        if tag == "section" and self._in_carousel:
            self._in_carousel = False
        if not self._in_carousel and tag != "li":
            self._in_name = self._in_count = False
            return
        if tag == "p":
            self._in_name = False
        elif tag == "i":
            self._in_count = False
        elif tag == "li" and self._current is not None:
            if self._current["url"]:
                self.subtags.append(self._current)
            self._current = None
            self._in_name = self._in_count = False


def parse_zerochan_subtags(html):
    """Extract sub-tag boxes from raw Zerochan tag-page HTML.

    Returns a list of dicts:
        [{"name": "Reze (Default Outfit)", "short": "Default Outfit",
          "url": "https://www.zerochan.net/Reze+%28Default+Outfit%29",
          "count": 235, "thumb": "https://...", "kind": "outfit"}, ...]
    """
    # slice to the carousel block first: HTMLParser over a whole tag page
    # (~200KB of nav/ads) measured ~68x slower than parsing the block
    start = html.find("carousel")
    if start >= 0:
        start = html.rfind("<section", 0, start)
        end = html.find("</section>", start)
        if start >= 0 and end > start:
            html = html[start:end + len("</section>")]
    parser = _ZerochanSubtagParser()
    try:
        parser.feed(html)
    except Exception:
        pass
    return parser.subtags


class _ZerochanTagParser(HTMLParser):
    """Parse categorized tags from Zerochan post HTML."""

    def __init__(self):
        super().__init__()
        self.tags = []
        self._in_tag_list = False
        self._current_tag = None

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)

        if tag == "ul" and attrs_dict.get("id") == "tags":
            self._in_tag_list = True
            return

        if self._in_tag_list and tag == "li":
            classes = (attrs_dict.get("class") or "").split()
            data_tag = attrs_dict.get("data-tag", "")

            if data_tag and classes:
                category = classes[0]
                primary = "primary" in classes
                favorite = "fav" in classes
                self._current_tag = {
                    "tag": data_tag,
                    "category": category,
                    "primary": primary,
                    "favorite": favorite,
                }

    def handle_endtag(self, tag):
        if tag == "ul" and self._in_tag_list:
            self._in_tag_list = False
        if tag == "li" and self._current_tag is not None:
            self.tags.append(self._current_tag)
            self._current_tag = None


def parse_zerochan_tags(html):
    """Extract categorized tags from raw Zerochan post HTML.

    Returns a list of dicts:
        [{"tag": "Mavuika", "category": "character", "primary": True, "favorite": False}, ...]

    The category comes from the actual CSS class on the <li>, so new
    categories added by Zerochan are handled automatically.
    """
    # same slice-first trick: only the <ul id="tags"> block is parsed
    start = html.find('id="tags"')
    if start >= 0:
        start = html.rfind("<ul", 0, start)
        end = html.find("</ul>", start)
        if start >= 0 and end > start:
            html = html[start:end + len("</ul>")]
    parser = _ZerochanTagParser()
    try:
        parser.feed(html)
    except Exception:
        pass
    return parser.tags


# zerochan serves still images + gif (the static probe only ever tries
# image exts); anything else in a listing URL is not a post image
_IMG_EXTS = frozenset({"jpg", "jpeg", "png", "webp", "gif"})


def _allowed_img_url(url):
    """URL with fragment stripped when it names an allowed image ext, else
    None. Query is ignored for the ext check (and kept: some CDNs sign it),
    so "x.exe?y=.jpg" and "x.jpg#y.exe" both resolve by the real path."""
    if not isinstance(url, str) or not url.strip():
        return None
    if not http_url(url):
        return None
    clean = url.strip().split("#", 1)[0]
    path = clean.split("?", 1)[0]
    ext = path.rpartition(".")[2].lower() if "." in path.rsplit("/", 1)[-1] else ""
    return clean if ext in _IMG_EXTS else None


def _derive_img_url(item):
    # "source" is deliberately absent: ?json returns a pixiv *page* URL there,
    # not an image. id-only items fall through to None so the caller probes
    # static.zerochan.net for the real extension (blind .full.N.jpg is wrong
    # for png/webp posts).
    if not isinstance(item, dict):
        return None
    keys = ["full", "large", "file_url", "src", "url", "image"]
    for k in keys:
        v = _allowed_img_url(item.get(k))
        if v:
            return v
    thumb = item.get("thumb", "")
    if isinstance(thumb, str) and thumb:
        no_thumb = thumb.replace(".thumb.", ".")
        if no_thumb != thumb:
            return _allowed_img_url(no_thumb)
    return None


_CF_MARKERS = ("just a moment", "cf-challenge", "attention required",
               "checking your browser", "checking browser", "cf_chl")


# Windows forbids the characters below (plus control chars) in file/dir
# names. NOTE: ':' must be included — Zerochan tags/filenames contain it
# (e.g. "Rem (Re:Zero)", "Uma.Musume:.Pretty.Derby.full.x.png") and it
# crashes os.makedirs/os.replace with WinError 267/87.
_UNSAFE_PATH_CHARS_RE = re.compile('[<>:"/\\\\|?*\\x00-\\x1f]')


def _looks_like_cf_challenge(status_code, text):
    if status_code in (403, 503):
        lowered = (text or "")[:4000].lower()
        return any(m in lowered for m in _CF_MARKERS)
    return False


class _DummyAsyncSession:
    """Minimal stand-in so BaseDownloader.run_async_loop teardown is a no-op."""
    closed = True

    async def close(self):
        return None


class ZerochanWorker(BaseWorker):
    """Zerochan downloader built entirely on curl_cffi (no gallery-dl).

    Enumeration uses Zerochan's own ``?json`` listing (XML feed as fallback);
    one post-page GET then supplies the categorized tags and the exact
    full-image URL. File downloads always use curl_cffi.

    NOTE: intentionally does NOT use aiohttp anywhere in this worker —
    Cloudflare's "Under Attack" mode fingerprints TLS/JA3, which aiohttp
    cannot impersonate.
    """

    def __init__(self, tag, amount, net_config):
        super().__init__("zero", "Zerochan", amount, net_config)
        self.original_tag = (tag or "").strip()
        self.original_tag_lower = self.original_tag.lower()

        # Excludes ("-male", or a whole ", -Mob Cap" group): zerochan search
        # has no negation (see core/watchers/zerochan.py), so dashed parts
        # must NOT reach encoded_tag — they are kept locally and posts
        # carrying them are dropped before enqueue instead.
        self.exclude_tags = set()
        positive_parts = []
        for part in self.original_tag.split(','):
            part = part.strip()
            if not part:
                continue
            if part.startswith('-'):
                excluded = self._norm_tag(part[1:])
                if excluded:
                    self.exclude_tags.add(excluded)
                continue
            kept = []
            for token in part.split():
                if token.startswith('-') and len(token) > 1:
                    self.exclude_tags.add(self._norm_tag(token[1:]))
                else:
                    kept.append(token)
            if kept:
                positive_parts.append(" ".join(kept))
        clean_tag = " ".join(positive_parts).lower()
        self.safe_tag = folder_component(clean_tag, fallback="misc")
        self.tag_dir = os.path.join(self.site_root, self.safe_tag)
        try:
            os.makedirs(self.tag_dir, exist_ok=True)
        except OSError:
            # Paranoia: never let a weird tag kill the worker thread silently.
            self.safe_tag = "misc"
            self.tag_dir = os.path.join(self.site_root, self.safe_tag)
            os.makedirs(self.tag_dir, exist_ok=True)
        tag_parts = [urllib.parse.quote_plus(p) for p in positive_parts]
        self.encoded_tag = ','.join(tag_parts)

        self._zerochan_user = (net_config.get("zerochan_login", "") or "").strip()
        self._zerochan_pass = (net_config.get("zerochan_password", "") or "").strip()
        # Final fallback: server .env (covers stale page / direct socket calls).
        if not self._zerochan_user:
            self._zerochan_user = (os.getenv("ZEROCHAN_LOGIN", "")
                                   or os.getenv("ZEROCHAN_USERNAME", "")).strip()
        if not self._zerochan_pass:
            self._zerochan_pass = os.getenv("ZEROCHAN_PASSWORD", "").strip()

        self.curl_session = None
        self.proxy = None
        self._logged_in = False
        self._relogin_tried = False
        self._gdl_listing = None
        self._gdl_limit = 200

        if not (self._zerochan_user and self._zerochan_pass):
            self.log("For more access, please set your Zerochan Login in the Settings tab.")


    @staticmethod
    def _norm_tag(tag):
        return " ".join(str(tag or "").replace("_", " ").lower().split())

    def _is_excluded(self, tags):
        """True when any tag matches a dashed exclude. Listing tags may be
        "Category:Name"; categorized metadata is bare names — check both
        the full string and the part after the category colon."""
        if not self.exclude_tags:
            return False
        if isinstance(tags, str):
            tags = tags.split(",")
        for tag in tags or []:
            norm = self._norm_tag(tag)
            if norm in self.exclude_tags:
                return True
            if ":" in norm and norm.partition(":")[2].strip() in self.exclude_tags:
                return True
        return False

    def _post_excluded(self, post):
        return isinstance(post, dict) and self._is_excluded(post.get("tags"))

    # --- session factory (overrides aiohttp) ---
    def _ensure_curl_session(self):
        if self.curl_session is not None:
            return self.curl_session
        s = curl_requests.Session(impersonate="chrome131")
        if self.net_config.get("use_proxy"):
            p = self.net_config.get("proxy_url", "")
            if p:
                s.proxies = {"http": p, "https": p}
                self.proxy = p
        if not self.proxy:
            self.proxy = (os.environ.get("https_proxy") or os.environ.get("http_proxy")
                          or os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY"))
        s.headers.update({
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.zerochan.net/",
        })
        # every curl request (search, probe, download) joins the global ISP pace
        self.curl_session = pace_session(s)
        return self.curl_session

    async def _create_session(self) -> Any:
        """Override: create curl_cffi session instead of aiohttp."""
        self._ensure_curl_session()
        if not getattr(self, "proxy", None):
            self.proxy = None
        return _DummyAsyncSession()

    def _blocking_get(self, url, headers=None, timeout=30, allow_redirects=True):
        session = self._ensure_curl_session()
        kwargs = {"headers": headers or {}, "timeout": timeout,
                  "verify": self._verify_tls()}
        if allow_redirects:
            return get_following_validated_redirects(
                session.get, url, resolve=not getattr(self, "proxy", None),
                **kwargs)
        validate_public_url(url, resolve=not getattr(self, "proxy", None))
        return session.get(url, allow_redirects=False, **kwargs)

    async def _curl_get_text(self, url, headers=None, timeout=30):
        resp = await await_thread(self._blocking_get, url, headers, timeout, True)
        status = int(getattr(resp, "status_code", 0) or 0)
        try:
            text = resp.text or ""
        except Exception:
            try:
                text = resp.content.decode("utf-8", errors="ignore")
            except Exception:
                text = ""
        return status, text, resp

    async def _try_login(self):
        """Best-effort Zerochan login via curl_cffi. Never raises."""
        if not (self._zerochan_user and self._zerochan_pass):
            return False
        try:
            self.log("Authenticating with Zerochan...")
            _status, text, _resp = await self._curl_get_text(
                "https://www.zerochan.net/login", timeout=30)
            token = None
            try:
                m = re.search(r'name=["\'](?:csrf[_-]?token|token)["\'][^>]*value=["\']([^"\']+)["\']',
                              text or "", re.IGNORECASE)
                if m:
                    token = m.group(1)
            except Exception:
                token = None
            # Field set mirrors the proven gallery-dl login (ref/name/password/login).
            payload = {"ref": "/", "name": self._zerochan_user,
                       "password": self._zerochan_pass, "login": "Login"}
            if token:
                payload["csrf_token"] = token
            session = self._ensure_curl_session()
            # credentials must never ride a redirect to another host: POST
            # without following (the session still stores Set-Cookie), and
            # validate the one URL we do send them to
            # blocking DNS — off the event loop
            await await_thread(validate_public_url,
                               "https://www.zerochan.net/login",
                               resolve=not getattr(self, "proxy", None))
            r = await await_thread(
                session.post, "https://www.zerochan.net/login",
                data=payload, timeout=30, allow_redirects=False,
                headers={"Referer": "https://www.zerochan.net/login",
                         "Origin": "https://www.zerochan.net"},
                verify=self._verify_tls())
            body = ""
            try:
                body = (r.text or "")[:4000].lower()
            except Exception:
                pass
            status = int(getattr(r, "status_code", 0) or 0)
            location = ""
            try:
                location = str(r.headers.get("Location", "") or "")
            except Exception:
                pass
            # success is a redirect away from /login (body is empty then);
            # a 200 re-rendering the form means the login was rejected.
            # The account cookies gallery-dl itself checks for (z_id /
            # z_hash) landing in the session jar are the strongest proof:
            # without them every later post-page fetch is anonymous and
            # account-only posts hit the login wall.
            cookie_names = set()
            try:
                jar = getattr(session, "cookies", None)
                if jar is not None:
                    cookie_names = {str(c.name) for c in jar}
            except Exception:
                cookie_names = set()
            ok = ((status in (301, 302, 303, 307, 308)
                   and "/login" not in location)
                  or (status == 200
                      and (self._zerochan_user.lower() in body
                           or "logout" in body))
                  or {"z_id", "z_hash"} <= cookie_names)
            self._logged_in = bool(ok)
            if ok:
                self.log("Zerochan login looks successful.")
            else:
                self.log("Zerochan login uncertain — continuing (anonymous limits may apply).")
            return bool(ok)
        except Exception as e:
            self.log(f"Zerochan login failed ({e}) — continuing anonymously.")
            return False

    # --- ENGINE 1: gallery-dl with the user's login (more images than anon) ---
    _gallery_dl_cmd = None  # cached launcher: [python, -m, gallery_dl] or [binary]

    def _gallery_dl_launcher(self):
        """Resolve how to invoke gallery-dl, preferring the current interpreter."""
        if ZerochanWorker._gallery_dl_cmd is not None:
            return ZerochanWorker._gallery_dl_cmd
        launcher = None
        # A frozen executable is the application, not a Python interpreter:
        # `-m gallery_dl` would launch another app instance. The app's own
        # --rems-gallery-dl self-dispatch (Rems_Dl.py top) runs the bundled
        # gallery_dl module in the child instead.
        if getattr(sys, 'frozen', False):
            launcher = [sys.executable, "--rems-gallery-dl"]
        else:
            try:
                probe = subprocess.run(
                    [sys.executable, "-m", "gallery_dl", "--version"],
                    capture_output=True, text=True, timeout=15, check=False)
                if probe.returncode == 0:
                    launcher = [sys.executable, "-m", "gallery_dl"]
            except Exception:
                launcher = None
        if launcher is None and shutil.which("gallery-dl"):
            launcher = ["gallery-dl"]
        ZerochanWorker._gallery_dl_cmd = launcher
        return launcher

    def _gallery_dl_enumerate(self, tag, page=1, page_size=10):
        """One page of posts via gallery-dl using the Settings login.

        gallery-dl lists the whole tag (up to the run's cap) in a single
        process, so the listing is fetched once and later pages are sliced
        from it. Returns (posts, engine_ok); engine_ok False means
        gallery-dl itself failed and the caller must switch engines.
        """
        listing = getattr(self, "_gdl_listing", None)
        if listing is None:
            # always list the full cap: already-downloaded posts are filtered
            # out below, so a smaller listing would starve a small amount
            posts, engine_ok = self._gallery_dl_list(
                tag, getattr(self, "_gdl_limit", 200))
            if not engine_ok:
                return [], False
            listing = posts
            self._gdl_listing = listing
        start = (page - 1) * page_size
        return listing[start:start + page_size], True

    def _gallery_dl_list(self, tag, limit):
        """Run gallery-dl once for `limit` posts of the tag."""
        username = self._zerochan_user
        password = self._zerochan_pass
        if not (username and password):
            return [], False

        launcher = self._gallery_dl_launcher()
        if launcher is None:
            self.log("gallery-dl not found (no python module, no binary on PATH).")
            return [], False

        base_cmd = list(launcher)
        # Credentials go through a temp gallery-dl config file, never argv —
        # process arguments are readable by any local user via ps. The file
        # is unlinked in the outer finally: popen/proxy/parse failures used
        # to leave live credentials sitting in the temp dir.
        cfg = tempfile.NamedTemporaryFile(
            "w", suffix=".json", prefix="rems-gdl-", delete=False)
        proc = None
        try:
            zerochan_cfg = {"username": username, "password": password}
            proxy_url = self.net_config.get("proxy_url")
            if self.net_config.get("use_proxy") and proxy_url:
                # proxy URL can carry credentials: config file, never
                # argv (ps-readable) — same rule as the login above
                zerochan_cfg["proxy"] = proxy_url
            _json.dump({"extractor": {"zerochan": zerochan_cfg},
                        "downloader": {"proxy": zerochan_cfg.get("proxy", "")}
                        if "proxy" in zerochan_cfg else {}}, cfg)
            cfg.close()
            try:
                os.chmod(cfg.name, 0o600)
            except OSError:
                pass
            base_cmd.extend(["--config", cfg.name])

            # Listing only: the whole tag in one request. The per-post page
            # fetch done by the caller then supplies the exact URL and
            # categorized tags, which keeps gallery-dl's access while
            # skipping its per-post passes.
            base_cmd.append("-j")

            self.log(f"Listing '{self.original_tag}' with gallery-dl "
                     f"(up to {limit} posts)...")
            listing_url = f"https://www.zerochan.net/{tag}"
            cmd = base_cmd + [
                "--range", f"1-{limit}",
                "--input-file", "-",
            ]

            proc = media_sandbox.popen_media(
                cmd, timeout=600, mem_mb=2048,
                stdin=io.BytesIO((listing_url + "\n").encode("utf-8")),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
            # poll in 1s communicate slices so Stop kills the listing
            # promptly instead of after the full 580s timeout; retrying
            # communicate() after TimeoutExpired loses no output
            stdout = stderr = None
            for _ in range(580):
                try:
                    stdout, stderr = proc.communicate(timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    if self.stop_event.is_set():
                        self._kill_gallery_dl(proc)
                        self.log("gallery-dl listing stopped.")
                        return [], False
            if stdout is None:
                # kill the whole tree — a cancelled watchdog timer would
                # leave the hung gallery-dl (and its children) running
                self._kill_gallery_dl(proc)
                self.log("gallery-dl listing timed out — killed the process.")
                return [], False

            if proc.returncode != 0:
                err_tail = (stderr or "").strip().splitlines()[-1:] or [""]
                self.log(f"gallery-dl listing exited ({proc.returncode}): "
                         f"{err_tail[0][:220]}")
                fatal_markers = ("no such option", "not recognized", "no module",
                                 "cookies-from-browser", "authentication", "cloudflare",
                                 "429", "403", "blocked")
                if any(m in (stderr or "").lower() for m in fatal_markers):
                    return [], False
                return [], True

            try:
                data = _json.loads(stdout or "[]")
            except Exception as e:
                self.log(f"gallery-dl listing: bad JSON ({e}).")
                return [], True
            if not isinstance(data, list):
                self.log("gallery-dl listing: unexpected JSON shape.")
                return [], True

            # gallery-dl -j reports failures as [-1, {error...}] and still
            # exits 0 — that is an engine failure, not "no posts found".
            for msg in data:
                if isinstance(msg, list) and msg and msg[0] == -1:
                    info = msg[1] if len(msg) > 1 and isinstance(msg[1], dict) else {}
                    detail = info.get("message") or info.get("error") or "unknown error"
                    self.log(f"gallery-dl listing error: {str(detail)[:220]}")
                    return [], False

            posts = []
            seen = set()
            for msg in data:
                if not isinstance(msg, list) or len(msg) < 2:
                    continue
                msg_type = msg[0]
                if msg_type == 3 and len(msg) >= 3:
                    kwdict = msg[2] if isinstance(msg[2], dict) else {}
                elif msg_type == 2 and isinstance(msg[1], dict):
                    kwdict = msg[1]
                else:
                    continue
                pid = kwdict.get("id")
                # unhashable/non-scalar ids can't join the seen set (and
                # can't name a post page either)
                if not isinstance(pid, (int, str)) or isinstance(pid, bool) \
                        or pid in seen:
                    continue
                seen.add(pid)
                posts.append(kwdict)

            return posts, True

        except FileNotFoundError:
            self.log("gallery-dl binary not found on PATH.")
            return [], False
        except Exception as e:
            if proc is not None and proc.poll() is None:
                self._kill_gallery_dl(proc)
            self.log(f"gallery-dl listing failed: {e}")
            return [], False
        finally:
            try:
                cfg.close()
            except Exception:
                pass
            try:
                os.unlink(cfg.name)
            except OSError:
                pass

    @staticmethod
    def _kill_gallery_dl(proc):
        # tree kill so gallery-dl's children don't outlive it; plain kill
        # as fallback for procs kill_media_tree can't introspect
        try:
            media_sandbox.kill_media_tree(proc)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.wait()
        except Exception:
            pass

    # --- per-post page: categorized tags + the real full-image URL ---
    @staticmethod
    def _extract_jsonld(html):
        """JSON-LD block carrying ``contentUrl`` (the exact full-image URL)."""
        for block in re.findall(
                r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
                html or "", re.S):
            try:
                data = _json.loads(block)
            except Exception:
                continue
            if isinstance(data, dict) and data.get("contentUrl"):
                return data
        return None

    async def _fetch_post_page(self, pid):
        """One GET of the post page: categorized tags + exact full URL.

        Replaces the gallery-dl dependency (which spent two requests per post
        and needed a patched site-packages extractor). Returns ("", "") on
        failure so the caller can fall back to the static-URL probe.
        """
        # pid comes from listing JSON: only a plain number may enter the URL
        if not str(pid).isdigit():
            return "", ""
        url = f"https://www.zerochan.net/{pid}"
        try:
            resp = await await_thread(
                self._blocking_get, url,
                {"Referer": "https://www.zerochan.net/",
                 "User-Agent": self._api_user_agent()}, 30, True)
            status = int(getattr(resp, "status_code", 0) or 0)
            try:
                html = resp.text or ""
            except Exception:
                html = (getattr(resp, "content", b"") or b"").decode("utf-8", "ignore")
            if status != 200 or not html:
                self.log(f"Post {pid}: page fetch failed (HTTP {status}).")
                return "", ""
            # account-only post + anonymous session = login wall instead
            # of the post: no JSON-LD, no tag list, a login form. Re-login
            # once (the first attempt may have raced a stale cookie) and
            # retry, instead of silently degrading to flat listing tags.
            if ('id="tags"' not in html and "contentUrl" not in html
                    and "/login" in html
                    and self._zerochan_user and self._zerochan_pass
                    and not self._relogin_tried):
                self._relogin_tried = True
                self.log(f"Post {pid}: login wall — re-authenticating "
                         "and retrying once.")
                if await self._try_login():
                    return await self._fetch_post_page(pid)
            jsonld = self._extract_jsonld(html)
            return html, ((jsonld or {}).get("contentUrl") or "")
        except Exception as e:
            self.log(f"Post {pid}: page fetch failed ({e}).")
            return "", ""

    def _api_user_agent(self):
        # Zerochan asks API clients to identify themselves: "app - username"
        return f"Rems-Dl - {self._zerochan_user or 'anonymous'}"

    # --- ENGINE 2: built-in Zerochan ?json API via curl_cffi ---
    async def _curl_json_enumerate(self, page=1, per_page=200):
        """List posts via https://www.zerochan.net/{tag}?json=1&l=N&p=M.

        Zerochan's own listing API (the same one its pages use).
        Returns (posts, engine_ok): engine_ok False means CF/HTTP/parse
        failure — the caller must NOT treat that as end-of-data. The API
        exposes no `next` flag, so an empty list with engine_ok True is
        the real end of the tag (advance p until a page comes back empty).
        """
        params = {"json": "1", "l": per_page, "p": page}
        try:
            qs = urllib.parse.urlencode(params)
            url = f"https://www.zerochan.net/{self.encoded_tag}?{qs}"
            resp = await await_thread(
                self._blocking_get, url,
                {"Referer": "https://www.zerochan.net/",
                 "Accept": "application/json",
                 # zerochan lets API clients through; a browser UA gets the
                 # "Checking browser..." interstitial instead
                 "User-Agent": self._api_user_agent()}, 30, True)
            status = int(getattr(resp, "status_code", 0) or 0)
            raw = getattr(resp, "content", b"") or b""
            if _looks_like_cf_challenge(status, raw.decode("utf-8", "ignore")):
                self.log(f"Cloudflare challenge on JSON page {page} (HTTP {status}).")
                return [], False
            # zerochan's template sometimes breaks: HTTP 500 carrying the
            # real object wrapped in junk ("{\r\n{...items...}\r\n</ul>\r\n}")
            if not raw or (status != 200 and b'"items"' not in raw):
                self.log(f"JSON listing page {page} failed: HTTP {status}.")
                return [], False
            try:
                try:
                    data = _json.loads(raw)
                except Exception:
                    # re-anchor on the payload and stop at the object's end,
                    # ignoring the ad script / broken-markup wrapper
                    text = raw.decode("utf-8", "ignore")
                    pos = text.find('"items"')
                    if pos < 0:
                        raise
                    data = _json.JSONDecoder().raw_decode("{" + text[pos:])[0]
            except Exception as e:
                self.log(f"JSON listing page {page}: bad JSON ({e}).")
                return [], False
            items = data.get("items") if isinstance(data, dict) else None
            if not isinstance(items, list):
                self.log(f"JSON listing page {page}: unexpected items shape.")
                return [], False
            # list-of-dicts only: downstream .get()s assume it
            return [p for p in items if isinstance(p, dict)], True
        except Exception as e:
            self.log(f"JSON listing page {page} failed: {e}")
            return [], False

    # --- ENGINE 3: RSS/XML feed (when the ?json listing is broken) ---
    async def _curl_xml_enumerate(self, page=1):
        """List posts via https://www.zerochan.net/{tag}?xml=1&p=N.

        Fixed at 100 posts per page, no md5, and an empty page is the real
        end of the tag. Returns (posts, engine_ok): engine_ok False means
        CF/HTTP/parse failure, never end-of-data.
        """
        url = f"https://www.zerochan.net/{self.encoded_tag}?xml=1&p={page}"
        media = "{http://search.yahoo.com/mrss/}"
        try:
            resp = await await_thread(
                self._blocking_get, url,
                {"Referer": "https://www.zerochan.net/",
                 "Accept": "application/xml",
                 "User-Agent": self._api_user_agent()}, 30, True)
            status = int(getattr(resp, "status_code", 0) or 0)
            raw = getattr(resp, "content", b"") or b""
            if _looks_like_cf_challenge(status, raw.decode("utf-8", "ignore")):
                self.log(f"Cloudflare challenge on XML page {page} (HTTP {status}).")
                return [], False
            if status != 200 or not raw:
                self.log(f"XML listing page {page} failed: HTTP {status}.")
                return [], False
            try:
                root = ET.fromstring(raw)
            except Exception as e:
                self.log(f"XML listing page {page}: bad XML ({e}).")
                return [], False

            posts = []
            for item in root.iter("item"):
                src = (item.findtext("guid") or item.findtext("link") or "").rstrip("/")
                pid = src.rsplit("/", 1)[-1]
                if not pid.isdigit():
                    continue
                post: dict[str, object] = {"id": int(pid)}
                content = item.find(media + "content")
                if content is not None:
                    for key in ("width", "height"):
                        try:
                            post[key] = int(content.get(key) or 0)
                        except (TypeError, ValueError):
                            pass
                kw = (item.findtext(media + "keywords") or "")
                tags = [" ".join(t.split()) for t in kw.split(",")]
                post["tags"] = [t for t in tags if t][:60]
                posts.append(post)
            return posts, True
        except Exception as e:
            self.log(f"XML listing page {page} failed: {e}")
            return [], False

    async def _probe_static_url(self, pid):
        """Return the first existing static.zerochan.net full URL for a post id."""
        # ponytail: up to 4 sequential 1-byte probes per id-only post —
        # probe a learned ext map first if enumeration throughput ever matters
        if not str(pid).isdigit():
            return None

        def _probe(url):
            try:
                return self._blocking_get(
                    url, {"Referer": "https://www.zerochan.net/",
                          "Range": "bytes=0-0"}, 15, True)
            except Exception:
                return None

        for ext in ("jpg", "png", "webp", "gif"):
            cand = f"https://static.zerochan.net/.full.{pid}.{ext}"
            try:
                resp = await await_thread(_probe, cand)
                if resp is None:
                    continue
                status = int(getattr(resp, "status_code", 0) or 0)
                if status in (200, 206):
                    ctype = ""
                    try:
                        ctype = str(resp.headers.get("content-type", "")).lower()
                    except Exception:
                        ctype = ""
                    if "html" not in ctype:
                        return cand
            except Exception:
                continue
            if self.stop_event.is_set():
                break
        return None

    @staticmethod
    def _split_category_tags(raw_tags):
        """Split ['Category:Name', ...] into (general, artists, chars, copyrights, meta, outfits)."""
        general, artists, characters, copyrights, metadata_tags, outfits = [], [], [], [], [], []
        for entry in raw_tags or []:
            try:
                text = str(entry).strip()
                if not text:
                    continue
                if ":" not in text:
                    general.append(text)
                    continue
                cat, _, name = text.partition(":")
                name = name.strip()
                if not name:
                    continue
                c = cat.strip().lower()
                if c in ("mangaka", "artist"):
                    artists.append(name)
                elif c in ("character",):
                    characters.append(name)
                elif c in ("game", "series", "copyright", "studio"):
                    copyrights.append(name)
                elif c in ("meta", "metadata"):
                    metadata_tags.append(name)
                elif c in ("outfit",):
                    outfits.append(name)
                else:
                    general.append(name)
            except Exception:
                continue
        return general, artists, characters, copyrights, metadata_tags, outfits

    def _already_have(self, post):
        """True when the listing alone proves this post is already on disk.

        Checking before the post-page fetch keeps a tag the user already
        downloaded from spending one request per known post.
        """
        if not isinstance(post, dict):
            return False
        url = post.get("file_url") or post.get("full") or ""
        name = urllib.parse.unquote(
            str(url).split("#", 1)[0].split("?", maxsplit=1)[0].split("/")[-1]).lstrip(".")
        if not name:
            name = str(post.get("filename") or "").strip()
        # sanitize before the join: a listing filename with ../ must not
        # probe outside tag_dir (and history stores the sanitized name)
        name = sanitize_filename(
            name.replace("\\", "/").split("/")[-1], fallback="")
        if not name:
            return False
        try:
            return (name in self.dl_history or name in self.queued_items
                    or os.path.exists(os.path.join(self.tag_dir, name)))
        except Exception:
            return False

    @staticmethod
    def _has_categorized_tags(post):
        """True when the listing record already carries categorized tags.

        gallery-dl's zerochan extractor with metadata/tags enabled emits
        ``Category:Name`` entries and/or ``tags_<category>`` lists (from
        the logged-in post page). When those are present the app must not
        re-fetch the post page itself: the gallery-dl session is the
        account session, and a second anonymous fetch can hit the login
        wall on account-only posts and lose the categories."""
        if not isinstance(post, dict):
            return False
        tags_raw = post.get("tags")
        if isinstance(tags_raw, list) and any(
                ":" in str(t) for t in tags_raw):
            return True
        return any(isinstance(post.get(k), list) and post[k]
                   for k in post if isinstance(k, str)
                   and k.startswith("tags_"))

    def _listing_tags(self, post):
        """(general, artists, characters, copyrights, meta, outfits) from
        the listing's tags (flat, ``Category:Name``, or gallery-dl's
        ``tags_<category>`` lists)."""
        # gallery-dl booru _tags(): tags_artist / tags_character / ...
        split_keys = [k for k in post if isinstance(k, str)
                      and k.startswith("tags_")
                      and isinstance(post.get(k), list)]
        if split_keys:
            flat = []
            for key in split_keys:
                category = key[len("tags_"):]
                flat.extend(f"{category}:{name}"
                            for name in post[key] if str(name).strip())
            general, artists, characters, copyrights, meta, outfits = \
                self._split_category_tags(flat)
            tags_raw = post.get("tags")
            if isinstance(tags_raw, list):
                # flat entries without a category stay general; the
                # categorized copies of the same names are already in
                # their buckets, so only uncategorized names add here
                known = {self._norm_tag(t) for t in
                         general + artists + characters + copyrights
                         + meta + outfits}
                for entry in tags_raw:
                    name = str(entry).strip()
                    if name and ":" not in name \
                            and self._norm_tag(name) not in known:
                        general.append(name)
            return general, artists, characters, copyrights, meta, outfits
        tags_raw = post.get("tags", [])
        if tags_raw and isinstance(tags_raw, list) and any(":" in str(t) for t in tags_raw):
            return self._split_category_tags(tags_raw)
        if isinstance(tags_raw, str):
            general = [t.strip() for t in tags_raw.replace(",", " ").split() if t.strip()]
        elif isinstance(tags_raw, list):
            general = [str(t).strip() for t in tags_raw if str(t).strip()]
        else:
            general = []
        return general, [], [], [], [], []

    async def _enqueue_post_dict(self, post):
        """Normalize a listing post (JSON or XML) and enqueue. Returns bool."""
        try:
            pid = post.get("id")
            # ext allowlist on every candidate: a listing URL naming an
            # exe/html falls through to derive/probe, never to disk
            img_url = (_allowed_img_url(post.get("file_url"))
                       or _allowed_img_url(post.get("full"))
                       or _derive_img_url(post))
            if not img_url and str(pid).isdigit():
                # Static fallback chain (same idea as patched extractor _urls):
                # probe which extension actually exists with a 1-byte request.
                img_url = await self._probe_static_url(pid)
            if not img_url:
                self.log(f"No image URL found for post {pid}, skipping.")
                return False

            page_html = post.get("page_html", "") or ""
            categorized = parse_zerochan_tags(page_html) if page_html else []
            if categorized:
                # unknown categories land in general tags, not the bin:
                # zerochan adds categories, and dropping them loses tags
                # (and would hide them from the exclude check below)
                buckets = {"mangaka": [], "artist": [], "character": [],
                           "game": [], "series": [], "studio": [],
                           "copyright": [], "meta": [], "metadata": [],
                           "outfit": []}
                tags_list = []
                for t in categorized:
                    bucket = buckets.get(t["category"])
                    (bucket if bucket is not None else tags_list).append(t["tag"])
                artists = buckets["mangaka"] + buckets["artist"]
                characters = buckets["character"]
                copyrights = (buckets["game"] + buckets["series"]
                              + buckets["studio"] + buckets["copyright"])
                metadata_tags = buckets["meta"] + buckets["metadata"]
                outfits = buckets["outfit"]
            else:
                # no page (or a page whose tag list didn't parse): the
                # listing tags are better than no tags at all
                tags_list, artists, characters, copyrights, metadata_tags, outfits = \
                    self._listing_tags(post)

            # excludes apply to listing AND categorized metadata alike
            if (self._post_excluded(post)
                    or self._is_excluded(tags_list + artists + characters
                                         + copyrights + metadata_tags
                                         + outfits)):
                self.log(f"Post {pid} matches an excluded tag, skipping.")
                return False

            filename = urllib.parse.unquote(img_url.split('?')[0].split('/')[-1])
            # static URLs are ".full.N.ext" — strip the leading dot or every
            # download lands as a hidden file
            filename = filename.lstrip(".")
            if not filename or '.' not in filename:
                filename = f"zerochan_{pid}.jpg"
            # ':' and other reserved chars break Windows renames (WinError 87)
            filename = sanitize_filename(filename, fallback=f"zerochan_{pid}.jpg")
            filepath = os.path.join(self.tag_dir, filename)

            return await self.enqueue_download(
                img_url, filepath, filename, tags_list,
                artists=artists, characters=characters,
                copyrights=copyrights, metadata_tags=metadata_tags,
                outfits=outfits, source_md5=post.get("md5"))
        except Exception as e:
            self.log(f"Error processing post {post.get('id', '?')}: {e}")
            return False

    # --- queue (overrides aiohttp HEAD size lookup) ---
    async def enqueue_download(self, url, filepath, filename, tags_list, artists=None,
                               characters=None, copyrights=None, metadata_tags=None,
                               outfits=None, groups=None, hair=None, eyes=None,
                               rating=None, source_md5=None, prefetched=None):
        if artists is None:
            artists = []
        if outfits is None:
            outfits = []
        try:
            if filename in self.dl_history or filename in self.queued_items \
                    or os.path.exists(filepath):
                return False
        except Exception as e:
            self.log(f"Pre-download dedup check failed for {filename}: {e}")
        # Same bytes under a different filename ("Name.full.ID.ext" from the
        # page vs ".full.ID.ext" from the probe) are dropped before transfer.
        if not await await_thread(
                self._claim_source_md5, filepath, source_md5, tags_list, artists,
                characters, copyrights, metadata_tags, outfits, groups,
                hair, eyes):
            return False
        # Skip HEAD entirely: Zerochan + Cloudflare often blocks HEAD, and the
        # size is only used for progress stats. Record 0 and continue.
        file_size = 0
        self.queued_items.add(filename)
        # base's backpressure: a full queue must stay responsive to Stop,
        # and a dropped item must not stay in queued_items forever
        item = (url, filepath, filename, tags_list, artists, file_size,
                characters, copyrights, metadata_tags, outfits,
                groups, hair, eyes, rating, prefetched)
        queue = self.download_queue
        if queue is None:
            self.queued_items.discard(filename)
            # Abort after claiming: release (same leak as base enqueue).
            self._release_source_claims((filepath,))
            return False
        while not self.stop_event.is_set():
            try:
                await asyncio.wait_for(queue.put(item), 0.25)
                self.enqueued_count += 1
                return True
            except asyncio.TimeoutError:
                continue
            except BaseException:
                self.queued_items.discard(filename)
                self._release_source_claims((filepath,))
                raise
        self.queued_items.discard(filename)
        self._release_source_claims((filepath,))
        return False

    # --- downloader (overrides aiohttp streaming) ---
    async def _async_download_file(self, url, filepath, filename, tags_list, artists,
                                   file_size=0, characters=None, copyrights=None,
                                   metadata_tags=None, outfits=None, groups=None,
                                   hair=None, eyes=None, rating=None, prefetched=None):
        if artists is None:
            artists = []
        if outfits is None:
            outfits = []
        if self.stop_event.is_set():
            self.enqueued_count -= 1
            return False

        part_path = filepath + ".part"
        safe_ensure_dir(os.path.dirname(filepath))
        loop = asyncio.get_running_loop()
        for attempt in range(self.dl_retries):
            # once the verified .part is renamed into place the file is
            # good: a later dedup/finish failure must not delete it or
            # retry the transfer over it
            replaced = False
            try:
                if self.stop_event.is_set():
                    self.enqueued_count -= 1
                    break
                # first attempt stays quiet — [SUCCESS]/[FAILED] report the
                # outcome; only retries earn a log line
                if attempt:
                    self.log(f"Downloading {filename} (attempt {attempt + 1}/{self.dl_retries})...")

                def _do_download():
                    session = self._ensure_curl_session()
                    # stream to .part so the bar moves while bytes arrive;
                    # curl_cffi maps the tuple's second value to the LOW_SPEED
                    # stall bound, so a dead transfer can't hang for minutes
                    resp = get_following_validated_redirects(
                        session.get, url,
                        resolve=not getattr(self, "proxy", None),
                        timeout=(10, 30), stream=True,
                        headers={"Referer": "https://www.zerochan.net/"},
                        verify=self._verify_tls())
                    status = int(getattr(resp, "status_code", 0) or 0)
                    if status != 200:
                        resp.close()
                        raise RuntimeError(f"HTTP {status}")
                    try:
                        total = int(resp.headers.get("Content-Length", 0) or 0)
                    except Exception:
                        total = 0
                    ctype = encoding = ""
                    try:
                        ctype = str(resp.headers.get("content-type", "")).lower()
                        encoding = str(
                            resp.headers.get("content-encoding", "")).lower()
                    except Exception:
                        pass
                    # hash incrementally and keep only the head (CF check):
                    # retaining every chunk doubled memory for big files
                    hashers = {algo: hashlib.new(algo)
                               for algo in ("md5", "sha1", "sha256")}
                    head, got = b"", 0
                    try:
                        with open_no_follow(part_path) as f:
                            for chunk in resp.iter_content(65536):
                                if not chunk:
                                    continue
                                if self.stop_event.is_set():
                                    break
                                if got + len(chunk) > MAX_DOWNLOAD_BYTES:
                                    raise RuntimeError(
                                        f"download exceeds {MAX_DOWNLOAD_BYTES} bytes")
                                f.write(chunk)
                                for h in hashers.values():
                                    h.update(chunk)
                                if len(head) < 8192:
                                    head += chunk[:8192 - len(head)]
                                got += len(chunk)
                                now = time.monotonic()
                                if total and now - self._last_progress_emit >= 0.2:
                                    self._last_progress_emit = now
                                    self._inflight[filepath] = got / total
                                    loop.call_soon_threadsafe(self._emit_progress)
                    finally:
                        resp.close()
                    generated = {algo: h.hexdigest()
                                 for algo, h in hashers.items()}
                    return ctype, encoding, total, got, head, generated

                ctype, encoding, total, got, head, generated = \
                    await await_thread(_do_download)
                if self.stop_event.is_set():
                    if os.path.exists(part_path):
                        os.remove(part_path)
                    self.enqueued_count -= 1
                    return False
                # a silently truncated transfer passes the size floor but
                # not Content-Length (which describes compressed bytes
                # under content-encoding, so only check identity bodies)
                if total and encoding in ("", "identity") and got != total:
                    raise RuntimeError(
                        f"Incomplete download: got {got} of {total} bytes")
                if got <= 1000:
                    raise RuntimeError(f"file too small ({got} bytes)")
                # Cloudflare sometimes returns an HTML challenge with 200
                if "text/html" in ctype and b"Just a moment" in head:
                    raise RuntimeError("Cloudflare challenge (HTTP 200 with JS check) — retrying")

                if not publish_no_clobber(part_path, filepath):
                    if os.path.exists(part_path): os.remove(part_path)
                    self.enqueued_count -= 1
                    self.skipped_count += 1
                    return False
                replaced = True

                # persistent perceptual-hash dedup (see core/shared.py); all
                # formats of the bytes just served are the site's own hashes
                dup = await await_thread(check_duplicate, filepath, self.name,
                                              source_md5=generated["md5"],
                                              generated_hashes=generated)
                if dup is not None and dup.is_duplicate:
                    try:
                        os.remove(filepath)
                    except OSError:
                        pass
                    self.enqueued_count -= 1
                    self.duplicate_count += 1
                    await await_thread(self._remember_filename, filename)
                    await await_thread(absorb_duplicate, dup, self.name, tags_list,
                                            artists, characters, copyrights,
                                            metadata_tags, outfits)
                    return False

                return await self._finish_download(
                    filepath, filename, url, generated["md5"], tags_list,
                    artists, characters, copyrights, metadata_tags, outfits,
                    groups, hair, eyes, rating, dup)

            except Exception as e:
                if replaced:
                    # post-replace failure (dedup/finish): the file on disk
                    # is complete — keep it, don't retry over it
                    self.enqueued_count -= 1
                    self.log(f"[FAILED] {filename}: post-download step "
                             f"failed ({e}); file kept.")
                    self.failed_count += 1
                    return False
                try:
                    if os.path.exists(part_path):
                        os.remove(part_path)
                except Exception:
                    pass
                if self.stop_event.is_set():
                    self.enqueued_count -= 1
                    break
                over_cap = "download exceeds" in str(e)
                if attempt < self.dl_retries - 1 and not over_cap:
                    await self._sleep_or_stop(2)
                else:
                    self.enqueued_count -= 1
                    err_msg = str(e).strip() or "HTTP error / File deleted from server"
                    self.log(f"[FAILED] {filename}: {err_msg}")
                    self.failed_count += 1
                    # never remove filepath: not published by us, so any
                    # file at that name belongs to someone else
                    if over_cap:
                        break
        return False

    async def scraper_task(self):
        if not self.original_tag or not self.encoded_tag:
            # empty/whitespace tag (or excludes only): searching "" would
            # walk the whole site listing
            self.log("Enter a tag first (e.g. Touhou, or Touhou -male).")
            return
        self.log(f"Initializing worker for tag: '{self.original_tag}'")
        self._ensure_curl_session()
        await self._try_login()

        collected_count = 0
        page = 1
        max_pages = 50
        page_size = 10
        # One gallery-dl process covers the whole run: its listing is sliced
        # locally, so the range follows the requested amount (200 is the floor
        # — known posts are filtered out after listing and must not starve it).
        # 2000 caps one listing walk (~20 requests) for absurd amounts.
        self._gdl_limit = min(max(200, self.amount or 200), 2000)
        # a local gallery-dl slice is 10 posts; the page cap must cover the limit
        max_pages = max(max_pages, (self._gdl_limit + page_size - 1) // page_size)
        if self.amount <= 0 or self.amount > self._gdl_limit:
            self.log(f"gallery-dl lists at most {self._gdl_limit} posts per run; "
                     f"re-run to continue past that.")
        # gallery-dl first only when it can actually log in: with the user's
        # Zerochan credentials it sees posts the anonymous API hides, and that
        # is the whole reason it stays the preferred engine.
        use_gallery_dl = bool(self._zerochan_user and self._zerochan_pass)
        self._gdl_listing = None
        use_xml = False
        # Fixed JSON page size so ?p= pagination never overlaps/skips.
        json_per_page = max(24, min(200, self.amount if self.amount > 0 else 200))
        # post ids already seen this run: an engine that starts repeating
        # pages (broken pagination) must end the scan, not loop to max_pages
        seen_ids = set()

        async def _with_metadata(post):
            # gallery-dl metadata records already carry the exact file
            # URL and categorized tags from the account session: fetching
            # the post page again would be a second, possibly anonymous
            # request that can only lose information
            if self._has_categorized_tags(post) and _allowed_img_url(
                    post.get("file_url") or post.get("full")):
                return post
            # otherwise the listing carries no full URL and only flat
            # tags: one page fetch supplies both (categorized tags +
            # JSON-LD contentUrl)
            if self.stop_event.is_set():
                return post
            html, full_url = await self._fetch_post_page(post.get("id"))
            if full_url:
                post["file_url"] = full_url
            if html:
                post["page_html"] = html
            return post

        # 4 at a time: one request per post, well inside the 60 req/min
        # allowance while keeping a 100-post page ~10s
        sem = asyncio.Semaphore(4)

        async def _guarded(post):
            async with sem:
                return await _with_metadata(post)

        def _fresh_posts(posts):
            """Drop already-seen ids; None when the whole page repeated."""
            fresh = []
            for post in posts:
                pid = post.get("id") if isinstance(post, dict) else None
                if isinstance(pid, (int, str)) and not isinstance(pid, bool):
                    if pid in seen_ids:
                        continue
                    seen_ids.add(pid)
                fresh.append(post)
            return fresh if fresh or not posts else None

        while page <= max_pages:
            if self.stop_event.is_set():
                break
            if 0 < self.amount <= collected_count:
                break

            if use_gallery_dl:
                # the whole tag is listed once; later pages are local slices
                self.log(f"Scanning gallery-dl... (Page {page})")
                posts, engine_ok = await await_thread(
                    self._gallery_dl_enumerate, self.encoded_tag, page, page_size)
                if not engine_ok:
                    self.log("gallery-dl engine unavailable — switching "
                             "to the built-in Zerochan API.")
                    use_gallery_dl = False
                    seen_ids.clear()  # new engine restarts pagination
                    page = (page - 1) * page_size // json_per_page + 1
                    continue
                if not posts:
                    if page == 1:
                        # an empty first page is ambiguous (bad login / silent
                        # extractor failure), not proof the tag is empty
                        self.log("gallery-dl returned nothing — switching "
                                 "to the built-in Zerochan API.")
                        use_gallery_dl = False
                        seen_ids.clear()
                        page = 1
                        continue
                    # before the 200 cap an empty range is the real end of the
                    # tag, not an engine failure
                    self.log("No more posts available.")
                    break
            else:
                if use_xml:
                    self.log(f"Scanning XML feed... (Page {page})")
                    posts, engine_ok = await self._curl_xml_enumerate(page=page)
                else:
                    self.log(f"Scanning API... (Page {page})")
                    posts, engine_ok = await self._curl_json_enumerate(
                        page=page, per_page=json_per_page)
                    if not engine_ok and page == 1:
                        self.log("JSON API unavailable — falling back to the XML feed.")
                        use_xml = True
                        seen_ids.clear()
                        posts, engine_ok = await self._curl_xml_enumerate(page=1)
                if not engine_ok:
                    self.log("Zerochan API failed (Cloudflare/network) — "
                             "stopping enumeration; this is NOT the end of the tag.")
                    break
                if not posts:
                    if page == 1:
                        self.log(f"No posts found for '{self.original_tag}'. "
                                 "Check the tag spelling.")
                    else:
                        self.log("No more posts available.")
                    break

            posts = _fresh_posts(posts)
            if posts is None:
                self.log("Listing started repeating posts — ending scan.")
                break
            # excluded/known posts cost no requests and must not stop the
            # run short of its amount
            posts = [p for p in posts
                     if not self._post_excluded(p) and not self._already_have(p)]
            if not posts:
                page += 1
                continue

            # Process in small batches, checking the amount per post: the
            # old slice-to-remaining discarded the page remainder, so a
            # failed post meant newer posts after it were never tried.
            index = 0
            while index < len(posts):
                if self.stop_event.is_set():
                    break
                if 0 < self.amount <= collected_count:
                    break
                batch_size = 8
                if self.amount > 0:
                    batch_size = max(1, min(8, self.amount - collected_count))
                batch = posts[index:index + batch_size]
                index += len(batch)
                batch = await asyncio.gather(*(_guarded(p) for p in batch))
                for post in batch:
                    if self.stop_event.is_set():
                        break
                    if 0 < self.amount <= collected_count:
                        break
                    if await self._enqueue_post_dict(post):
                        collected_count += 1

            page += 1

        # collected_count already counts everything enqueued this run — adding
        # qsize too double-counted every item still sitting in the queue
        actual = collected_count
        if actual == 0:
            self.log("No new images to download.")
        else:
            self.log(f"Finished scanning. Enqueued {actual} item"
                     f"{'s' if actual != 1 else ''}. "
                     "Completing downloads in the background...")

def worker_zerochan(tag, amount, net_config):
    worker = ZerochanWorker(tag, amount, net_config)
    worker.run()
