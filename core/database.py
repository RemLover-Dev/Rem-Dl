import atexit
import copy
from core import fastjson as json
import logging
import math
import os
import threading
import time
import uuid

from core.atomic_io import write_json, write_lines
from core.privacy import print_redacted
from core.runtime_paths import app_base_dir as _app_base_dir
from core.ui_config import repair_ui_config

logger = logging.getLogger("RemsDl.Database")

DATABASE_DIR = os.path.join(_app_base_dir(), "database")

# every JSON store here is read-modify-written from worker threads and
# request handlers at once — one re-entrant lock spans load->mutate->save,
# and save_json writes atomically so a crash can't truncate a store
_DB_LOCK = threading.RLock()


_TRUE_SPELLINGS = frozenset({"1", "true", "yes", "on"})
_FALSE_SPELLINGS = frozenset({"0", "false", "no", "off"})


def parse_bool(value, default=False):
    """Parse a boolean from env/config input.

    Recognized spellings: 1/true/yes/on and 0/false/no/off (any case,
    padded); bools pass through. Anything else — junk like "treu", empty,
    None — falls back to `default` instead of guessing False: a typo in
    VERIFY_TLS must never silently disable TLS verification."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        v = value.strip().lower()
        if v in _TRUE_SPELLINGS:
            return True
        if v in _FALSE_SPELLINGS:
            return False
    return default


def env_bool(name, default=False):
    """Parse a boolean env var; unset or unrecognized falls back to default
    (with a warning for unrecognized, so a typo is visible, not silent)."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    if raw.strip().lower() not in _TRUE_SPELLINGS | _FALSE_SPELLINGS:
        logger.warning("Ignoring unrecognized boolean %s=%r; using default %r",
                       name, raw, default)
    return parse_bool(raw, default)


def env_int(name, default):
    """Parse an int env var; a malformed value falls back to default
    instead of crashing startup (a typo in .env must not brick the app)."""
    try:
        value = int(str(os.getenv(name, "")).strip())
    except (TypeError, ValueError):
        return default
    return value if -10**9 <= value <= 10**9 else default


def env_float(name, default):
    """Float twin of env_int."""
    try:
        value = float(str(os.getenv(name, "")).strip())
    except (TypeError, ValueError):
        return default
    import math
    return value if math.isfinite(value) else default

# Request-rate limit (req/s): the user's pacing budget, default 4.
# Only a finite positive value is a limit at all — 0/negative/non-finite
# must never be stored, because the pacing gate treats <= 0 as "no
# pacing" and a junk value must not silently disable it. Any positive
# value the user sets is honored exactly, up to the sanity cap.
REQ_RATE_LIMIT_DEFAULT = 4
REQ_RATE_LIMIT_MAX = 10000


def valid_req_rate_limit(value):
    """Coerced req_rate_limit, or None when `value` is not a usable
    limit (junk, bool, non-finite, or <= 0). Whole numbers store as
    int so the saved .env stays "7" not "7.0"."""
    if isinstance(value, bool):
        return None
    try:
        num = float(str(value).strip()) if isinstance(value, str) else float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(num) or num <= 0:
        return None
    num = min(num, float(REQ_RATE_LIMIT_MAX))
    return int(num) if num.is_integer() else num


TAG_HISTORY_FILE = os.path.join(DATABASE_DIR, "tag_history.json")
FAV_TAGS_FILE = os.path.join(DATABASE_DIR, "fav_tags.json")
IMAGE_HISTORY_FILE = os.path.join(DATABASE_DIR, "image_history.json")
UI_CONFIG_FILE = os.path.join(DATABASE_DIR, "ui_config.json")
LEARNED_TAGS_FILE = os.path.join(DATABASE_DIR, "user_learned_tags.json")
PLANNING_FILE = os.path.join(DATABASE_DIR, "planning_list.json")

# image history lives in gallery.db now. There is deliberately no parsed
# copy in memory: the old _hist_cache was read in full once and kept forever,
# so memory grew one entry per lifetime download. flush_image_history()
# stays registered for the exit hooks but has nothing left to write.
def _store():
    from core.gallery_store import get_store
    return get_store()
_learned_cache = None
_learned_dirty = False
_learned_timer = None
_LEARNED_FLUSH_DELAY = 5.0


