"""Race fixes for the DB lane: gallery/dedup stores, library features,
learned tags. Each test pins one interleaving deterministically
(barrier, trigger, or a patched hashing step that lands the concurrent
write exactly where the race window was)."""
import os
import sqlite3
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from PIL import Image

from core import dedup_store, library_features
from core.database import DatabaseManager
from core import database as database_mod
from core.dedup_store import DedupStore, PureHash, Signature
from core.gallery_store import GalleryStore


def _sig(seed=1):
    return Signature(
        phash=PureHash(seed), dhash=PureHash(seed + 1),
        ahash=PureHash(seed + 2), whash=PureHash(seed + 3),
        color_hist=[0.0] * 72, grid_hists=[[0.0] * 72] * 16,
        content_w=10, content_h=10)


def _png(path, color=(200, 30, 30), size=(24, 24)):
    Image.new("RGB", size, color).save(path)
    return str(path)


@pytest.fixture
def gallery(tmp_path):
    store = GalleryStore(db_path=str(tmp_path / "gallery.db"))
    yield store
    store.close()


@pytest.fixture
def dedup(tmp_path):
    store = DedupStore(db_path=str(tmp_path / "dedup.sqlite3"))
    yield store
    store.close()


# --- gallery: snapshot save vs concurrent insert / dims ---------------------

def test_save_entries_does_not_prune_concurrent_insert(gallery):
    gallery.insert_entry({"id": "a", "filename": "a.png",
                          "filepath": "x/a.png", "tags": ["one"]})
    snapshot = gallery.lightweight_entries()  # rescan snapshot taken here
    # a download lands after the snapshot, before the save
    gallery.insert_entry({"id": "b", "filename": "b.png",
                          "filepath": "x/b.png", "tags": ["two"]})
    gallery.save_entries(snapshot)
    assert gallery.get_entry("b") is not None
    assert gallery.get_tags("b")["tag"] == ["two"]
    # grace is one save: a later snapshot still omitting b prunes it
    gallery.save_entries(snapshot)
    assert gallery.get_entry("b") is None


def test_stale_snapshot_does_not_null_backfilled_dims(gallery):
    gallery.insert_entry({"id": "a", "filename": "a.png",
                          "filepath": "x/a.png", "tags": []})
    gallery.set_dims_bulk([(640, 480, "a")])
    stale = gallery.lightweight_entries()
    stale[0].pop("width")
    stale[0].pop("height")
    gallery.save_entries(stale)
    entry = gallery.get_entry("a")
    assert (entry["width"], entry["height"]) == (640, 480)


def test_set_dims_bulk_does_not_overwrite_known_dims(gallery):
    gallery.insert_entry({"id": "a", "filename": "a.png",
                          "filepath": "x/a.png", "width": 100,
                          "height": 50, "tags": []})
    # stale backfill batch probed before the dims were stored
    gallery.set_dims_bulk([(-1, -1, "a")])
    entry = gallery.get_entry("a")
    assert (entry["width"], entry["height"]) == (100, 50)


def test_all_entries_with_tags_waits_for_writer_lock(gallery):
    gallery.insert_entry({"id": "a", "filename": "a.png",
                          "filepath": "x/a.png", "tags": ["one"]})
    done = threading.Event()
    result = {}

    def read():
        result["rows"] = gallery.all_entries_with_tags()
        done.set()

    with gallery._lock:  # a writer mid-transaction holds this
        t = threading.Thread(target=read)
        t.start()
        assert not done.wait(0.3), "reader saw the shared connection unlocked"
    t.join(5)
    assert done.is_set()
    assert result["rows"][0]["tags"]["tag"] == ["one"]


def test_failed_delete_rolls_back_instead_of_riding_next_commit(gallery):
    gallery.insert_entry({"id": "a", "filename": "a.png",
                          "filepath": "x/a.png", "tags": ["one"]})
    conn = sqlite3.connect(gallery.db_path)
    conn.execute(
        "CREATE TRIGGER boom BEFORE DELETE ON gallery "
        "BEGIN SELECT RAISE(ABORT, 'boom'); END")
    conn.commit()
    conn.close()
    with pytest.raises(sqlite3.Error):
        gallery.delete("a")
    # an unrelated commit must not flush the half-done delete
    gallery.insert_entry({"id": "b", "filename": "b.png",
                          "filepath": "x/b.png", "tags": []})
    assert gallery.get_entry("a") is not None
    assert gallery.get_tags("a")["tag"] == ["one"]


