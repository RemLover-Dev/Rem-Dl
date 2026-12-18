# Data Model: Rust + Slint Native Port

**Feature**: 001-rust-slint-port | **Date**: 2026-11-21

The Rust app is byte-compatible with the Python app's SQLite files. Column names, types, indexes,
triggers, and pragmas below are taken from `core/gallery_store.py` and `core/dedup_store.py` and
MUST NOT change. New columns are forbidden in this release; if a field is missing, it is derived
in memory.

## Entities

### Source Site

- **Fields**: `id` (stable slug), `display_name`, `kind` (booru / gallery / API / social),
  `base_url`, `requires_auth`, `rate_limit` (requests per window), `pagination` style.
- **Relationships**: One site has many Search Queries and Image Assets.
- **Validation**: `id` must match the Python worker's `site` string exactly, because it is stored
  in `gallery.site`, `image_hashes.site`, and `source_hashes.site`.
- **Known ids**: `rule34`, `safebooru`, `gelbooru`, `gsbooru`, `zerochan`, `nekos_best`,
  `nekos_life`, `yande`, `konachan`, `danbooru`, `sankaku`, `eshuushuu`, `nekosapi`, `nekosia`,
  `anime_dl`, `pixiv`, `pinterest`, `x_twitter`.

### Search Query

- **Fields**: `site`, `tags` (list), `exclude_tags` (list), `rating` (optional), `page`,
  `page_size`, `sort`.
- **Relationships**: Belongs to a Source Site; produces Image Assets; recorded as a History Entry.
- **Validation**: Tags are normalized with the same rules as `extract_site_tags`; empty searches
  are rejected before a request is made.

### Image Asset

- **Fields**: `id` (content identity), `site`, `post_id`, `source_url`, `filename`, `filepath`,
  `width`, `height`, `format`, `bytes`, `phash`, `dhash`, `ahash`, `whash`, `color_hist`,
  `grid_hists`, `tags` (bucketed), `downloaded_at`.
- **Relationships**: Belongs to a Source Site; has many Tags; may belong to one Duplicate Group;
  has one or more History Entries.
- **Validation**: `filename` and `filepath` MUST be produced by the ported sanitizers
  (`sanitize_filename`, `sanitize_path_component`, `folder_component`) and MUST stay inside the
  configured library root. A missing or zero-byte file is never published as complete.

### Tag

- **Fields**: `tag`, `normalized`, `bucket` (`general`, `artist`, `character`, `copyright`,
  `metadata`, `exclude`).
- **Relationships**: Many-to-many with Image Assets through `gallery_tags`.
- **Validation**: One image carries each tag once per bucket; `normalized` is
  `LOWER(REPLACE(tag, '_', ' '))` exactly as the SQLite trigger computes it.

### Download Job

- **Fields**: `id`, `site`, `source_url`, `target_path`, `state`, `bytes_done`, `bytes_total`,
  `attempts`, `error`, `created_at`.
- **States**: `queued -> active -> (completed | failed | cancelled | deduplicated)`. `active` may
  return to `queued` on retry; `failed` is terminal only after the retry budget is spent.
- **Transitions**:
  - `queued -> active` when a worker slot opens.
  - `active -> completed` only after the file is fsynced and the dedup/JXL publish gate opens.
  - `active -> deduplicated` when a duplicate is detected; the surviving copy is chosen by the
    keep-larger rule and tags are merged before the other file is removed.
  - `active -> cancelled` on user cancel or app close; partial files are removed or kept as
    resumable `.part` files per the existing policy.
- **Validation**: Resume MUST verify the partial file against the recorded length/etag; a mismatch
  restarts from zero. No job may leave a truncated file with a final name.

### Duplicate Group

- **Fields**: `survivor` (Image Asset), `members` (Image Assets), `reason`
  (`perceptual_hash` | `source_hash`), `merged_tags`.
- **Relationships**: Groups Image Assets; represented by `image_hashes` and `source_hashes`.
- **Validation**: Keep the larger content (`content_w * content_h`, then bytes); merge both tag
  sets before deleting the loser; never delete the survivor.

### History Entry

- **Fields**: `seq`, `site`, `filename`, `filepath`, `tags` (JSON), `downloaded_at`.
- **Relationships**: References an Image Asset by `filename`/`filepath`.
- **Validation**: Append-only; deletions in the gallery do not renumber `seq`.

### Settings

- **Fields**: library roots, download concurrency, per-site concurrency, auto-JXL, JXL
  lossless/effort, dedup on/off, theme, viewer zoom behavior, proxy, notification preferences.
- **Validation**: Read from the existing settings source; unknown keys are preserved on write.

## Byte-Compatible SQLite Schema

### `gallery.db`

```sql
CREATE TABLE gallery (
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
);

CREATE TABLE gallery_tags (
  gallery_id TEXT NOT NULL,
  bucket TEXT NOT NULL,
  tag TEXT NOT NULL,
  PRIMARY KEY (gallery_id, bucket, tag)
) WITHOUT ROWID;

CREATE TABLE gallery_tag_terms (
  tag TEXT PRIMARY KEY,
  normalized TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE gallery_search_state (version INTEGER PRIMARY KEY);

CREATE TABLE image_history (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  site TEXT,
  filename TEXT,
  filepath TEXT,
  tags TEXT,
  downloaded_at REAL
);
```

Indexes: `idx_gallery_dims`, `idx_gallery_filename`, `idx_gallery_filepath`, `idx_gallery_ts`,
`idx_gallery_site`, `idx_gt_tag`, `idx_tag_terms_normalized`, `idx_hist_filename`,
`idx_hist_filepath`.

Trigger: `gallery_terms_insert` inserts `(NEW.tag, LOWER(REPLACE(NEW.tag, '_', ' ')))` into
`gallery_tag_terms` after every `gallery_tags` insert.

Pragmas: `journal_mode=WAL`, `synchronous=NORMAL`.

### `dedup.sqlite3`

```sql
CREATE TABLE image_hashes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  filepath TEXT NOT NULL,
  site TEXT,
  post_id TEXT,
  phash TEXT NOT NULL,
  dhash TEXT NOT NULL,
  ahash TEXT NOT NULL,
  whash TEXT NOT NULL,
  color_hist TEXT NOT NULL,
  grid_hists TEXT NOT NULL,
  added_at REAL NOT NULL,
  sig_ver INTEGER NOT NULL DEFAULT 1,
  content_w INTEGER NOT NULL DEFAULT 0,
  content_h INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE source_hashes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  image_id INTEGER NOT NULL,
  site TEXT,
  algo TEXT NOT NULL DEFAULT 'md5',
  hash TEXT NOT NULL,
  added_at REAL NOT NULL
);
```

Indexes: `idx_site`, `idx_image_hashes_filepath`, `idx_source_hashes_hash`, and the unique
`uq_source_hashes(image_id, site, algo, hash)`.

Pragmas: `journal_mode=WAL`, `synchronous=NORMAL`; batched commits (every 32 writes) with a flush
on close.

## Derived / In-Memory Models

- **GalleryPage**: a window of `gallery` rows plus their tags, with total count and filter state.
- **ViewerImage**: decoded RGBA pixels, source dimensions, display dimensions, zoom, and the
  cached Lanczos output keyed by `(source_path, mtime, display_w, display_h)`.
- **SourceListing**: page of `Image Asset` candidates with next-page cursor and rate-limit state.