class DatabaseManager:
    """Centralized JSON database manager for tags, history, favorites, and UI config."""

    # --- User Learned Tags (Smart Low-Memory Tag Cache) ---
    @staticmethod
    def _learned_cache_locked():
        """The live cache; caller must hold _DB_LOCK and not let it escape."""
        global _learned_cache
        if _learned_cache is None:
            _learned_cache = {}
            if os.path.exists(LEARNED_TAGS_FILE):
                try:
                    with open(LEARNED_TAGS_FILE, 'rb') as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        _learned_cache = loaded
                except Exception:
                    _learned_cache = {}
        return _learned_cache

    @staticmethod
    def load_learned_tags():
        # A copy: returning the live dict let callers mutate/iterate it
        # outside _DB_LOCK while add_learned_tags rewrote it in place.
        with _DB_LOCK:
            return copy.deepcopy(DatabaseManager._learned_cache_locked())

    @staticmethod
    def save_learned_tags(data):
        global _learned_cache, _learned_dirty, _learned_timer
        with _DB_LOCK:
            # disk first, memory second: a failed write must not leave
            # the cache claiming state the file does not have, with the
            # dirty flag already cleared so nothing retries it
            DatabaseManager.save_json(LEARNED_TAGS_FILE, data)
            _learned_cache = copy.deepcopy(data)
            _learned_dirty = False
            if _learned_timer is not None:
                _learned_timer.cancel()
                _learned_timer = None

    @staticmethod
    def _schedule_learned_flush():
        global _learned_timer
        if _learned_timer is not None:
            return
        timer = threading.Timer(_LEARNED_FLUSH_DELAY, DatabaseManager.flush_learned_tags)
        timer.daemon = True
        _learned_timer = timer
        timer.start()

    @staticmethod
    def flush_learned_tags():
        """Write the pending learned-tag cache once, on timer or exit."""
        global _learned_dirty, _learned_timer
        with _DB_LOCK:
            timer = _learned_timer
            _learned_timer = None
            if timer is not None:
                timer.cancel()
            if not _learned_dirty or _learned_cache is None:
                return
            # clear dirty only after the write lands: clearing first
            # meant a failed flush was never retried and the learned
            # tags vanished on exit
            DatabaseManager.save_json(LEARNED_TAGS_FILE, _learned_cache)
            _learned_dirty = False

    @staticmethod
    def add_learned_tag(site, tag):
        DatabaseManager.add_learned_tags(site, [tag])

    @staticmethod
    def add_learned_tags(site, new_tags):
        """Update in memory; a short timer batches the JSON rewrite."""
        global _learned_dirty
        site = str(site).lower().strip()
        with _DB_LOCK:
            data = DatabaseManager._learned_cache_locked()
            site_list = data.setdefault(site, [])
            known = set(site_list)
            changed = False
            for tag in new_tags:
                if not isinstance(tag, str):
                    continue
                tag = tag.strip()
                if len(tag) >= 2 and tag not in known:
                    site_list.insert(0, tag)
                    known.add(tag)
                    changed = True
            if changed:
                data[site] = site_list[:500]
                _learned_dirty = True
                DatabaseManager._schedule_learned_flush()

    @staticmethod
    def get_learned_suggestions(site, query, limit=20):
        site = str(site).lower().strip()
        # spaces and underscores are the same tag on every booru — a typed
        # "fire k" must still hit a learned "fire_keeper"
        q = "_".join(str(query).lower().split())
        if not q or (limit is not None and limit <= 0):
            return []
        # Snapshot only this site's list (strings are immutable):
        # load_learned_tags() deep-copied every site's tags on every
        # keystroke. Stop at the limit instead of scanning on.
        with _DB_LOCK:
            tags = list(DatabaseManager._learned_cache_locked().get(site, []))
        out = []
        for t in tags:
            if "_".join(str(t).lower().split()).startswith(q):
                out.append(t)
                if limit is not None and len(out) >= limit:
                    break
        return out

    @staticmethod
    def load_json(filepath):
        with _DB_LOCK:
            if os.path.exists(filepath):
                try:
                    with open(filepath, 'rb') as f:
                        return json.load(f)
                except json.JSONDecodeError:
                    # Trailing junk (one extra closing brace from an external
                    # tool or a torn write) must not blank a whole store:
                    # load_json returning [] is what lets the next save wipe
                    # every watcher. Salvage the parseable prefix, self-heal
                    # the file, and keep a copy of the corrupt bytes for
                    # forensics (single deterministic name — this path re-runs
                    # on every read until the file is healed).
                    try:
                        with open(filepath, 'rb') as f:
                            obj, _end = json.JSONDecoder().raw_decode(
                                f.read().decode('utf-8'))
                    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
                        restore = DatabaseManager._recover_bak(filepath)
                        DatabaseManager._quarantine(filepath)
                        if restore is not None:
                            write_json(filepath, restore)
                            return restore
                        return []
                    DatabaseManager._quarantine(filepath)
                    write_json(filepath, obj)
                    return obj
                except Exception as e:
                    # non-parse read failure (OSError, UnicodeDecodeError):
                    # returning [] would let the next read-modify-write save
                    # an empty store — try the .bak instead of wiping
                    restore = DatabaseManager._recover_bak(filepath)
                    if restore is not None:
                        return restore
                    logger.error("[DB] %s unreadable and no .bak: %s", filepath, e)
                    return []
            return []

    @staticmethod
    def _recover_bak(filepath):
        """Last-known-good save (written by atomic_io) for stores wrecked
        beyond trailing-junk salvage. prefers main-corrupt-but-bak-clean:
        a deleted main file is treated as an intentional reset, not restored."""
        bak = filepath + '.bak'
        if not os.path.exists(bak):
            return None
        try:
            with open(bak, 'rb') as f:
                return json.load(f)
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            return None

    @staticmethod
    def _quarantine(filepath):
        backup = filepath + '.corrupt'
        try:
            with open(filepath, 'rb') as src:
                payload = src.read()
            with open(backup, 'wb') as dst:
                dst.write(payload)
        except OSError:
            pass

    @staticmethod
    def merge_save_json(path, data):
        """Union `data` over the JSON dict on disk, load+save under one
        lock hold so concurrent savers cannot lose each other's keys."""
        with _DB_LOCK:
            existing = DatabaseManager.load_json(path)
            merged = {**existing, **data} if isinstance(existing, dict) else dict(data)
            # Tag-type caches merge-save after every page even when the
            # page taught nothing new: rewriting (plus the .bak copy,
            # both fsynced) a 100k-tag file to store identical bytes
            # was pure tail latency. Equality is far cheaper.
            if not (isinstance(existing, dict) and merged == existing):
                DatabaseManager.save_json(path, merged)
            return merged

    @staticmethod
    def save_json(filepath, data):
        with _DB_LOCK:
            write_json(filepath, data)

    # --- Tag History ---
    @staticmethod
    def load_tag_history():
        return DatabaseManager.load_json(TAG_HISTORY_FILE)

    @staticmethod
    def save_tag_history(data):
        DatabaseManager.save_json(TAG_HISTORY_FILE, data)

    @staticmethod
    def add_tag_history(site, tag, rating="", exclude_ai=False, filters=None):
        with _DB_LOCK:
            hist = DatabaseManager.load_tag_history()
            rating = rating or ""
            # re-searching the same tag refreshes it: move to top with a new stamp
            hist = [x for x in hist
                    if not (x.get("site") == site and x.get("tag") == tag
                            and (x.get("rating") or "") == rating)]
            hist.insert(0, {"site": site, "tag": tag, "rating": rating,
                            "searched_at": time.time(),
                            "exclude_ai": bool(exclude_ai),
                            "filters": dict(filters) if filters else {}})
            del hist[500:]  # same per-search rewrite as add_learned_tags — cap it
            DatabaseManager.save_tag_history(hist)

    @staticmethod
    def remove_tag_history(site, tag, rating=None):
        with _DB_LOCK:
            hist = DatabaseManager.load_tag_history()
            if rating is None:
                hist = [x for x in hist if not (x["site"] == site and x["tag"] == tag)]
            else:
                hist = [x for x in hist if not (x["site"] == site and x["tag"] == tag and (x.get("rating") or "") == rating)]
            DatabaseManager.save_tag_history(hist)

    @staticmethod
    def clear_tag_history():
        DatabaseManager.save_tag_history([])

    # --- Download Planning List ---
    @staticmethod
    def load_planning_list():
        return DatabaseManager.load_json(PLANNING_FILE)

    @staticmethod
    def save_planning_list(data):
        DatabaseManager.save_json(PLANNING_FILE, data)

    @staticmethod
    def add_planning_entry(site, tags, rating="", note=""):
        added, _ = DatabaseManager.add_planning_entries(
            [(site, tags, rating, note)])
        return added[0] if added else None

    @staticmethod
    def add_planning_entries(items):
        """Batch add in one load/save, insert-at-0 order, deduped on
        (site, tags, rating, note). Returns (added, skipped_count)."""
        with _DB_LOCK:
            entries = DatabaseManager.load_planning_list()
            # legacy rows may carry non-string fields; coerce so the key
            # stays hashable instead of crashing the whole import
            seen = {(str(p.get("site") or ""), str(p.get("tags") or ""),
                     str(p.get("rating") or ""),
                     str(p.get("note") or "").strip())
                    for p in entries if isinstance(p, dict)}
            added, skipped = [], 0
            for site, tags, rating, note in items:
                site = str(site or "").strip().lower()
                tags = str(tags or "").strip()
                note = str(note or "").strip()
                rating = str(rating or "")
                key = (site, tags, rating, note)
                if not site or not tags or key in seen:
                    skipped += 1
                    continue
                seen.add(key)
                added.append({"id": uuid.uuid4().hex[:10], "site": site,
                              "tags": tags, "rating": rating,
                              "note": note, "created_at": time.time(),
                              "completed": False, "completed_at": 0})
            if added:
                # sequential insert(0) ends with the last processed first
                DatabaseManager.save_planning_list(
                    list(reversed(added)) + entries)
            return added, skipped

    @staticmethod
    def update_planning_entry(entry_id, patch):
        """Whitelisted patch of one entry. manual_recheck=True completed->pending
        reset clears completed_at instead of leaving a stale timestamp."""
        allowed = {"site", "tags", "rating", "note"}
        with _DB_LOCK:
            entries = DatabaseManager.load_planning_list()
            entry = next((e for e in entries if isinstance(e, dict) and e.get("id") == entry_id), None)
            if not entry:
                return None
            if "completed" in patch:
                want = bool(patch["completed"])
                if want and not entry.get("completed"):
                    entry["completed"] = True
                    entry["completed_at"] = time.time()
                elif not want:
                    # manual requeue must clear the old date — it's edited by hand otherwise
                    entry["completed"] = False
                    entry["completed_at"] = 0
            for field in allowed:
                if field in patch and isinstance(patch[field], str):
                    value = patch[field].strip()
                    if field == "site":
                        value = value.lower()
                    if field in ("site", "tags") and not value:
                        return None  # would make the entry meaningless
                    entry[field] = value
            DatabaseManager.save_planning_list(entries)
            return entry

    @staticmethod
    def remove_planning_entry(entry_id):
        with _DB_LOCK:
            entries = DatabaseManager.load_planning_list()
            remaining = [e for e in entries if not (isinstance(e, dict) and e.get("id") == entry_id)]
            if len(remaining) != len(entries):
                DatabaseManager.save_planning_list(remaining)
                return True
            return False

    @staticmethod
    def clear_planning_list(mode="all"):
        """mode 'all': wipe, 'completed': keep pending, 'duplicates':
        drop later copies of an identical (site, tags, rating, note) entry."""
        with _DB_LOCK:
            entries = DatabaseManager.load_planning_list()
            removed = 0
            if mode == "duplicates":
                # the list is stored newest-first — keep the original copy,
                # drop every later duplicate
                seen, remaining = set(), []
                for e in reversed(entries):
                    key = (str(e.get("site") or ""), str(e.get("tags") or ""),
                           str(e.get("rating") or ""), str(e.get("note") or "").strip())
                    if key in seen:
                        removed += 1
                        continue
                    seen.add(key)
                    remaining.append(e)
                remaining.reverse()
            else:
                remaining = [e for e in entries if not e.get("completed")] if mode == "completed" else []
                removed = len(entries) - len(remaining)
            DatabaseManager.save_planning_list(remaining)
            return removed

    # --- Image History ---
    @staticmethod
    def load_image_history():
        """Read straight from the store, newest first.

        No resident cache on purpose — see the note by _store().
        """
        with _DB_LOCK:
            return _store().history_all()

    @staticmethod
    def image_history_page(limit, offset, terms=None, from_ts=None, to_ts=None):
        with _DB_LOCK:
            return _store().history_page(limit, offset, terms, from_ts, to_ts)

    @staticmethod
    def image_history_get(filename, filepath=None):
        with _DB_LOCK:
            return _store().history_get(filename, filepath)

    @staticmethod
    def save_image_history(data):
        """Replace the whole history (route and maintenance callers pass a
        complete list). Commits immediately: there is no batch left to lose."""
        with _DB_LOCK:
            _store().history_replace(data)

    @staticmethod
    def flush_image_history():
        """No-op: the store commits per write. Kept for the exit hooks."""

    @staticmethod
    def add_image_history(worker_name, filename, tags_list, artist_list, filepath=None,
                          characters=None, copyrights=None, metadata_tags=None,
                          outfits=None, groups=None, hair=None, eyes=None):
        from core.shared import tags_dict_from_lists
        with _DB_LOCK:
            tags_dict = tags_dict_from_lists(tags_list, artist_list, characters, copyrights, metadata_tags, outfits, groups, hair, eyes)
            # one row — the old load-everything/rewrite-everything pair turned
            # each download into a rewrite of the entire history
            _store().history_insert({
                "site": worker_name,
                "filename": filename,
                "tags": dict(tags_dict),
                "filepath": filepath,
                "downloaded_at": time.time()
            })

    @staticmethod
    def remove_image_history(filename):
        """Legacy basename removal; use the exact ID/path helpers in routes."""
        with _DB_LOCK:
            return _store().history_delete(filename)

    @staticmethod
    def remove_image_history_by_id(history_id):
        with _DB_LOCK:
            return _store().history_delete_by_id(history_id)

    @staticmethod
    def remove_image_history_by_filepath(filepath, site=None):
        with _DB_LOCK:
            if site is not None:
                return _store().history_delete_by_site_filepath(site, filepath)
            return _store().history_delete_by_filepath(filepath)

    @staticmethod
    def count_image_history_by_filename(filename):
        with _DB_LOCK:
            return _store().history_count_by_filename(filename)

    @staticmethod
    def clear_image_history():
        with _DB_LOCK:
            _store().history_clear()

    @staticmethod
    def recat_image_history(caches):
        """Move history entries' tags to the category their site's cache knows."""
        from core.shared import recategorize_tags
        with _DB_LOCK:
            hist = _store().history_all()
            n = 0
            for entry in hist:
                if isinstance(entry, dict) and recategorize_tags(entry.get("tags"), entry.get("site"), caches):
                    n += 1
            if n:
                # rare maintenance op — one rewrite is fine here
                _store().history_replace(hist)
            return n

    # --- Favorites ---
    @staticmethod
    def load_favorites():
        data = DatabaseManager.load_json(FAV_TAGS_FILE)
        return data if isinstance(data, list) else []

    @staticmethod
    def save_favorites(data):
        DatabaseManager.save_json(FAV_TAGS_FILE, data)

    @staticmethod
    def set_favorite(site, tag, present):
        """Idempotent add/remove: retries and double-submits are no-ops
        instead of toggling the favorite back off/on."""
        with _DB_LOCK:
            favs = DatabaseManager.load_favorites()
            entry = {"site": site, "tag": tag}
            if present and entry not in favs:
                favs.append(entry)
                DatabaseManager.save_favorites(favs)
            elif not present and entry in favs:
                favs.remove(entry)
                DatabaseManager.save_favorites(favs)
            return favs

    @staticmethod
    def toggle_favorite(site, tag):
        with _DB_LOCK:
            favs = DatabaseManager.load_favorites()
            entry = {"site": site, "tag": tag}
            if entry in favs:
                favs.remove(entry)
            else:
                favs.append(entry)
            DatabaseManager.save_favorites(favs)
            return favs

    # --- UI Config ---
    @staticmethod
    def load_ui_config():
        with _DB_LOCK:
            config = DatabaseManager.load_json(UI_CONFIG_FILE)
            if not config or not isinstance(config, dict):
                config = DatabaseManager._default_ui_config()
                DatabaseManager.save_ui_config(config)
                return config
            # Migrate older configs: ensure new keys exist without wiping user data.
            defaults = DatabaseManager._default_ui_config()
            changed = repair_ui_config(config, defaults)
            for key, val in defaults.items():
                if key not in config:
                    config[key] = val
                    changed = True
            # drop legacy orphan wallpaper keys (e.g. old lowercase 'waifu' next
            # to 'Waifu') — only when they merely clone a shipped default, so a
            # real user upload under an odd key is never deleted
            wp = config.get("wallpapers")
            dwp = defaults.get("wallpapers", {})
            if isinstance(wp, dict):
                default_pairs = set()
                for v in dwp.values():
                    if isinstance(v, dict):
                        default_pairs.add((v.get("dark"), v.get("light")))
                for k in [k for k in wp if k not in dwp]:
                    v = wp[k]
                    if isinstance(v, dict) and (v.get("dark"), v.get("light")) in default_pairs:
                        del wp[k]
                        changed = True
            if changed:
                try:
                    DatabaseManager.save_ui_config(config)
                except Exception as e:
                    print_redacted(f"[UI-CONFIG] migration save failed: {e}")
            return config

    @staticmethod
    def save_ui_config(data):
        DatabaseManager.save_json(UI_CONFIG_FILE, data)

    @staticmethod
    def update_ui_config(changes):
        # Keep settings not included by a caller, across sessions and writers.
        with _DB_LOCK:
            config = DatabaseManager.load_ui_config()
            config.update(changes)
            DatabaseManager.save_ui_config(config)
            return config

    @staticmethod
    def _default_ui_config():
        return {
            "theme_mode": "dark",
            "performance_mode": "lite",
            "surface_style": "frost",
            "console_blur": 0,
            "mute_auth_warnings": False,
            "gallery_roots": [],
            "wallpapers": {
                "Main": {"dark": "Rem_main_d.png", "light": "Rem_main_l.png"},
                "Neko": {"dark": "Rem_neko_d.png", "light": "Rem_neko_l.png"},
                "NekosLife": {"dark": "Rem_nekolife_d.png", "light": "Rem_nekolife_l.png"},
                "Zero": {"dark": "Rem_zero_d.png", "light": "Rem_zero_l.png"},
                "Safe": {"dark": "Rem_safe_d.png", "light": "Rem_safe_l.png"},
                "Gelbooru": {"dark": "Rem_gelbooru_d.png", "light": "Rem_gelbooru_l.png"},
                "Gsbooru": {"dark": "Rem_Gsbooru_d.jpg", "light": "Rem_Gsbooru_l.jpg"},
                "Rule34": {"dark": "Rem_rule34_d.png", "light": "Rem_rule34_l.png"},
                "Yande": {"dark": "Rem_yande_d.png", "light": "Rem_yande_l.png"},
                "Kona": {"dark": "Rem_Kona_d.jpg", "light": "Rem_Kona_l.jpg"},
                "Danbooru": {"dark": "Rem_danbooru_d.jpg", "light": "Rem_danbooru_l.jpg"},
                "Sankaku": {"dark": "Rem_Sankaku_d.jpg", "light": "Rem_Sankaku_l.jpg"},
                "AnimeDL": {"dark": "Rem_AnimeDl_d.jpg", "light": "Rem_AnimeDl_l.jpg"},
                "Pixiv": {"dark": "Rem_Pixiv_d.jpg", "light": "Rem_Pixiv_l.jpg"},
                "EShuushuu": {"dark": "Rem_EShuushuu_d.jpg", "light": "Rem_EShuushuu_l.jpg"},
                "NekosAPI": {"dark": "Rem_NekosAPI_d.jpg", "light": "Rem_NekosAPI_l.jpg"},
                "Nekosia": {"dark": "Rem_Nekosia_d.jpg", "light": "Rem_Nekosia_l.jpg"},
                "Gallery": {"dark": "Rem_Gallery_d.jpg", "light": "Rem_Gallery_l.jpg"},
                "History": {"dark": "Rem_history_d.png", "light": "Rem_history_l.png"},
                "Options": {"dark": "Rem_option_d.png", "light": "Rem_option_l.png"},
                "Customize": {"dark": "Rem_custom_d.png", "light": "Rem_custom_l.png"}
            },
            "colors": {
                "dark": {
                    "title": "#00d2d3", "text": "#ffffff", "accent": "#ff9ff3", "tab_text": "#ffffff",
                    "btn_start_bg": "#00d2d3", "btn_start_text": "#0a0a0a",
                    "btn_stop_bg": "#ff9ff3", "btn_stop_text": "#1a0a1a"
                },
                "light": {
                    "title": "#0097e6", "text": "#2f3640", "accent": "#8c7ae6", "tab_text": "#1a1a2e",
                    "btn_start_bg": "#0097e6", "btn_start_text": "#ffffff",
                    "btn_stop_bg": "#8c7ae6", "btn_stop_text": "#ffffff"
                }
            }
        }



