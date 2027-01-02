import asyncio
import os
import re
from urllib.parse import quote

import requests

from core.shared import (
    await_thread,
    folder_component,
    pace_session,
    safe_ensure_dir,
    sanitize_filename,
)
from workers import BaseWorker, normalize_tags
from core import fastjson as json
from core.fastjson import response_json

# same allowlist as danbooru/anime_dl — zip/svg/exe never land on disk
_ALLOWED_EXTS = {"jpg", "jpeg", "png", "gif", "webp", "mp4", "webm"}


def _norm_ext(ext):
    """Allowlisted ext from the page's ext field, else "" — case and a
    trailing ?query/#fragment must not dodge the format exclusions."""
    clean = str(ext or "").split("?", 1)[0].split("#", 1)[0]
    clean = clean.rsplit(".", 1)[-1].strip().lower()
    return clean if clean in _ALLOWED_EXTS else ""


class EShuushuuWorker(BaseWorker):
    def __init__(self, tag, amount, exclusions, user_id, net_config):
        super().__init__("eshuushuu", "e-shuushuu", amount, net_config)
        self.original_tag = str(tag or "").strip()
        self.exclusions = [str(t).strip().lower() for t in exclusions] \
            if isinstance(exclusions, (list, tuple, set)) else []
        self.user_id = str(user_id).strip() if user_id else ""
        self._user_unresolved = False
        self._tag_db = None  # loaded once, on first tag resolution

        if self.user_id and not self.user_id.isdigit():
            resolved = self._resolve_user_id(self.user_id)
            if resolved and str(resolved).isdigit():
                self.user_id = str(resolved)
                self.log(f"Resolved username to user_id={self.user_id}")
            else:
                # fail closed: the raw username must never reach a URL
                # (the site would serve some other feed) — scraper aborts
                self._user_unresolved = True
                self.log(f"Could not resolve username '{self.user_id}' from DB")

        self.tag_names = [t for t in self.original_tag.split() if not t.startswith('-')]
        # site search has no negation (live: tags=-ID still serves the plain
        # feed) — dashed tokens are filtered client-side instead;
        # lstrip('-'): "--explicit" is the same exclusion as "-explicit"
        self.exclude_names = [t.lstrip('-') for t in self.original_tag.split()
                              if t.startswith('-') and t.lstrip('-')]
        for t in self.exclusions:
            t = t.lstrip('-')
            if t and t not in self.exclude_names:
                self.exclude_names.append(t)
        self.tag_ids, self.unknown_tags = self._resolve_many(self.tag_names)
        # only digit ids ever reach a URL
        self.tag_ids = [t for t in self.tag_ids if str(t).isdigit()]
        self.tag_id = ",".join(self.tag_ids)

        clean_tag = " ".join(t for t in self.original_tag.split() if not t.startswith('-'))
        self.safe_tag = folder_component(clean_tag, fallback="all")
        self.tag_dir = os.path.join(self.site_root, self.safe_tag)
        safe_ensure_dir(self.tag_dir)

    def _resolve_many(self, tokens):
        # ponytail: titles contain spaces ("long hair") — greedy longest
        # match left-to-right so multi-word tags survive whitespace splitting
        ids, unknown, cache = [], [], {}
        i = 0
        while i < len(tokens) and not self.stop_event.is_set():
            if tokens[i].isdigit():
                ids.append(tokens[i])
                i += 1
                continue
            hit = None
            for j in range(len(tokens), i, -1):
                cand = " ".join(tokens[i:j])
                key = cand.lower()
                if key not in cache:
                    cache[key] = self._resolve_tag_id(cand)
                if cache[key]:
                    hit = cache[key]
                    i = j
                    break
            if hit:
                ids.append(hit)
            else:
                unknown.append(tokens[i])
                i += 1
        return ids, unknown

    def _excluded(self, titles):
        if not self.exclude_names:
            return False
        # fail closed: exclusions set but the tags regex found nothing
        # means we cannot prove this post is clean — skip it
        if not titles:
            return True
        ex = {re.sub(r"[_\s]+", " ", n).strip().lower() for n in self.exclude_names}
        return any(re.sub(r"[_\s]+", " ", t).strip().lower() in ex for t in titles)

    def _format_excluded(self, ext):
        # ext is already normalized; "-video"/"--video"/"video" all count
        ex = {t.lstrip('-') for t in self.exclusions}
        if ext in ("mp4", "webm") and "video" in ex: return True
        if ext in ("jpg", "jpeg", "png", "webp") and "image" in ex: return True
        return ext == "gif" and "gif" in ex

    def _http_session(self):
        s = requests.Session()
        if self.net_config.get("use_proxy"):
            p = self.net_config.get("proxy_url")
            s.proxies = {"http": p, "https": p}
        s.verify = self._verify_tls()
        # tag-resolve + page scans share the global ISP pace
        return pace_session(s)

    def _load_tag_db(self):
        # ponytail: the whole DB parsed once into a dict — _resolve_many
        # probes many candidates and used to re-read the file for each
        if self._tag_db is None:
            self._tag_db = {}
            db_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "database", "eshuushuu_tags.json")
            if os.path.exists(db_path):
                try:
                    with open(db_path, encoding="utf-8") as f:
                        tags = json.load(f)
                    for t in tags if isinstance(tags, list) else []:
                        if isinstance(t, dict) and isinstance(t.get("title"), str) \
                                and str(t.get("tag_id", "")).isdigit():
                            self._tag_db.setdefault(t["title"].lower(),
                                                    str(t["tag_id"]))
                except Exception: pass
        return self._tag_db

    def _resolve_tag_id(self, tag_name):
        # ponytail: exclusions/underscores are input syntax, not tag titles
        name = " ".join(t for t in tag_name.replace("_", " ").split()
                        if not t.startswith('-')).strip()
        if not name:
            return ""
        hit = self._load_tag_db().get(name.lower())
        if hit:
            return hit
        # local DB is absent — resolve live or not at all. A raw-text
        # tags= query is silently ignored by the site (serves the
        # homepage feed), so never fall back to one.
        return self._resolve_tag_id_online(name)

    def _resolve_tag_id_online(self, name, _depth=0):
        try:
            resp = self._http_session().get(
                "https://e-shuushuu.net/api/v1/tags",
                params={"search": name}, timeout=15)
            if resp.status_code != 200:
                return ""
            payload = response_json(resp)
            tags = payload.get("tags", []) if isinstance(payload, dict) else []
            exact = [t for t in tags if isinstance(t, dict)
                     and str(t.get("title", "")).lower() == name.lower()]
            if not exact:
                return ""
            canon = [t for t in exact if not t.get("is_alias")]
            if canon:
                canon.sort(key=lambda t: t.get("usage_count") or 0, reverse=True)
                tid = canon[0].get("tag_id")
                return str(tid) if str(tid).isdigit() else ""
            if _depth == 0:
                target = exact[0].get("alias_of_name") or ""
                if target:
                    return self._resolve_tag_id_online(target, _depth + 1)
        except Exception:
            pass
        return ""

    def _resolve_user_id(self, username):
        db_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "database", "eshuushuu_users.json")
        if not os.path.exists(db_path): return ""
        target = username.lower().strip()
        try:
            with open(db_path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line: continue
                    try:
                        u = json.loads(line)
                        if isinstance(u, dict) \
                                and str(u.get("username", "")).lower() == target \
                                and str(u.get("user_id", "")).isdigit():
                            return str(u["user_id"])
                    except json.JSONDecodeError: continue
        except Exception: pass
        return ""

    async def scraper_task(self):
        label = f"user_id:{self.user_id}" if self.user_id else f"'{self.original_tag}'"
        if self.original_tag and self.user_id:
            label = f"'{self.original_tag}' + user_id:{self.user_id}"
        self.log(f"Scanning e-shuushuu for: {label}")

        if self._user_unresolved:
            self.log(f"Username '{self.user_id}' could not be resolved to a "
                     "user_id — not downloading anything.")
            return
        if not self.tag_names and not self.user_id:
            # empty, or exclusion-only with no user: that is the whole
            # feed minus a few tags — never what the user asked for.
            # (exclusion-only WITH a valid user_id is a real query)
            self.log("No tag and no user_id given — not downloading anything.")
            return
        if self.tag_names and (self.unknown_tags or not self.tag_id):
            bad = ", ".join(f"'{t}'" for t in self.unknown_tags) or f"'{self.original_tag}'"
            self.log(f"Unknown tag(s) {bad} — not downloading anything.")
            return

        collected = 0
        page = 1
        seen_pages = set()
        dead_rounds = 0

        req_session = self._http_session()

        consecutive_errors = 0
        retried_rate_limit = False
        while not self.stop_event.is_set() and (self.amount == 0 or collected < self.amount):
            round_start = collected
            try:
                # params= lets requests encode; ids are digit-validated in
                # __init__, so nothing raw is interpolated into the URL
                params = {}
                if self.tag_id: params["tags"] = self.tag_id
                if self.user_id: params["user_id"] = self.user_id
                params["page"] = page

                resp = await await_thread(
                    req_session.get, "https://e-shuushuu.net/search",
                    params=params, timeout=15)
                if resp.status_code in (403, 429):
                    # one transient block should not kill a long run — pause
                    # once, refetch the same page
                    if not retried_rate_limit:
                        retried_rate_limit = True
                        self.log(f"HTTP {resp.status_code} — waiting 30s, then retrying page {page}")
                        await self._sleep_or_stop(30)
                        continue
                    self.log(f"Blocked ({resp.status_code}).")
                    break
                resp.raise_for_status()
                html = resp.text
                final_url = str(resp.url)

                if '/search' not in final_url:
                    self.log(f"Tag '{self.original_tag}' doesn't exist (redirected to homepage).")
                    break

                thumb_ids = re.findall(r'/thumbs/\d{4}-\d{2}-\d{2}-(\d+)\.webp', html)
                seen = set()
                thumb_ids = [x for x in thumb_ids if not (x in seen or seen.add(x))]
                if not thumb_ids:
                    if page == 1: self.log("Zero results.")
                    else: self.log("End of results.")
                    break
                # a site that ignores page= serves page 1 forever — the
                # same signature twice means there is nothing new ahead
                signature = tuple(thumb_ids)
                if signature in seen_pages:
                    self.log("Repeated results page — stopping.")
                    break
                seen_pages.add(signature)

            except Exception as e:
                self.log(f"Search page {page} error: {e}")
                consecutive_errors += 1
                if consecutive_errors >= 3:
                    self.log("API failed 3 times in a row — giving up.")
                    break
                await self._sleep_or_stop(5)
                continue

            consecutive_errors = 0
            retried_rate_limit = False
            # batch the per-image page GETs — one gather per page, up to 4
            # concurrent (the global ISP pace still applies inside to_thread)
            if self.stop_event.is_set():
                break
            sem = asyncio.Semaphore(4)

            # bind sem as a default arg — closures must not late-bind the loop variable
            async def fetch_post(img_id, sem=sem):
                if self.stop_event.is_set():
                    return None
                async with sem:
                    if self.stop_event.is_set():
                        return None
                    try:
                        resp = await await_thread(
                            req_session.get,
                            f"https://e-shuushuu.net/images/{img_id}", timeout=15)
                        resp.raise_for_status()
                        return resp.text
                    except Exception as e:
                        self.log(f"Image {img_id} error: {e}")
                        return None

            # gather preserves thumb_ids order → same append order as the loop
            pages = await asyncio.gather(*(fetch_post(i) for i in thumb_ids))

            for img_id, ph in zip(thumb_ids, pages):
                if self.stop_event.is_set() or (0 < self.amount <= collected): break
                if not ph: continue
                try:
                    m = re.search(r'image:\{(.*?)user:\{', ph, re.DOTALL)
                    if not m: continue
                    raw = m.group(1)

                    filename = self._g(raw, 'filename')
                    ext = _norm_ext(self._g(raw, 'ext'))
                    if not filename or not ext: continue
                    if self._format_excluded(ext): continue

                    # quote the filename segment — a '/' or '#' in it must
                    # not reshape the CDN path
                    cdn_url = f"https://cdn.e-shuushuu.net/fullsize/{quote(filename, safe='')}.{ext}"
                    username = self._g(ph, 'username')
                    if not username:
                        um = re.search(r'username:"([^"]+)"', ph)
                        if um: username = um.group(1)

                    tags_raw = re.findall(r'\{tag_id:\d+,title:"([^"]+)",type:(\d+),', ph)
                    if self._excluded([title for title, _ in tags_raw]):
                        continue
                    artists, characters, copyrights, general = [], [], [], []
                    for title, ttype in tags_raw:
                        if ttype == "3": artists.append(title)
                        elif ttype == "4": characters.append(title)
                        elif ttype == "2": copyrights.append(title)
                        else: general.append(title)

                    out_name = sanitize_filename(f"{img_id}.{ext}")

                    if self.user_id and username:
                        user_dir = folder_component(username, fallback="user")
                        base = self.tag_dir if self.original_tag else self.site_root
                        download_dir = os.path.join(base, user_dir)
                    else:
                        download_dir = self.tag_dir
                    safe_ensure_dir(download_dir)
                    filepath = os.path.join(download_dir, out_name)

                    if await self.enqueue_download(cdn_url, filepath, out_name, normalize_tags(general), normalize_tags(artists), normalize_tags(characters), normalize_tags(copyrights), []):
                        collected += 1

                except Exception as e:
                    self.log(f"Image {img_id} error: {e}")
                    continue

            # stagnation guard (see anime_dl): three pages adding nothing
            # means the rest is duplicates/filtered
            if collected == round_start:
                dead_rounds += 1
                if dead_rounds >= 3:
                    self.log("No new images added in 3 rounds — stopping.")
                    break
            else:
                dead_rounds = 0
            page += 1
            if not self.stop_event.is_set() and (self.amount == 0 or collected < self.amount):
                await self._sleep_or_stop(self.anti_ban_pause)

        # ponytail: stopped runs wind down late — never paint summaries over the next run;
        # report what this run collected, not the queue's current depth
        if self.stop_event.is_set():
            return
        self.finish_summary(collected, completing=True)

    def _g(self, raw, key):
        m = re.search(rf'{key}:"([^"]+)"', raw)
        return m.group(1) if m else ""


def worker_eshuushuu(tag, amount, exclusions, user_id, net_config):
    EShuushuuWorker(tag, amount, exclusions, user_id, net_config).run()
