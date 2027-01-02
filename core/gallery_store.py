"""SQLite store for the gallery index and the image history.

gallery.json / image_history.json held every entry parsed in RAM for the whole
process life, so memory scaled with the library (measured ~1.5MB per 10k
history entries; ~600MB resident at a ~90k-download install). Entries now live
in SQLite and only the lightweight columns stay resident.

TAG SAFETY (the whole point of the split):

Tags live in their own table, `gallery_tags`, written *only* by the explicit
tag-writing entry points below (`insert_entry`, `set_tags`, `merge_tags`,
`history_insert`, `set_history_tags`). A filepath / favourite / meta_mtime
update writes that table not at all, so a stale or tagless in-memory entry
structurally cannot wipe tags the way a whole-record rewrite used to.

The original JSON files are renamed to *.migrated, never deleted, and
migration verifies every entry's tags round-trip before it commits — on any
mismatch it raises and leaves the JSON in place to be retried.
"""
import atexit
from core import fastjson as json
import os
import re
import sqlite3
import threading
from contextlib import contextmanager

TAG_BUCKETS = (
    "tag", "artist", "character", "copyright",
    "metadata", "outfit", "group", "hair", "eyes",
)

# Resident columns: everything except tags. `sources`, `meta_mtime` and
# `md5_misses` are sparse/small and read on the hot paths; tags are ~72% of
# the bytes and are the only thing we keep off the heap.
ENTRY_FIELDS = (
    "id", "filename", "filepath", "site", "favourite",
    "downloaded_at", "rating", "sources", "meta_mtime", "md5_misses",
    "width", "height",
)


from core.runtime_paths import app_base_dir as _app_base_dir

BASE_DIR = _app_base_dir()
DATABASE_DIR = os.path.join(BASE_DIR, "database")
GALLERY_DB_FILE = os.path.join(DATABASE_DIR, "gallery.db")
GALLERY_JSON_FILE = os.path.join(DATABASE_DIR, "gallery.json")
HISTORY_JSON_FILE = os.path.join(DATABASE_DIR, "image_history.json")


class MigrationError(RuntimeError):
    """gallery.json did not round-trip into SQLite — JSON left untouched."""


def _normalize_tags(tags):
    """Accept every historical tag shape: categorized dict, or a legacy flat list.

    Values are coerced to deduped strings and capped: a corrupt/hostile
    row with nested junk or 100k tags must not poison the index."""
    def clean(vals):
        if isinstance(vals, str):
            vals = [vals]
        if not isinstance(vals, (list, tuple, set)):
            return []
        out, seen = [], set()
        for t in vals:
            if not isinstance(t, (str, int, float)) or isinstance(t, bool):
                continue
            t = str(t).strip()[:200]
            if t and t.lower() not in seen:
                seen.add(t.lower()); out.append(t)
            if len(out) >= 500:
                break
        return out
    if isinstance(tags, dict):
        return {str(k)[:64]: clean(v) for k, v in list(tags.items())[:32]}
    if isinstance(tags, (list, tuple, set)):
        return {"tag": clean(tags)}
    return {}


def _idx_key(tag):
    """Python twin of SQL `LOWER(REPLACE(tag, '_', ' '))`.

    ASCII-only lower on purpose: SQLite's LOWER() leaves non-ASCII alone, and
    a full str.lower() here would file a non-ASCII-tagged tag under a
    different key than the build query produced — making results depend on
    whether that tag had been rewritten since startup.
    """
    return "".join(c.lower() if "A" <= c <= "Z" else c
                   for c in str(tag)).replace("_", " ")


def _needles(term):
    """Search needles for a term.

    Some sites store tags with \\uXXXX escapes (e.g. >_< arrives as
    >_\\u003C and the vocab indexes the escape verbatim), so a term with
    `<` also tries the escaped spelling. The decoded needle covers rows
    that were stored unescaped."""
    base = _idx_key(term)
    enc = base.replace("<", "\\u003c")
    needles = [base] if enc == base else [base, enc]
    # intake full-lowers the query but index keys ASCII-lower stored tags:
    # a stored ÄBC keys as Äbc, so also try non-ASCII-uppercased needle
    upper = "".join(c.upper() if ord(c) > 127 else c for c in base)
    if upper not in needles:
        needles.append(upper)
    return needles


def _tags_fingerprint(tags):
    """Order- and duplicate-insensitive identity for an entry's tags.

    Buckets compare as sets: list order carries no meaning and one image
    carries each tag once (repeats are deduped on write), so a reordered or
    de-duplicated bucket is the same tag set — only a genuinely missing tag
    changes this.
    """
    tags = _normalize_tags(tags)
    return json.dumps(
        {b: sorted({str(t) for t in (tags.get(b) or [])}) for b in TAG_BUCKETS
         if tags.get(b)},
        sort_keys=True, separators=(",", ":"),
    )


def _tags_from_row(rows):
    """[(bucket, tag)] -> {bucket: [tag]}"""
    out = {}
    for bucket, tag in rows:
        out.setdefault(bucket, []).append(tag)
    return out


def _entry_from_row(row):
    """sqlite row -> the entry shape callers expect (sources is stored as JSON).

    None-valued columns are omitted: this is the shape of every row in the
    permanently resident gallery list, and four optional columns (rating,
    sources, meta_mtime, md5_misses) are None for ~95% of rows — skipping
    them builds a smaller dict, ~25% less resident RAM. Reads via .get()
    see the same values and saves write the same NULLs back.
    """
    d = {k: v for k, v in dict(row).items() if v is not None}
    d["favourite"] = bool(d.get("favourite"))
    src = d.get("sources")
    if isinstance(src, str):
        try:
            d["sources"] = json.loads(src)
        except ValueError:
            d["sources"] = None
    return d