def test_failed_history_delete_rolls_back(gallery):
    gallery.history_insert({"site": "s", "filename": "a.png",
                            "filepath": "x/a.png", "tags": {}})
    conn = sqlite3.connect(gallery.db_path)
    conn.execute(
        "CREATE TRIGGER boom BEFORE DELETE ON image_history "
        "BEGIN SELECT RAISE(ABORT, 'boom'); END")
    conn.commit()
    conn.close()
    with pytest.raises(sqlite3.Error):
        gallery.history_delete("a.png")
    gallery.insert_entry({"id": "b", "filename": "b.png",
                          "filepath": "x/b.png", "tags": []})
    assert len(gallery.history_all()) == 1


def test_closed_gallery_store_stays_closed(gallery, tmp_path):
    from core import gallery_store
    gallery.insert_entry({"id": "a", "filename": "a.png",
                          "filepath": "x/a.png", "tags": []})
    gallery.close()
    with pytest.raises(RuntimeError):
        gallery.count()
    with pytest.raises(RuntimeError):
        gallery.all_entries_with_tags()
    # singleton close/recreate: old reference must not resurrect
    gallery_store.use_store_path(str(tmp_path / "single.db"))
    try:
        old = gallery_store.get_store()
        old.insert_entry({"id": "x", "filename": "x.png",
                          "filepath": "x/x.png", "tags": []})
        gallery_store.close_store()
        new = gallery_store.use_store_path(str(tmp_path / "single.db"))
        assert new is not old
        with pytest.raises(RuntimeError):
            old.count()
        assert new.count() == 1
    finally:
        gallery_store.use_store_path(None)


# --- dedup: rollback/index divergence ---------------------------------------

def test_rollback_resyncs_index_with_db(dedup):
    dedup.add("/x/a.png", _sig(1))
    dedup.add("/x/b.png", _sig(1000))
    assert sorted(dedup._phash_index) == [1, 2]  # indexed, uncommitted
    with dedup._lock:
        dedup._rollback_locked()  # unrelated writer's rollback
    assert dedup.count() == 0
    assert dedup._phash_index == {}
    assert dedup._phash_buckets == {}


def test_failed_writer_preserves_pending_batched_adds(dedup, tmp_path):
    img = _png(tmp_path / "a.png")
    row_id = dedup.add(img, _sig(1), source_md5="a" * 32)
    with dedup._lock:
        dedup._commit_locked()
    conn = sqlite3.connect(dedup.db_path)
    conn.execute(
        "CREATE TRIGGER boom BEFORE DELETE ON source_hashes "
        "BEGIN SELECT RAISE(ABORT, 'boom'); END")
    conn.commit()
    conn.close()
    pending_id = dedup.add("/x/pending.png", _sig(5000))  # batched, uncommitted
    dedup.remove_by_filepath(img)  # fails partway; must not eat the pending add
    assert dedup.count() == 2
    assert pending_id in dedup._phash_index
    assert row_id in dedup._phash_index


def test_failed_prune_is_not_flushed_by_next_commit(dedup, tmp_path):
    img = _png(tmp_path / "a.png")
    row_id = dedup.add(img, _sig(1), source_md5="b" * 32)
    with dedup._lock:
        dedup._commit_locked()
    conn = sqlite3.connect(dedup.db_path)
    conn.execute(
        "CREATE TRIGGER boom BEFORE DELETE ON source_hashes "
        "BEGIN SELECT RAISE(ABORT, 'boom'); END")
    conn.commit()
    conn.close()
    dedup._prune_ids([row_id])  # partial prune must roll back
    dedup.add("/x/other.png", _sig(9000))
    with dedup._lock:
        dedup._commit_locked()  # the unrelated commit
    assert dedup.count() == 2
    assert row_id in dedup._phash_index


