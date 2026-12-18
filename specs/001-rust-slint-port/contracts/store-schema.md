# Contract: Store Schema

**Feature**: 001-rust-slint-port | **Date**: 2026-11-21

`rems-store` MUST read and write the existing SQLite files without any schema change.

## Invariants

- `gallery.db` tables, columns, indexes, trigger, and `WITHOUT ROWID` clauses match
  [data-model.md](../data-model.md) exactly.
- `dedup.sqlite3` tables, columns, and indexes match [data-model.md](../data-model.md) exactly.
- Connections set `journal_mode=WAL` and `synchronous=NORMAL`.
- `image_hashes` writes are batched (commit every 32) and flushed on close.
- Writes are serialized per database; reads may use a separate connection.
- No `ALTER TABLE`, `DROP`, or migration runs against an existing file.
- A missing or unreadable database is reported as `StoreError::Unavailable`; the app offers to
  create a new one only with explicit user confirmation.

## API Surface

```rust
pub trait GalleryStore {
    fn page(&self, filter: &GalleryFilter, offset: u32, limit: u32)
        -> Result<GalleryPage, StoreError>;
    fn insert(&self, entry: &NewImage) -> Result<(), StoreError>;
    fn delete(&self, ids: &[String]) -> Result<(), StoreError>;
    fn history_page(&self, filter: &HistoryFilter, offset: u32, limit: u32)
        -> Result<HistoryPage, StoreError>;
}

pub trait DedupStore {
    fn find_duplicate(&self, signature: &Signature, source: &SourceHash)
        -> Result<Option<DedupMatch>, StoreError>;
    fn record(&self, asset: &HashedAsset) -> Result<(), StoreError>;
    fn remove_by_path(&self, path: &Path) -> Result<(), StoreError>;
}
```

## Test Obligations

- Open a copy of a real `gallery.db` and `dedup.sqlite3`; assert every table/index exists.
- Insert, search, and delete a row; reopen with the Python app's read path and confirm visibility.
- Write a duplicate pair and assert the larger survivor and merged tags.
- Interrupt a batch (drop without `close`) and assert at most 32 rows are lost and a rescan
  backfills them.
- Assert no schema version or `PRAGMA user_version` change.