class GalleryStore:
    """Thread-safe SQLite-backed gallery + image history."""

    def __init__(self, db_path=None, gallery_json=None, history_json=None):
        # Resolved here, not in the signature: Python binds def-arg defaults
        # when the module is imported, so the test harness redirecting these
        # constants afterwards would never be seen — and a test would build
        # its store on top of the app's real data.
        self.db_path = db_path or GALLERY_DB_FILE
        # A store pointed at a non-default db (tests, tmp dirs) must not
        # default its migration sources to the real user JSON: migration
        # renames those files to *.migrated, so a tmp store could retire
        # the user's actual gallery/history. Default to siblings of the
        # db instead; the real paths only pair with the real db.
        if self.db_path == GALLERY_DB_FILE:
            default_gallery_json = GALLERY_JSON_FILE
            default_history_json = HISTORY_JSON_FILE
        elif self.db_path == ":memory:":
            # No directory to be a sibling of; "" never exists, so the
            # migration source checks simply skip.
            default_gallery_json = ""
            default_history_json = ""
        else:
            db_dir = os.path.dirname(os.path.abspath(self.db_path))
            default_gallery_json = os.path.join(db_dir, "gallery.json")
            default_history_json = os.path.join(db_dir, "image_history.json")
        self.gallery_json = gallery_json or default_gallery_json
        self.history_json = history_json or default_history_json
        self._lock = threading.RLock()
        self._conn = None
        self._migrated = False
        self._closed = False
        # ids first inserted outside a full-replace save (a download landing
        # while a rescan snapshot is in flight): the next save_entries whose
        # snapshot predates them must not prune them (see save_entries)
        self._recent_insert_ids = set()

    # --- connection / schema -------------------------------------------------

    def _connect(self):
        with self._lock:
            if self._closed:
                # A closed store must stay closed: silently reconnecting
                # resurrects a second live store on the same DB next to
                # the singleton that replaced this one.
                raise RuntimeError("gallery store is closed")
            if self._conn is not None:
                return self._conn
            os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
            conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS gallery (
                    id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    filepath TEXT,
                    site TEXT,
                    favourite INTEGER NOT NULL DEFAULT 0,
                    downloaded_at TEXT,
                    rating TEXT,
                    sources TEXT,
                    meta_mtime REAL,
                    md5_misses INTEGER,
                    width INTEGER,
                    height INTEGER
                )
            """)
            # pre-200 rows predate the dimension columns — ALTER is idempotent
            # per column, so probe before adding
            _cols = {r[1] for r in conn.execute("PRAGMA table_info(gallery)")}
            for _c in ("width", "height"):
                if _c not in _cols:
                    conn.execute(f"ALTER TABLE gallery ADD COLUMN {_c} INTEGER")
            # User star ratings were removed (2026-12-31): drop the
            # columns a brief earlier build added, so no rating /
            # comment / colour-label data lingers in the store.
            for _c in ("user_rating", "user_comment", "color_label"):
                if _c in _cols:
                    try:
                        conn.execute(
                            f"ALTER TABLE gallery DROP COLUMN {_c}")
                    except sqlite3.OperationalError:
                        pass  # ancient SQLite: column stays, unused
            conn.execute("CREATE INDEX IF NOT EXISTS idx_gallery_dims ON gallery(width, height)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_gallery_filename ON gallery(filename)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_gallery_filepath ON gallery(filepath)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_gallery_ts ON gallery(downloaded_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_gallery_site ON gallery(site)")
            # Tags are isolated here on purpose — see module docstring.
            # Uniqueness dedups repeated tags inside a bucket ('brown_hair'
            # twice), which is desired: one image carries each tag once.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS gallery_tags (
                    gallery_id TEXT NOT NULL,
                    bucket TEXT NOT NULL,
                    tag TEXT NOT NULL,
                    PRIMARY KEY (gallery_id, bucket, tag)
                ) WITHOUT ROWID
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_gt_tag ON gallery_tags(tag)")
            conn.execute("CREATE TABLE IF NOT EXISTS gallery_tag_terms (tag TEXT PRIMARY KEY, normalized TEXT NOT NULL) WITHOUT ROWID")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tag_terms_normalized ON gallery_tag_terms(normalized)")
            conn.execute("CREATE TABLE IF NOT EXISTS gallery_search_state (version INTEGER PRIMARY KEY)")
            conn.execute("""CREATE TRIGGER IF NOT EXISTS gallery_terms_insert AFTER INSERT ON gallery_tags
                BEGIN INSERT OR IGNORE INTO gallery_tag_terms(tag, normalized)
                VALUES (NEW.tag, LOWER(REPLACE(NEW.tag, '_', ' '))); END""")
            conn.execute("""CREATE TRIGGER IF NOT EXISTS gallery_terms_delete AFTER DELETE ON gallery_tags
                BEGIN DELETE FROM gallery_tag_terms WHERE tag = OLD.tag
                AND NOT EXISTS (SELECT 1 FROM gallery_tags WHERE tag = OLD.tag); END""")
            if not conn.execute("SELECT 1 FROM gallery_search_state WHERE version=1").fetchone():
                conn.execute("INSERT OR IGNORE INTO gallery_tag_terms SELECT DISTINCT tag, LOWER(REPLACE(tag, '_', ' ')) FROM gallery_tags")
                conn.execute("INSERT INTO gallery_search_state VALUES (1)")

            conn.execute("""
                CREATE TABLE IF NOT EXISTS image_history (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    site TEXT,
                    filename TEXT,
                    filepath TEXT,
                    tags TEXT,
                    downloaded_at REAL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_hist_filename ON image_history(filename)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_hist_filepath ON image_history(filepath)")
            conn.commit()
            try:
                self._migrate_if_needed(conn)
            except Exception:
                # do not cache a connection to an unverified store: a later
                # call would silently serve an empty gallery, which looks
                # exactly like data loss. Fail loudly every time instead —
                # the source JSON is still on disk, untouched.
                self._conn = None
                try:
                    conn.close()
                except Exception:
                    pass
                raise
            self._conn = conn
            return conn

    # --- one-time JSON -> SQLite migration -----------------------------------

    def _migrate_if_needed(self, conn):
        """Import the JSON stores once, verifying tags round-trip."""
        with self._lock:
            have = conn.execute("SELECT COUNT(*) FROM gallery").fetchone()[0]
            src = self.gallery_json
            if have or not os.path.exists(src):
                # history migrates independently: a gallery DB created
                # first must not strand image_history.json forever
                hist_have = conn.execute(
                    "SELECT COUNT(*) FROM image_history").fetchone()[0]
                if not hist_have and os.path.exists(self.history_json):
                    self._import_history_locked(conn)
                    conn.commit()
                    try:
                        os.replace(self.history_json,
                                   self.history_json + ".migrated")
                    except OSError:
                        pass
                return
            try:
                with open(src, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception as e:
                # leave the file alone; refusing the connection (caller does)
                # beats serving an empty gallery that looks like data loss
                raise MigrationError(
                    f"corrupt gallery source {src}: {e}") from e
            entries = data.get("images", []) if isinstance(data, dict) else []

            # 1) verify every entry's tags would round-trip before writing
            expected = {}
            for e in entries:
                key = str(e.get("id") or e.get("filepath") or e.get("filename") or "") or None
                if key is None:
                    continue
                expected[key] = _tags_fingerprint(e.get("tags"))

            # one implicit transaction: python's sqlite3 auto-begins on DML, so
            # rollback() below undoes the whole import if verification fails
            try:
                for e in entries:
                    self._insert_entry_locked(conn, e)
                # 2) read back and compare
                got = self._fingerprints_locked(conn)
                bad = [k for k, fp in expected.items() if got.get(k) != fp]
                if bad:
                    raise MigrationError(
                        f"{len(bad)} entries did not round-trip their tags (first: {bad[:3]})")
                self._import_history_locked(conn)
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            # 3) only now retire the JSON — kept, never deleted
            for path, suffix in ((self.gallery_json, ".migrated"),
                                 (self.history_json, ".migrated")):
                try:
                    if os.path.exists(path):
                        os.replace(path, path + suffix)
                except OSError:
                    pass

    def _fingerprints_locked(self, conn):
        out = {}
        cur = conn.execute("SELECT gallery_id, bucket, tag FROM gallery_tags")
        tmp = {}
        for row in cur:
            tmp.setdefault(row["gallery_id"], []).append((row["bucket"], row["tag"]))
        for gid, rows in tmp.items():
            out[gid] = _tags_fingerprint(_tags_from_row(rows))
        # entries with no tags at all still need a key
        for row in conn.execute("SELECT id FROM gallery"):
            out.setdefault(row["id"], _tags_fingerprint({}))
        return out

    def _insert_entry_locked(self, conn, e):
        fn = e.get("filename")
        if not fn:
            return
        gid = self._upsert_fields_locked(conn, e)
        self._set_tags_locked(conn, gid, e.get("tags"))

    def _set_tags_locked(self, conn, gid, tags):
        """Replace one entry's tags. Only ever called with real tag data."""
        conn.execute("DELETE FROM gallery_tags WHERE gallery_id = ?", (gid,))
        tags = _normalize_tags(tags)
        rows = []
        if tags:
            for bucket, vals in tags.items():
                if not isinstance(vals, (list, tuple, set)):
                    continue
                rows.extend((gid, str(bucket), str(v)) for v in vals if v)
        if rows:
            conn.executemany(
                "INSERT OR IGNORE INTO gallery_tags (gallery_id, bucket, tag) VALUES (?,?,?)",
                rows)

    def _import_history_locked(self, conn):
        if not os.path.exists(self.history_json):
            return
        try:
            with open(self.history_json, "r", encoding="utf-8") as f:
                hist = json.load(f)
        except Exception as e:
            # never retire a corrupt source: raising keeps the JSON in place
            # (and refuses the connection) so the import can be retried
            raise MigrationError(
                f"corrupt history source {self.history_json}: {e}") from e
        rows = [(h.get("site"), h.get("filename"), h.get("filepath"),
                 json.dumps(h.get("tags") or {}), h.get("downloaded_at"))
                for h in hist if isinstance(h, dict)]
        if rows:
            conn.executemany(
                """INSERT INTO image_history
                   (site, filename, filepath, tags, downloaded_at)
                   VALUES (?,?,?,?,?)""", rows)

    # --- gallery: reads ------------------------------------------------------

    def count(self):
        with self._lock:
            return self._connect().execute("SELECT COUNT(*) FROM gallery").fetchone()[0]

    def lightweight_entries(self):
        """Every entry WITHOUT tags — this is what stays resident."""
        with self._lock:
            conn = self._connect()
            cols = ", ".join(ENTRY_FIELDS)
            out = []
            for row in conn.execute(f"SELECT {cols} FROM gallery"):
                out.append(_entry_from_row(row))
            return out

    def chunk_with_tags(self, offset, limit):
        """A slice of full entries (tags included) for chunked filtering.

        Filtering is elementwise, so callers can walk the whole gallery one
        chunk at a time and never hold more than `limit` entries' tags.
        """
        with self._lock:
            conn = self._connect()
            cols = ", ".join(f"g.{c}" for c in ENTRY_FIELDS)
            rows = conn.execute(
                f"SELECT {cols} FROM gallery g ORDER BY g.rowid LIMIT ? OFFSET ?", (limit, offset)).fetchall()
            if not rows:
                return []
            ids = [r["id"] for r in rows]
            tagmap = self._tags_for_ids(conn, ids)
            out = []
            for r in rows:
                d = _entry_from_row(r)
                d["tags"] = tagmap.get(d["id"], {})
                out.append(d)
            return out

    def _tags_for_ids(self, conn, ids):
        if not ids:
            return {}
        out = {}
        ids = list(dict.fromkeys(ids))
        # macOS/system SQLite builds may retain the 999-variable limit.
        # Batch offline/full-library reads as well as normal page reads.
        for offset in range(0, len(ids), 500):
            batch = ids[offset:offset + 500]
            marks = ",".join("?" * len(batch))
            cur = conn.execute(
                f"SELECT gallery_id, bucket, tag FROM gallery_tags WHERE gallery_id IN ({marks})", batch)
            # bucket directly into {id: {bucket: [tag]}} — collecting
            # (bucket, tag) tuples and re-walking them cost ~2.4x the
            # bucketing time on a 20k-row read
            for row in cur:
                entry = out.get(row["gallery_id"])
                if entry is None:
                    out[row["gallery_id"]] = {row["bucket"]: [row["tag"]]}
                else:
                    vals = entry.get(row["bucket"])
                    if vals is None:
                        entry[row["bucket"]] = [row["tag"]]
                    else:
                        vals.append(row["tag"])
        return out

    def relocate_filepath(self, old, new, absolute_old=None, absolute_new=None):
        """Move a file while retaining its gallery date, tags, id and favourites."""
        fallback_date = None
        if absolute_old:
            from datetime import datetime
            try:
                fallback_date = datetime.fromtimestamp(os.path.getmtime(absolute_old)).isoformat()
            except OSError:
                pass
        with self._lock:
            conn = self._connect()
            pairs = [(old, new)]
            if absolute_old and absolute_old != old:
                pairs.append((absolute_old, absolute_new))
            try:
                for before, after in pairs:
                    variants = {before, before.replace('\\', '/'), before.replace('/', '\\')}
                    for variant in variants:
                        if fallback_date:
                            conn.execute("UPDATE gallery SET downloaded_at = ? WHERE filepath = ? "
                                         "AND (downloaded_at IS NULL OR downloaded_at = '')",
                                         (fallback_date, variant))
                        for table in ('gallery', 'image_history'):
                            conn.execute(f'UPDATE {table} SET filepath = ?, filename = ? WHERE filepath = ?',
                                         (after, os.path.basename(absolute_new or new), variant))
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def get_entry(self, gid):
        """One full entry (tags included) by id."""
        with self._lock:
            conn = self._connect()
            cols = ", ".join(ENTRY_FIELDS)
            row = conn.execute(f"SELECT {cols} FROM gallery WHERE id = ?", (gid,)).fetchone()
            if row is None:
                return None
            d = _entry_from_row(row)
            d["tags"] = self._tags_for_ids(conn, [gid]).get(gid, {})
            return d

    def get_tags(self, gid):
        """One entry's tags, or {} — the recovery/compare path."""
        with self._lock:
            conn = self._connect()
            cur = conn.execute(
                "SELECT bucket, tag FROM gallery_tags WHERE gallery_id = ?", (gid,))
            return _tags_from_row([(r["bucket"], r["tag"]) for r in cur])

    def filenames(self):
        with self._lock:
            return {r["filename"] for r in
                    self._connect().execute("SELECT filename FROM gallery")}

    def all_entries_with_tags(self):
        """Full entries — offline scripts only; this is the resident-RAM path."""
        # Under the writer lock like every other read on the shared
        # connection: unlocked, this saw another thread's uncommitted
        # (possibly half-pruned) transaction and could interleave its
        # two queries with a commit, returning torn entry/tag pairs.
        with self._lock:
            conn = self._connect()
            cols = ", ".join(ENTRY_FIELDS)
            rows = conn.execute(f"SELECT {cols} FROM gallery ORDER BY rowid").fetchall()
            tagmap = self._tags_for_ids(conn, [r["id"] for r in rows])
            out = []
            for r in rows:
                d = _entry_from_row(r)
                d["tags"] = tagmap.get(d["id"], {})
                out.append(d)
            return out

    # --- gallery: writes -----------------------------------------------------

    def _upsert_fields_locked(self, conn, e):
        """Write the non-tag columns. tags are not reachable from here."""
        fn = e.get("filename")
        if not fn:
            return None
        gid = str(e.get("id") or e.get("filepath") or fn)
        # Upsert rewrites only this table — gallery_tags, keyed by the
        # same id, is untouched, which is what keeps a tagless entry from
        # ever clearing the tags that are stored for it.
        conn.execute(
            """INSERT INTO gallery
               (id, filename, filepath, site, favourite, downloaded_at,
                rating, sources, meta_mtime, md5_misses, width, height)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                filename=excluded.filename, filepath=excluded.filepath,
                site=excluded.site, favourite=excluded.favourite,
                downloaded_at=excluded.downloaded_at,
                rating=excluded.rating, sources=excluded.sources,
                meta_mtime=excluded.meta_mtime,
                md5_misses=excluded.md5_misses,
                width=COALESCE(excluded.width, gallery.width),
                height=COALESCE(excluded.height, gallery.height)""",
            (gid, fn, e.get("filepath"), e.get("site"),
             1 if e.get("favourite") else 0, e.get("downloaded_at"),
             e.get("rating"),
             json.dumps(e.get("sources")) if e.get("sources") is not None else None,
             e.get("meta_mtime"), e.get("md5_misses"),
             e.get("width"), e.get("height")))
        return gid

    def _existing_rows_locked(self, conn):
        cols = ", ".join(ENTRY_FIELDS)
        return {r["id"]: tuple(r[c] for c in ENTRY_FIELDS)
                for r in conn.execute(f"SELECT {cols} FROM gallery")}

    @staticmethod
    def _entry_values(e, existing=None):
        """The gallery-row tuple `e` would write (ENTRY_FIELDS order),
        with the upsert's width/height COALESCE applied against the
        stored row — so an unchanged entry compares equal and its
        upsert can be skipped entirely."""
        fn = e.get("filename")
        if not fn:
            return None, None
        gid = str(e.get("id") or e.get("filepath") or fn)
        width = e.get("width")
        height = e.get("height")
        if existing is not None:
            if width is None:
                width = existing[-2]  # ENTRY_FIELDS: ..., width, height
            if height is None:
                height = existing[-1]
        return gid, (gid, fn, e.get("filepath"), e.get("site"),
                     1 if e.get("favourite") else 0,
                     e.get("downloaded_at"), e.get("rating"),
                     json.dumps(e.get("sources"))
                     if e.get("sources") is not None else None,
                     e.get("meta_mtime"), e.get("md5_misses"),
                     width, height)

    def _upsert_if_changed_locked(self, conn, e, existing_rows):
        gid, values = self._entry_values(
            e, existing_rows.get(
                str(e.get("id") or e.get("filepath")
                    or e.get("filename") or "")))
        if gid is None:
            return None
        if existing_rows.get(gid) == values:
            return gid  # rescan re-saves every row; most never change
        gid = self._upsert_fields_locked(conn, e)
        if gid is not None:
            existing_rows[gid] = values
        return gid

    @staticmethod
    def _tags_unchanged(old, new):
        """True when rewriting `new` over stored `old` would store the
        identical tag set. Fingerprints ignore order/duplicates (the
        table dedups anyway); non-standard buckets or value shapes
        always rewrite, since the fingerprint cannot see them."""
        for tags in (old, new):
            if isinstance(tags, dict):
                for bucket, vals in tags.items():
                    if bucket not in TAG_BUCKETS:
                        return False
                    if vals and not isinstance(vals, (list, tuple, set)):
                        return False
        return _tags_fingerprint(old) == _tags_fingerprint(new)

    def _set_tags_if_changed_locked(self, conn, gid, tags, known):
        if gid in known and self._tags_unchanged(known[gid], tags):
            return
        self._set_tags_locked(conn, gid, tags)
        known[gid] = _normalize_tags(tags)

    def _known_tags_locked(self, conn, entries, existing_rows):
        ids = []
        for e in entries:
            if "tags" not in e:
                continue
            gid = str(e.get("id") or e.get("filepath")
                      or e.get("filename") or "")
            if gid in existing_rows:
                ids.append(gid)
        found = self._tags_for_ids(conn, ids) if ids else {}
        # zero-tag rows are known-empty, not unknown
        return {gid: found.get(gid, {}) for gid in dict.fromkeys(ids)}

    def save_entries(self, entries, allow_empty=False):
        """Full-replace save (what save_gallery does).

        Tags are written ONLY for entries carrying a `tags` key; an entry
        without one updates just its own columns. Rows missing from
        `entries` are pruned along with their tags — that is how a rescan
        deletes entries whose file is gone.

        An empty (or all-invalid) `entries` against a non-empty store is
        refused unless allow_empty=True: the sole caller passes
        data.get("images", []), so a load failure upstream would otherwise
        prune the whole gallery and its tags in one silent save.
        """
        entries = list(entries)
        with self._lock:
            conn = self._connect()
            present = set()
            try:
                existing_rows = self._existing_rows_locked(conn)
                existing = list(existing_rows)
                known_tags = self._known_tags_locked(
                    conn, entries, existing_rows)
                for e in entries:
                    gid = self._upsert_if_changed_locked(
                        conn, e, existing_rows)
                    if gid is None:
                        continue
                    present.add(gid)
                    if "tags" in e:
                        self._set_tags_if_changed_locked(
                            conn, gid, e["tags"], known_tags)
                if not present and existing and not allow_empty:
                    raise ValueError(
                        "save_entries: refusing to prune "
                        f"{len(existing)} gallery entries from an empty save; "
                        "pass allow_empty=True to clear the gallery")
                # Rows inserted after the caller's snapshot was taken are
                # absent from `entries` through no fault of their own —
                # pruning them deletes a just-downloaded entry and its
                # tags. Give such rows one save of grace: a later snapshot
                # either includes them (clearing the mark below) or still
                # omits them once the grace is spent, and then they prune
                # like any other dead row.
                absent = [gid for gid in existing if gid not in present]
                stale = [gid for gid in absent
                         if gid not in self._recent_insert_ids]
                protected = [gid for gid in absent
                             if gid in self._recent_insert_ids]
                for gid in stale:
                    conn.execute("DELETE FROM gallery_tags WHERE gallery_id = ?", (gid,))
                    conn.execute("DELETE FROM gallery WHERE id = ?", (gid,))
                conn.commit()
                self._recent_insert_ids.difference_update(present)
                self._recent_insert_ids.difference_update(protected)
            except Exception:
                # a half-done prune left open would ride the next unrelated commit
                conn.rollback()
                raise
            return len(stale)

    def save_entries_partial(self, entries):
        """Upsert only the given entries; rows absent here remain untouched."""
        entries = list(entries)
        with self._lock:
            conn = self._connect()
            existing_rows = self._existing_rows_locked(conn)
            existing = set(existing_rows)
            known_tags = self._known_tags_locked(
                conn, entries, existing_rows)
            try:
                for e in entries:
                    gid = str(e.get("id") or e.get("filepath")
                              or e.get("filename") or "")
                    is_new = bool(gid) and gid not in existing
                    existing.add(gid)
                    gid = self._upsert_if_changed_locked(
                        conn, e, existing_rows)
                    if gid is None:
                        continue
                    if is_new:
                        self._recent_insert_ids.add(gid)
                    if "tags" in e:
                        self._set_tags_if_changed_locked(
                            conn, gid, e["tags"], known_tags)
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    @contextmanager
    def _txn_locked(self):
        """Commit on success, roll back on any failure (lock held by caller).

        Writers that skipped the rollback left a half-done transaction open
        on the shared connection, to be flushed by the next unrelated
        commit — or seen torn by the next reader."""
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise

    @contextmanager
    def _reader(self):
        """Short-lived WAL snapshot; don't queue reads behind a Python writer."""
        if self._closed:
            raise RuntimeError("gallery store is closed")
        if self.db_path == ':memory:':
            with self._lock:
                yield self._connect()
            return
        if self._conn is None:
            self._connect()
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def get_tags_many(self, ids):
        """{id: tags} for a batch — the on-demand tag read for filtering."""
        with self._reader() as conn:
            return self._tags_for_ids(conn, list(ids))

    def tag_counts(self, ids):
        """{id: tag count} in chunks — rescan only needs to know which
        rows are tag-poor; loading every tag string into RAM to count
        them was the rescan's biggest allocation."""
        ids = list(dict.fromkeys(ids))
        out = {}
        with self._reader() as conn:
            for offset in range(0, len(ids), 500):
                batch = ids[offset:offset + 500]
                marks = ",".join("?" * len(batch))
                for row in conn.execute(
                        "SELECT gallery_id, COUNT(*) FROM gallery_tags "
                        f"WHERE gallery_id IN ({marks}) "
                        "GROUP BY gallery_id", batch):
                    out[row[0]] = row[1]
        return out

    def ids_matching_tags(self, term: str, exact: bool = False) -> set:
        """Search the persistent vocabulary, then indexed tag postings.

        Only distinct tag strings are scanned for substring queries. No full
        Python inverted index is built or rebuilt after a rescan. instr is
        literal: percent/underscore are not SQL wildcard operators here.
        """
        needle = _needles(term)
        predicate = "normalized = ?" if exact else "instr(normalized, ?) > 0"
        clause = " OR ".join([predicate] * len(needle))
        # A separate WAL reader can search while a bulk save holds the writer
        # lock. It sees a committed snapshot; the trigger updates vocabulary
        # and tag rows atomically. Close immediately: no connection pool growth.
        with self._reader() as conn:
            return {row[0] for row in conn.execute(
                "SELECT DISTINCT gallery_id FROM gallery_tags WHERE tag IN "
                "(SELECT tag FROM gallery_tag_terms WHERE " + clause + ")",
                tuple(needle))}

    def warm_search_index(self):
        """Ensure the persistent vocabulary exists; no resident tag sets."""
        self._connect()

    def ids_matching_dims(self, conds):
        """{ids matching every (dim, op, value)} — h:/w: search answered by
        SQL. op is '=', '>' or '<'. Rows without a stored dimension never
        match, so a negated term's set subtracts cleanly: undimensioned rows
        (videos, not yet backfilled) stay in the result."""
        if not conds:
            return set()
        clause = " AND ".join(
            f"{col} IS NOT NULL AND {col} {sqlop} ?" for col, sqlop, _ in conds)
        args = tuple(v for _, _, v in conds)
        with self._reader() as conn:
            return {r[0] for r in conn.execute(
                f"SELECT id FROM gallery WHERE {clause}", args)}

    def entries_missing_dims(self, limit):
        """[(id, filepath)] for the dimension backfill, oldest first.
        width = -1 marks a row probed and undimensionable (video or corrupt
        file) so it is not re-probed forever."""
        with self._reader() as conn:
            return [(r[0], r[1]) for r in conn.execute(
                "SELECT id, filepath FROM gallery "
                "WHERE (width IS NULL OR height IS NULL) AND filepath IS NOT NULL "
                "LIMIT ?", (limit,))]

    def reset_dim_sentinels(self):
        """Un-mark image files that were probed undimensionable.

        An earlier backfill resolved relative paths against the wrong
        working directory, so whole libraries of perfectly readable jxl/png
        rows were poisoned with the -1 sentinel. Videos (which PIL can
        never read) keep theirs."""
        conds = " OR ".join("lower(filepath) LIKE '%." + ext + "'"
                            for ext in ("jxl", "jpg", "jpeg", "png", "webp",
                                        "gif", "bmp", "tiff", "tif"))
        with self._lock, self._txn_locked() as conn:
            conn.execute(
                "UPDATE gallery SET width = NULL, height = NULL "
                "WHERE width = -1 AND height = -1 AND (" + conds + ")")

    def set_dims_bulk(self, rows):
        """[(width, height, id)] written in one transaction — the backfill's
        commit-per-row made 30k probes crawl at sqlite's fsync pace."""
        if not rows:
            return
        with self._lock, self._txn_locked() as conn:
            # Only fill still-missing dims: the batch was probed from a
            # snapshot, and a concurrent writer may have stored real
            # dims since — a stale -1/probe must not overwrite them.
            conn.executemany(
                "UPDATE gallery SET width = ?, height = ? WHERE id = ? "
                "AND (width IS NULL OR height IS NULL)", rows)

    def all_ids(self):
        """Every gallery id — the starting set for an all-negation search."""
        with self._reader() as conn:
            return {r[0] for r in conn.execute("SELECT id FROM gallery")}

    def insert_entry(self, record):
        with self._lock:
            conn = self._connect()
            gid = str(record.get("id") or record.get("filepath")
                      or record.get("filename") or "")
            is_new = bool(gid) and conn.execute(
                "SELECT 1 FROM gallery WHERE id = ?",
                (gid,)).fetchone() is None
            try:
                self._insert_entry_locked(conn, record)
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            if is_new:
                self._recent_insert_ids.add(gid)

    def update_fields(self, gid, fields):
        """Update non-tag columns only — tags are not reachable from here."""
        cols = [c for c in ENTRY_FIELDS if c in fields and c != "id"]
        if not cols:
            return
        with self._lock:
            conn = self._connect()
            # sources is a list in the entry dicts and JSON text in the row —
            # passing it raw is a "type 'list' is not supported" bind error
            vals = [json.dumps(fields[c]) if c == "sources" and fields[c] is not None
                    else fields[c] for c in cols]
            try:
                conn.execute(
                    f"UPDATE gallery SET {', '.join(f'{c} = ?' for c in cols)} WHERE id = ?",
                    vals + [gid])
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def set_tags(self, gid, tags):
        with self._lock:
            conn = self._connect()
            try:
                known = self._tags_for_ids(conn, [gid])
                known.setdefault(gid, {})
                self._set_tags_if_changed_locked(conn, gid, tags, known)
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def set_tags_many(self, pairs, batch=500):
        """[(gid, tags)] written with one commit per `batch` entries.

        recategorize_all used to commit per changed entry — a heal
        over a large library paid an fsync-paced commit per row.
        Unchanged sets are skipped. A crash mid-heal leaves earlier
        batches healed and the rest untouched; the caller records
        the heal as done only after this returns, so a rerun
        finishes the remainder (idempotent). Returns entries
        actually rewritten."""
        pairs = list(pairs)
        changed = 0
        with self._lock:
            conn = self._connect()
            try:
                for start in range(0, len(pairs), batch):
                    chunk = pairs[start:start + batch]
                    known = self._tags_for_ids(
                        conn, [gid for gid, _ in chunk])
                    for gid, tags in chunk:
                        if gid in known and self._tags_unchanged(
                                known[gid], tags):
                            continue
                        self._set_tags_locked(conn, gid, tags)
                        known[gid] = _normalize_tags(tags)
                        changed += 1
                    conn.commit()
            except Exception:
                conn.rollback()
                raise
        return changed

    def update_entry_with_tags(self, gid, fields, tags):
        """Non-tag columns + tags in ONE transaction.

        The existing-entry publish path did update_fields() then
        set_tags(): two commits, and a failure between them left
        new columns pointing at old tags."""
        cols = [c for c in ENTRY_FIELDS if c in fields and c != "id"]
        with self._lock:
            conn = self._connect()
            try:
                if cols:
                    vals = [json.dumps(fields[c])
                            if c == "sources" and fields[c] is not None
                            else fields[c] for c in cols]
                    conn.execute(
                        f"UPDATE gallery SET {', '.join(f'{c} = ?' for c in cols)} WHERE id = ?",
                        vals + [gid])
                known = self._tags_for_ids(conn, [gid])
                self._set_tags_if_changed_locked(conn, gid, tags, known)
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def publish_download(self, record, history_entry=None):
        """Gallery row + its tags + the image-history row, one
        transaction.

        Publishing a download used to commit the history row and
        the gallery row separately (two commits, and a crash or
        failure between them left one without the other). Either
        both land or neither does; the downloaded file itself is
        never touched here, so a rolled-back publish loses only
        index rows a rescan re-adds from the file's embedded
        tags. Returns the history row id (or None)."""
        with self._lock:
            conn = self._connect()
            gid = str(record.get("id") or record.get("filepath")
                      or record.get("filename") or "")
            is_new = bool(gid) and conn.execute(
                "SELECT 1 FROM gallery WHERE id = ?",
                (gid,)).fetchone() is None
            try:
                self._insert_entry_locked(conn, record)
                history_id = None
                if history_entry is not None:
                    cur = conn.execute(
                        """INSERT INTO image_history
                           (site, filename, filepath, tags, downloaded_at)
                           VALUES (?,?,?,?,?)""",
                        (history_entry.get("site"),
                         history_entry.get("filename"),
                         history_entry.get("filepath"),
                         json.dumps(history_entry.get("tags") or {}),
                         history_entry.get("downloaded_at")))
                    history_id = cur.lastrowid
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            if is_new:
                self._recent_insert_ids.add(gid)
            return history_id

    def set_favourite(self, ids, value):
        if isinstance(ids, str):
            ids = [ids]
        ids = list(ids)
        if not ids:
            return 0
        with self._lock, self._txn_locked() as conn:
            marks = ",".join("?" * len(ids))
            cur = conn.execute(
                f"UPDATE gallery SET favourite = ? WHERE id IN ({marks})",
                [1 if value else 0] + ids)
            return cur.rowcount

    def delete(self, gid):
        with self._lock, self._txn_locked() as conn:
            conn.execute("DELETE FROM gallery_tags WHERE gallery_id = ?", (gid,))
            conn.execute("DELETE FROM gallery WHERE id = ?", (gid,))
            self._recent_insert_ids.discard(gid)

    def delete_by_filename(self, filename):
        with self._lock, self._txn_locked() as conn:
            gids = [r["id"] for r in conn.execute(
                "SELECT id FROM gallery WHERE filename = ?", (filename,))]
            for gid in gids:
                conn.execute("DELETE FROM gallery_tags WHERE gallery_id = ?", (gid,))
                conn.execute("DELETE FROM gallery WHERE id = ?", (gid,))
                self._recent_insert_ids.discard(gid)
            return bool(gids)

    def replace_all(self, entries):
        """Wholesale rewrite (offline scripts). Writes tags from real data."""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN")
                conn.execute("DELETE FROM gallery_tags")
                conn.execute("DELETE FROM gallery")
                for e in entries:
                    self._insert_entry_locked(conn, e)
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            self._recent_insert_ids.clear()

    # --- image history -------------------------------------------------------

    def history_all(self):
        with self._lock:
            conn = self._connect()
            out = []
            for row in conn.execute(
                    "SELECT seq AS history_id, site, filename, filepath, tags, downloaded_at "
                    "FROM image_history ORDER BY seq DESC"):
                d = dict(row)
                try:
                    d["tags"] = json.loads(d.get("tags") or "{}")
                except Exception:
                    d["tags"] = {}
                out.append(d)
            return out

    def history_page(self, limit: int, offset: int, terms=None,
                     from_ts=None, to_ts=None) -> tuple:
        """Paged read for the History tab (newest first).

        terms: every term must appear in the same haystack the frontend
        matched client-side (site + filepath + all tag values, lowercased,
        underscores as spaces). from_ts/to_ts bound downloaded_at (seconds).
        Returns (rows, total_matched) — total covers the whole filter so the
        client knows when to stop paging.
        """
        terms = [t for t in (terms or []) if t]
        with self._reader() as conn:
            if not terms and from_ts is None and to_ts is None:
                # fast path: one indexed page straight from SQL — the full
                # scan below re-parses every row's tags JSON per page view
                rows = [dict(r) for r in conn.execute(
                    "SELECT seq AS history_id, site, filename, filepath, tags, downloaded_at "
                    "FROM image_history ORDER BY seq DESC LIMIT ? OFFSET ?",
                    (limit, offset))]
                total = conn.execute("SELECT COUNT(*) FROM image_history").fetchone()[0]
                for d in rows:
                    try:
                        d["tags"] = json.loads(d.get("tags") or "{}")
                    except Exception:
                        d["tags"] = {}
                return rows, total
            # SQL prefilter: push term/date matching into SQLite so only
            # candidate rows get their tags JSON decoded in Python below
            # (the exact haystack check still decides). The prefilter is a
            # superset of the exact match: each term tries its space and
            # underscore spellings (stored tags keep underscores, the
            # haystack swaps them for spaces) and, for '<', the u003c escape
            # spelling some sites store verbatim. Non-ASCII terms skip the
            # SQL filter entirely — SQLite LOWER() is ASCII-only while the
            # haystack lowercases fully, so they fall back to the full scan.
            where, params = [], []
            if from_ts is not None:
                where.append("COALESCE(downloaded_at, 0) >= ?")
                params.append(from_ts)
            if to_ts is not None:
                where.append("COALESCE(downloaded_at, 0) <= ?")
                params.append(to_ts)
            for term in terms:
                low = str(term).lower()
                if not low.isascii():
                    continue
                variants = []
                for base in (low, low.replace(" ", "_")):
                    # '<' may be stored verbatim (a.png), as \u003c text, or
                    # JSON-doubled as \\u003c in the tags column — try each
                    # spelling; the exact pass below decides.
                    for v in (base,
                              base.replace("<", "u003c"),
                              base.replace("<", "\\u003c"),
                              base.replace("<", "\\\\u003c")):
                        if v not in variants:
                            variants.append(v)
                ors = []
                for v in variants:
                    pat = "%" + v.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                    for col in ("site", "filepath", "filename", "tags"):
                        ors.append(f"lower({col}) LIKE ? ESCAPE '\\'")
                        params.append(pat)
                if ors:
                    where.append("(" + " OR ".join(ors) + ")")
            sql = ("SELECT seq AS history_id, site, filename, filepath, tags, downloaded_at "
                   "FROM image_history")
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY seq DESC"
            rows = []
            for row in conn.execute(sql, params):
                d = dict(row)
                try:
                    d["tags"] = json.loads(d.get("tags") or "{}")
                except Exception:
                    d["tags"] = {}
                rows.append(d)
        if terms or from_ts or to_ts:
            # tags can be stored with \\uXXXX escapes (e.g. >_\\u003c for >_<)
            # — decode them so a user's search of the DISPLAYED tag matches
            _uni_esc = re.compile(r"\\[uU]([0-9a-fA-F]{4})")

            def _hay(d):
                tag_vals = []
                raw_tags = d.get("tags") or {}
                if isinstance(raw_tags, dict):
                    for v in raw_tags.values():
                        if isinstance(v, list):
                            tag_vals.extend(str(t) for t in v)
                elif isinstance(raw_tags, list):
                    tag_vals.extend(str(t) for t in raw_tags)
                return _uni_esc.sub(lambda m: chr(int(m.group(1), 16)),
                                    (d.get("site") or "") + " "
                                    + (d.get("filepath") or d.get("filename") or "") + " "
                                    + " ".join(tag_vals)).lower().replace("_", " ")

            def _ok(d):
                t = d.get("downloaded_at") or 0
                if from_ts is not None and t < from_ts:
                    return False
                if to_ts is not None and t > to_ts:
                    return False
                hay = _hay(d)
                return all(term in hay for term in terms)
            rows = [d for d in rows if _ok(d)]
        return rows[offset:offset + limit], len(rows)

    def history_get(self, filename, filepath=None):
        """One row by identity — exact filepath first, else newest filename
        match. The viewer's tag box calls this per opened image instead of
        paging/refetching the whole history."""
        with self._lock:
            conn = self._connect()
            sel = ("SELECT seq AS history_id, site, filename, filepath, tags, downloaded_at "
                   "FROM image_history ")
            row = None
            if filepath:
                row = conn.execute(sel + "WHERE filepath = ? ORDER BY seq DESC LIMIT 1",
                                   (filepath,)).fetchone()
            if row is None and filename:
                row = conn.execute(sel + "WHERE filename = ? ORDER BY seq DESC LIMIT 1",
                                   (filename,)).fetchone()
            if row is None:
                return None
            d = dict(row)
            try:
                d["tags"] = json.loads(d.get("tags") or "{}")
            except Exception:
                d["tags"] = {}
            return d

    def history_insert(self, entry):
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """INSERT INTO image_history
                       (site, filename, filepath, tags, downloaded_at)
                       VALUES (?,?,?,?,?)""",
                    (entry.get("site"), entry.get("filename"), entry.get("filepath"),
                     json.dumps(entry.get("tags") or {}), entry.get("downloaded_at")))
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            return cur.lastrowid

    def history_delete(self, filename):
        """Legacy basename delete; callers should prefer ID/path methods."""
        with self._lock, self._txn_locked() as conn:
            cur = conn.execute("DELETE FROM image_history WHERE filename = ?", (filename,))
            return cur.rowcount

    def history_delete_by_id(self, history_id):
        with self._lock, self._txn_locked() as conn:
            cur = conn.execute("DELETE FROM image_history WHERE seq = ?", (int(history_id),))
            return cur.rowcount

    def history_count_by_filename(self, filename):
        with self._reader() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM image_history WHERE filename = ?", (filename,)
            ).fetchone()[0]

    def history_delete_by_filepath(self, filepath):
        """Delete only history rows for this exact stored filepath."""
        path = str(filepath or "")
        if not path:
            return 0
        normalized = path.replace("\\", "/")
        with self._lock, self._txn_locked() as conn:
            cur = conn.execute(
                "DELETE FROM image_history WHERE filepath = ? "
                "OR REPLACE(filepath, '\\', '/') = ?",
                (path, normalized),
            )
            return cur.rowcount

    def history_delete_by_site_filepath(self, site, filepath):
        path = str(filepath or "")
        if not path:
            return 0
        normalized = path.replace("\\", "/")
        with self._lock, self._txn_locked() as conn:
            cur = conn.execute(
                "DELETE FROM image_history WHERE site = ? AND (filepath = ? "
                "OR REPLACE(filepath, '\\', '/') = ?)",
                (site, path, normalized),
            )
            return cur.rowcount

    def history_clear(self):
        with self._lock, self._txn_locked() as conn:
            conn.execute("DELETE FROM image_history")

    def history_replace(self, entries):
        """Rewrite every history row, preserving the caller's list order.

        seq is assigned backwards so `ORDER BY seq DESC` reads back exactly
        what was passed: load(save(x)) == x, and a category heal cannot
        reorder someone's history.
        """
        with self._lock:
            conn = self._connect()
            n = len(entries)
            try:
                conn.execute("BEGIN")
                conn.execute("DELETE FROM image_history")
                conn.executemany(
                    """INSERT INTO image_history
                       (seq, site, filename, filepath, tags, downloaded_at)
                       VALUES (?,?,?,?,?,?)""",
                    [(n - i, e.get("site"), e.get("filename"), e.get("filepath"),
                      json.dumps(e.get("tags") or {}), e.get("downloaded_at"))
                     for i, e in enumerate(entries)])
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def close(self):
        with self._lock:
            self._closed = True
            if self._conn is not None:
                try:
                    self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                except sqlite3.Error:
                    pass
                self._conn.close()
                self._conn = None

    def checkpoint(self):
        """Fold the WAL back into the main DB. Called after big writes so a
        crash never has to replay a weeks-old log."""
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                except sqlite3.Error:
                    pass