def test_clear_failure_rolls_back(dedup):
    dedup.add("/x/a.png", _sig(1), source_md5="c" * 32)
    with dedup._lock:
        dedup._commit_locked()
    conn = sqlite3.connect(dedup.db_path)
    conn.execute(
        "CREATE TRIGGER boom BEFORE DELETE ON source_hashes "
        "BEGIN SELECT RAISE(ABORT, 'boom'); END")
    conn.commit()
    conn.close()
    with pytest.raises(sqlite3.Error):
        dedup.clear()
    assert dedup.count() == 1
    assert sorted(dedup._phash_index) == [1]


# --- dedup: claims -----------------------------------------------------------

def test_double_claim_same_path_late_release_keeps_new_owner(dedup):
    md5 = "d" * 32
    first = dedup.claim_source_md5(md5, "/x/a.png")
    second = dedup.claim_source_md5(md5, "/x/a.png")  # re-queued download
    assert first[0] and second[0]
    assert first.token != second.token
    dedup.release_source_md5("/x/a.png", token=first.token)  # late release
    ok, _ = dedup.claim_source_md5(md5, "/x/other.png")
    assert ok is False, "new owner's claim was dropped by the old owner"
    dedup.release_source_md5("/x/a.png", token=first.token)  # stale: no-op
    ok, _ = dedup.claim_source_md5(md5, "/x/other.png")
    assert ok is False
    dedup.release_source_md5("/x/a.png", token=second.token)
    ok, _ = dedup.claim_source_md5(md5, "/x/other.png")
    assert ok is True


def test_tokenless_release_is_refcounted(dedup):
    md5 = "e" * 32
    assert dedup.claim_source_md5(md5, "/x/a.png")[0]
    assert dedup.claim_source_md5(md5, "/x/a.png")[0]
    dedup.release_source_md5("/x/a.png")
    assert dedup.claim_source_md5(md5, "/x/other.png")[0] is False
    dedup.release_source_md5("/x/a.png")
    dedup.release_source_md5("/x/a.png")  # idempotent
    assert dedup.claim_source_md5(md5, "/x/other.png")[0] is True


# --- dedup: ABA / duplicate backfills ---------------------------------------

def test_add_missing_does_not_duplicate_concurrent_insert(dedup, tmp_path,
                                                         monkeypatch):
    img = _png(tmp_path / "a.png")
    real_iter = dedup_store.iter_signatures

    def racing_iter(paths, workers=None, executor=None, thumb_hook=None):
        # concurrent download records the path while add_missing hashes
        dedup.add(img, _sig(42), site="live")
        yield from real_iter(paths, workers, executor)

    monkeypatch.setattr(dedup_store, "iter_signatures", racing_iter)
    assert dedup.add_missing([(img, "scan")]) == 0
    assert dedup.count() == 1


def test_backfill_source_hashes_skips_replaced_file(dedup, tmp_path,
                                                    monkeypatch):
    img = _png(tmp_path / "a.png")
    dedup.add(img, _sig(1))
    with dedup._lock:
        dedup._commit_locked()
    old_hashes = dedup_store.hash_file(img)

    def racing_parallel(func, items, workers, kind):
        _png(tmp_path / "a.png", color=(10, 200, 10), size=(40, 40))
        yield img, old_hashes, None

    monkeypatch.setattr(dedup_store, "_ordered_parallel", racing_parallel)
    assert dedup.backfill_source_hashes() == 0
    with dedup._lock:
        n = dedup._conn.execute(
            "SELECT COUNT(*) FROM source_hashes").fetchone()[0]
    assert n == 0


def test_rehash_skips_replaced_file(dedup, tmp_path, monkeypatch):
    img = _png(tmp_path / "a.png")
    row_id = dedup.add(img, _sig(1))
    with dedup._lock:
        dedup._conn.execute(
            "UPDATE image_hashes SET sig_ver = 1 WHERE id = ?", (row_id,))
        dedup._commit_locked()

    def racing_iter(paths, workers=None, executor=None):
        _png(tmp_path / "a.png", color=(10, 10, 200), size=(40, 40))
        yield img, _sig(777), None

    monkeypatch.setattr(dedup_store, "iter_signatures", racing_iter)
    assert dedup.rehash_outdated() == 0
    with dedup._lock:
        ver = dedup._conn.execute(
            "SELECT sig_ver FROM image_hashes WHERE id = ?",
            (row_id,)).fetchone()[0]
    assert ver == 1