class SettingsManager:
    """Manages application settings loaded from .env and runtime config."""

    def __init__(self, base_dir=None):
        if base_dir is None:
            base_dir = _app_base_dir()
        self.base_dir = base_dir
        # Guards config swaps: update() publishes a whole new dict,
        # readers take a snapshot, so nobody observes a torn mix of
        # old and new values (proxy on with the old URL, etc.).
        self._lock = threading.RLock()
        self.config = {
            "use_proxy": env_bool("USE_PROXY", False),
            "proxy_url": os.getenv("PROXY_URL", "http://127.0.0.1:10808"),
            # TLS verification ON by default: credentials (Pixiv refresh
            # token, site cookies/keys) travel on these connections, so
            # unverified TLS would hand them to any network MITM. Users
            # behind intercepting proxies opt out deliberately
            # (Settings → Verify TLS off, or VERIFY_TLS=false/0).
            "verify_tls": env_bool("VERIFY_TLS", True),
            "api_timeout": max(1, env_int("API_TIMEOUT", 10)),
            "retry_wait": max(0, env_int("RETRY_WAIT", 5)),
            "anti_ban_pause": max(0.0, env_float("ANTI_BAN_PAUSE", 3.0)),
            "download_retries": max(1, env_int("DOWNLOAD_RETRIES", 3)),
            # invalid/non-positive env falls back to the default 4 —
            # never to 0, which the pacing gate reads as "no pacing"
            "req_rate_limit": valid_req_rate_limit(
                os.getenv("REQ_RATE_LIMIT")) or REQ_RATE_LIMIT_DEFAULT,
            "dedup_enabled": env_bool("DEDUP_ENABLED", True),
            "auto_convert_jxl": env_bool("AUTO_CONVERT_JXL", False),
            "jxl_effort": max(1, min(9, env_int("JXL_EFFORT", 5)))
        }

    def get(self, key, default=None):
        with self._lock:
            return self.config.get(key, default)

    def snapshot(self):
        """A consistent copy of the whole config."""
        with self._lock:
            return dict(self.config)

    _BOOL_KEYS = frozenset({"use_proxy", "verify_tls", "dedup_enabled", "auto_convert_jxl"})
    # key -> (cast, min, max); floats that land on a whole number store as int
    # so the saved .env stays "7" not "7.0"
    _NUMERIC_KEYS = {
        "api_timeout": (int, 1, 3600),
        "retry_wait": (int, 0, 3600),
        "anti_ban_pause": (float, 0.0, 3600.0),
        "download_retries": (int, 1, 100),
        # req_rate_limit is coerced separately (valid_req_rate_limit):
        # the generic clamp would turn a negative into 0 = pacing off
        "jxl_effort": (int, 1, 9),
    }

    def _coerce(self, key, value):
        """(accepted, coerced) — junk values are refused, never stored, so a
        bad API payload cannot write a value the next startup cannot parse."""
        if key in self._BOOL_KEYS:
            if isinstance(value, bool):
                return True, value
            if isinstance(value, str):
                v = value.strip().lower()
                if v in _TRUE_SPELLINGS:
                    return True, True
                if v in _FALSE_SPELLINGS:
                    return True, False
                return False, None  # junk refused, never stored as False
            if isinstance(value, (int, float)):
                return (True, bool(value)) if value in (0, 1) else (False, None)
            return False, None
        if key == "req_rate_limit":
            # refused, never clamped: junk/0/negative/non-finite keeps
            # the previous limit instead of disabling pacing
            coerced = valid_req_rate_limit(value)
            return (coerced is not None), coerced
        if key in self._NUMERIC_KEYS:
            if isinstance(value, bool):
                return False, None
            cast, lo, hi = self._NUMERIC_KEYS[key]
            try:
                num = cast(str(value).strip()) if isinstance(value, str) else cast(value)
            except (TypeError, ValueError, OverflowError):
                return False, None
            if isinstance(num, float) and not math.isfinite(num):
                return False, None
            if cast is float and float(num).is_integer():
                num = int(num)
            if lo is not None:
                num = max(lo, num)
            if hi is not None:
                num = min(hi, num)
            return True, num
        if key == "proxy_url":
            return True, "" if value is None else str(value)
        return True, value

    def update(self, data):
        """Apply a settings patch atomically; returns the snapshot
        that was published (callers must not re-read key by key)."""
        with self._lock:
            if not isinstance(data, dict):
                return dict(self.config)
            new = dict(self.config)
            for key, value in data.items():
                if key in new:
                    accepted, coerced = self._coerce(key, value)
                    if accepted:
                        new[key] = coerced
            self.config = new
            return dict(new)

    def _env_path(self):
        return os.path.join(self.base_dir, ".env")

    def _write_env_lines(self, lines):
        write_lines(self._env_path(), lines)

    def _upsert_env_keys(self, env_keys):
        # Quote values for python-dotenv; embedded newlines must never become keys.
        env_keys = {k: str(v) for k, v in env_keys.items()}
        if any(any(c in value for c in "\0\n\r") for value in env_keys.values()):
            raise ValueError("Settings cannot contain NUL or newline characters")
        def env_line(key, value):
            value = value.replace("\\", "\\\\").replace("'", "\\'")
            return f"{key}='{value}'\n"
        with _DB_LOCK:
            from dotenv import dotenv_values
            existing = dotenv_values(self._env_path(), interpolate=False)
            existing.update(env_keys)
            new_lines = [env_line(k, v or "") for k, v in existing.items()]
            self._write_env_lines(new_lines)


    def save_config(self):
        cfg = self.snapshot()  # one generation, never a torn mix
        env_keys = {
            "USE_PROXY": str(cfg['use_proxy']).lower(),
            "PROXY_URL": cfg['proxy_url'],
            "VERIFY_TLS": str(cfg['verify_tls']).lower(),
            "API_TIMEOUT": str(cfg['api_timeout']),
            "RETRY_WAIT": str(cfg['retry_wait']),
            "ANTI_BAN_PAUSE": str(cfg['anti_ban_pause']),
            "DOWNLOAD_RETRIES": str(cfg['download_retries']),
            "DEDUP_ENABLED": str(cfg.get('dedup_enabled', True)).lower(),
            "AUTO_CONVERT_JXL": str(cfg.get('auto_convert_jxl', False)).lower(),
            "JXL_EFFORT": str(cfg.get('jxl_effort', 5)),
            "REQ_RATE_LIMIT": str(cfg['req_rate_limit'])
        }
        with _DB_LOCK:
            self._upsert_env_keys(env_keys)
            os.environ["DEDUP_ENABLED"] = env_keys["DEDUP_ENABLED"]
            os.environ["VERIFY_TLS"] = env_keys["VERIFY_TLS"]
            # the rate gate reads the env live — apply without restart
            os.environ["REQ_RATE_LIMIT"] = env_keys["REQ_RATE_LIMIT"]

    def save_api_settings(self, data):
        # Everything (keys, passwords, cookies included) goes back to .env so
        # it survives an app restart via load_dotenv. .env is gitignored;
        # cleartext on disk is the accepted trade-off for a local desktop app.
        # Merge, never replace: a partial payload (one site's form, a
        # retry, an older client) must not wipe every other credential.
        # Only fields actually present in `data` are written; an explicit
        # empty string still clears that one field.
        field_map = {
            "rule34_api_key": "RULE34_API_KEY",
            "rule34_user_id": "RULE34_USER_ID",
            "gelbooru_api_key": "GELBOORU_API_KEY",
            "gelbooru_user_id": "GELBOORU_USER_ID",
            "konachan_login": "KONACHAN_USERNAME",
            "konachan_password": "KONACHAN_PASSWORD",
            "sanka_login": "SANKA_LOGIN",
            "sanka_password": "SANKA_PASSWORD",
            "zerochan_login": "ZEROCHAN_LOGIN",
            "zerochan_password": "ZEROCHAN_PASSWORD",
            "pixiv_refresh_token": "PIXIV_REFRESH_TOKEN",
            "pixiv_cookie": "PIXIV_COOKIE",
            "danbooru_login": "DANBOORU_LOGIN",
            "danbooru_api_key": "DANBOORU_API_KEY",
            "gsbooru_api_key": "GSBOORU_API_KEY",
            "x_cookies": "X_COOKIES",
            "x_username": "X_USERNAME",
        }
        data = data or {}
        env_keys = {env: str(data[field]) for field, env in field_map.items()
                    if field in data and data[field] is not None
                    and isinstance(data[field], (str, int, float))}
        if not env_keys:
            return
        # File write + env publish under one lock (load_api_settings
        # takes it too): publishing env after releasing let a reader
        # merge the NEW file with the OLD env — and env wins, so it
        # saw the pre-save secret.
        with _DB_LOCK:
            self._upsert_env_keys(env_keys)
            for k, v in env_keys.items():
                os.environ[k] = v

    def load_api_settings(self):
        from dotenv import dotenv_values
        with _DB_LOCK:
            config = dotenv_values(self._env_path(), interpolate=False)
            # runtime env (set by save_api_settings / load_dotenv)
            # wins over file; read both under the save lock so the
            # pair is one generation, not file-new/env-old
            resolved = dict(config)
            resolved.update(os.environ)
        return {
            "rule34_api_key": resolved.get("RULE34_API_KEY", ""),
            "rule34_user_id": resolved.get("RULE34_USER_ID", ""),
            "gelbooru_api_key": resolved.get("GELBOORU_API_KEY", ""),
            "gelbooru_user_id": resolved.get("GELBOORU_USER_ID", ""),
            "konachan_login": resolved.get("KONACHAN_USERNAME", ""),
            "konachan_password": resolved.get("KONACHAN_PASSWORD", ""),
            "sanka_login": resolved.get("SANKA_LOGIN", ""),
            "sanka_password": resolved.get("SANKA_PASSWORD", ""),
            "zerochan_login": resolved.get("ZEROCHAN_LOGIN", resolved.get("ZEROCHAN_USERNAME", "")),
            "zerochan_password": resolved.get("ZEROCHAN_PASSWORD", ""),
            "pixiv_refresh_token": resolved.get("PIXIV_REFRESH_TOKEN", ""),
            "pixiv_cookie": resolved.get("PIXIV_COOKIE", ""),
            "danbooru_login": resolved.get("DANBOORU_LOGIN", ""),
            "danbooru_api_key": resolved.get("DANBOORU_API_KEY", ""),
            "gsbooru_api_key": resolved.get("GSBOORU_API_KEY", ""),
            "x_cookies": resolved.get("X_COOKIES", ""),
            "x_username": resolved.get("X_USERNAME", "")
        }


_settings_instance = None
_settings_lock = threading.Lock()

def get_settings(base_dir=None):
    global _settings_instance
    if _settings_instance is None:
        with _settings_lock:
            if _settings_instance is None:
                _settings_instance = SettingsManager(base_dir)
    return _settings_instance

# same batched-write trap as gallery.json: a lost image_history record takes
# the tags with it, so flush on every exit path that runs atexit
atexit.register(DatabaseManager.flush_image_history)
atexit.register(DatabaseManager.flush_learned_tags)