class HistoryJournal:
    """Append-only journal for a download-history name set.

    save_history used to rewrite the whole download_history.json (load +
    union + sorted dump of every name) every 10 downloads — O(history)
    per batch, forever. Names now append to `<base>.journal` (one JSON
    string per line, O(batch)); load() unions the compacted base file
    with the journal, and compact() folds the journal back into the base
    once it grows past a threshold.

    Durability, stated plainly: appends are flushed to the OS but not
    fsynced (per-file fsync measured 32x the small-file cost). A process
    crash loses at most the caller's un-appended batch (<=10 names with
    the current batching); a power loss may additionally lose the
    journal tail the OS had not written. Either way only history names
    are lost — downloaded files are never touched, and the dedup store
    / rescan still see them; worst case a name is re-checked (and
    hash-skipped) on a later run. A truncated final line (crash
    mid-append) is ignored on load; compaction writes the base first
    and clears the journal second, so a crash between the two only
    duplicates names in the union, which a set absorbs."""

    _lock = threading.Lock()

    def __init__(self, base_path):
        self.base_path = str(base_path)
        self.journal_path = self.base_path + ".journal"

    def load(self):
        """Base names union journal names; corrupt/truncated lines skipped."""
        with self._lock:
            return self._load_locked()

    def _load_locked(self):
        names = set()
        try:
            with open(self.base_path, "r", encoding="utf-8") as f:
                names.update(str(n) for n in json.load(f))
        except Exception:
            pass
        try:
            with open(self.journal_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        name = json.loads(line)
                    except Exception:
                        continue  # truncated tail from a crash mid-append
                    if isinstance(name, str):
                        names.add(name)
        except OSError:
            pass
        return names

    def append(self, names):
        """Append names not already journaled by this call. O(len(names)).

        Callers pass only newly-seen names (their in-memory set is the
        dedup); duplicates across calls are harmless — load() unions
        into a set and compaction rewrites it sorted. Returns lines
        written."""
        lines = [json.dumps(str(n)) for n in dict.fromkeys(names) if n]
        if not lines:
            return 0
        with self._lock:
            parent = os.path.dirname(os.path.abspath(self.journal_path))
            os.makedirs(parent, exist_ok=True)
            with open(self.journal_path, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
                f.flush()
        return len(lines)

    def journal_bytes(self):
        try:
            return os.path.getsize(self.journal_path)
        except OSError:
            return 0

    def compact(self, extra_names=()):
        """Fold journal (+ any caller-held names) into the base file.

        Base is replaced atomically first, journal cleared second — see
        the class docstring for why that order is crash-safe. Returns
        the total name count now in the base."""
        with self._lock:
            # load + rewrite + clear under one lock hold: an append
            # landing between the load and the journal removal would
            # otherwise be deleted without ever reaching the base
            names = self._load_locked()
            names.update(str(n) for n in extra_names if n)
            parent = os.path.dirname(os.path.abspath(self.base_path))
            os.makedirs(parent, exist_ok=True)
            tmp = f"{self.base_path}.{os.getpid()}.{threading.get_ident()}.tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(sorted(names), f)
                os.replace(tmp, self.base_path)
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            try:
                os.remove(self.journal_path)
            except OSError:
                pass
        return len(names)

    def maybe_compact(self, threshold_bytes=1 << 20, extra_names=()):
        """Compact once the journal passes `threshold_bytes` (default
        1MiB, ~tens of thousands of names). Returns True if it ran."""
        if self.journal_bytes() < threshold_bytes:
            return False
        self.compact(extra_names)
        return True



_store = None
_store_lock = threading.Lock()


def get_store():
    """Process-wide store singleton (one connection, shared across threads)."""
    global _store
    with _store_lock:
        if _store is None:
            _store = GalleryStore()
        return _store


def close_store():
    """Close the live singleton, folding its WAL back into the main DB."""
    global _store
    with _store_lock:
        if _store is not None:
            _store.close()
            _store = None


atexit.register(close_store)


def use_store_path(db_path=None):
    """Repoint the singleton at `db_path` (None = back to the default).

    Only for tests: it closes the live connection, so the next get_store()
    migrates from `db_path`'s sibling gallery.json if one is there.
    """
    global _store
    with _store_lock:
        if _store is not None:
            _store.close()
        _store = None
        if db_path is None:
            return None
        _store = GalleryStore(db_path=db_path,
                              gallery_json=os.path.join(os.path.dirname(db_path),
                                                        "gallery.json"))
        return _store