def test_stale_prune_does_not_delete_repointed_live_row(dedup, tmp_path):
    gone = str(tmp_path / "gone.png")
    live = _png(tmp_path / "live.png")
    row_id = dedup.add(gone, _sig(1), source_md5="f" * 32)
    with dedup._lock:
        dedup._commit_locked()
    # judged stale for `gone`, but relocated to a live file before pruning
    dedup.relocate_filepath(gone, live)
    dedup._prune_ids([row_id], expected={row_id: gone})
    assert dedup.count() == 1
    # and a file that came back at the same path is not pruned either
    dedup.relocate_filepath(live, gone)
    _png(tmp_path / "gone.png")
    dedup._prune_ids([row_id], expected={row_id: gone})
    assert dedup.count() == 1


def test_closed_dedup_store_raises_not_not_duplicate(dedup, tmp_path):
    img = _png(tmp_path / "a.png")
    dedup.close()
    with pytest.raises(RuntimeError):
        dedup.check_and_add(img)
    with pytest.raises(RuntimeError):
        dedup.check_and_add_many([img])
    with pytest.raises(RuntimeError):
        dedup.add(img, _sig(1))
    with pytest.raises(RuntimeError):
        dedup.claim_source_md5("a" * 32, img)
    dedup.close()  # idempotent


# --- library features --------------------------------------------------------

def test_library_features_failed_save_keeps_memory_on_disk_state(
        tmp_path, monkeypatch):
    path = str(tmp_path / "features.json")
    library_features.configure(path)
    assert library_features.set_relation("siblings", "rem", ["ram"])
    with open(path, encoding="utf-8") as fh:
        on_disk = fh.read()

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(library_features, "write_json", boom)
    with pytest.raises(OSError):
        library_features.set_relation("siblings", "rem", ["emilia"])
    # memory did not run ahead of disk
    assert library_features.get_relations()["siblings"]["rem"] == ["ram"]
    with open(path, encoding="utf-8") as fh:
        assert fh.read() == on_disk
    assert not os.path.exists(path + ".tmp")


# --- learned tags --------------------------------------------------------------

@pytest.fixture
def learned(tmp_path, monkeypatch):
    monkeypatch.setattr(database_mod, "LEARNED_TAGS_FILE",
                        str(tmp_path / "learned.json"))
    database_mod._learned_cache = None
    database_mod._learned_dirty = False
    if database_mod._learned_timer is not None:
        database_mod._learned_timer.cancel()
        database_mod._learned_timer = None
    yield tmp_path
    if database_mod._learned_timer is not None:
        database_mod._learned_timer.cancel()
        database_mod._learned_timer = None
    database_mod._learned_cache = None
    database_mod._learned_dirty = False


def test_learned_flush_failure_keeps_dirty_and_retries(learned, monkeypatch):
    DatabaseManager.add_learned_tags("kona", ["fire_keeper"])
    real_save = DatabaseManager.save_json

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(DatabaseManager, "save_json", staticmethod(boom))
    with pytest.raises(OSError):
        DatabaseManager.flush_learned_tags()
    assert database_mod._learned_dirty is True
    monkeypatch.setattr(DatabaseManager, "save_json",
                        staticmethod(real_save))
    DatabaseManager.flush_learned_tags()
    assert database_mod._learned_dirty is False
    assert DatabaseManager.load_learned_tags()["kona"] == ["fire_keeper"]


def test_learned_load_returns_copy_not_live_dict(learned):
    DatabaseManager.add_learned_tags("kona", ["fire_keeper"])
    leaked = DatabaseManager.load_learned_tags()
    leaked["kona"].append("injected")
    leaked["evil"] = ["x"]
    fresh = DatabaseManager.load_learned_tags()
    assert fresh == {"kona": ["fire_keeper"]}
    assert DatabaseManager.get_learned_suggestions("kona", "fire") == \
        ["fire_keeper"]


def test_learned_save_failure_keeps_old_cache(learned, monkeypatch):
    DatabaseManager.save_learned_tags({"kona": ["rem"]})

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(DatabaseManager, "save_json", staticmethod(boom))
    with pytest.raises(OSError):
        DatabaseManager.save_learned_tags({"kona": ["emilia"]})
    assert DatabaseManager.load_learned_tags() == {"kona": ["rem"]}
