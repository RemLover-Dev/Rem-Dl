"""Perf tranche delta: one-txn publish, batched tag writes,
history journal (pieces Rem's tranche did not include).

Durability contract pinned here: a failed/rolled-back publish leaves no
partial index rows (the downloaded file is never touched; a rescan
re-adds it), and a crash-truncated journal tail loses only that tail.
"""
import json
import os

import pytest

pytestmark = pytest.mark.usefixtures("bypass_access_guard")

_ENV_KEYS = [
    "API_TIMEOUT", "RETRY_WAIT", "ANTI_BAN_PAUSE", "DOWNLOAD_RETRIES",
    "USE_PROXY", "PROXY_URL", "VERIFY_TLS",
]
_env_before = {k: os.environ.get(k) for k in _ENV_KEYS}

import Rems_Dl

for _k, _v in _env_before.items():
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v

from core import gallery_store, shared
from core.gallery_store import GalleryStore, HistoryJournal


def _entry(i, **kw):
    e = {"id": str(i), "filename": f"f{i}.jpg",
         "filepath": f"gelbooru/x/f{i}.jpg", "site": "gelbooru",
         "favourite": False, "downloaded_at": "2026-01-01T00:00:00",
         "tags": {"tag": ["1girl", f"t{i}"], "artist": ["someone"]}}
    e.update(kw)
    return e


@pytest.fixture
def store(tmp_path):
    return GalleryStore(db_path=str(tmp_path / "gallery.db"))


def _dml(store):
    """Record INSERT/UPDATE/DELETE statements from now on."""
    seen = []
    store._connect().set_trace_callback(
        lambda sql: seen.append(sql)
        if sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        else None)
    return seen


# --- set_tags / batched recategorize ----------------------------------------

def test_set_tags_many_batches_and_skips_unchanged(store):
    store.replace_all([_entry(i) for i in range(30)])
    pairs = [(str(i), {"tag": ["healed", f"t{i}"]}) for i in range(30)]
    assert store.set_tags_many(pairs, batch=7) == 30
    seen = _dml(store)
    assert store.set_tags_many(pairs, batch=7) == 0
    assert seen == []


# --- one-txn publish ----------------------------------------------------------

def test_publish_download_lands_gallery_and_history_together(store):
    hid = store.publish_download(
        _entry(1),
        {"site": "gelbooru", "filename": "f1.jpg",
         "filepath": "gelbooru/x/f1.jpg", "tags": {"tag": ["1girl"]},
         "downloaded_at": 1767225600.0})
    assert hid is not None
    assert store.get_tags("1")["tag"] == ["1girl", "t1"]
    hist = store.history_all()
    assert len(hist) == 1 and hist[0]["filename"] == "f1.jpg"


def test_publish_download_rollback_leaves_no_partial_rows(store):
    # history insert fails (unserialisable tags) AFTER the gallery insert
    # inside the same transaction: neither row may survive
    with pytest.raises(TypeError):
        store.publish_download(
            _entry(2),
            {"site": "gelbooru", "filename": "f2.jpg",
             "filepath": "gelbooru/x/f2.jpg", "tags": {"tag": [object()]},
             "downloaded_at": 1767225600.0})
    assert store.get_entry("2") is None
    assert store.history_all() == []
    # and the store is usable afterwards (no dangling transaction)
    store.publish_download(_entry(3), None)
    assert store.get_entry("3") is not None


def test_update_entry_with_tags_rollback(store, monkeypatch):
    store.replace_all([_entry(1)])
    def boom(*a, **k):
        raise RuntimeError("mid-publish failure")
    monkeypatch.setattr(store, "_set_tags_locked", boom)
    with pytest.raises(RuntimeError):
        store.update_entry_with_tags(
            "1", {"filepath": "gelbooru/y/f1.jpg", "rating": "safe"},
            {"tag": ["fresh"]})
    row = store.get_entry("1")
    assert row["filepath"] == "gelbooru/x/f1.jpg"  # columns rolled back too
    assert row.get("rating") is None


# --- tag reads ----------------------------------------------------------------

def test_tag_counts_chunked_and_tags_for_ids_shape(store):
    entries = [_entry(i) for i in range(1200)]  # crosses the 500 chunk
    store.replace_all(entries)
    counts = store.tag_counts([str(i) for i in range(1200)] + ["missing"])
    assert counts == {str(i): 3 for i in range(1200)}
    got = store.get_tags_many(["0", "1199", "missing"])
    assert got["0"] == {"tag": ["1girl", "t0"], "artist": ["someone"]}
    assert got["1199"]["tag"] == ["1girl", "t1199"]
    assert "missing" not in got


# --- history journal ------------------------------------------------------------

def test_history_journal_append_load_and_truncated_tail(tmp_path):
    base = tmp_path / "download_history.json"
    base.write_text(json.dumps(["old.jpg"]), encoding="utf-8")
    j = HistoryJournal(str(base))
    assert j.append(["a.jpg", "b.jpg", "a.jpg"]) == 2
    assert j.load() == {"old.jpg", "a.jpg", "b.jpg"}
    # simulated crash mid-append: truncated last line, no newline
    with open(j.journal_path, "a", encoding="utf-8") as f:
        f.write('"c.jpg')
    assert j.load() == {"old.jpg", "a.jpg", "b.jpg"}  # tail lost, rest kept


def test_history_journal_compaction_and_crash_overlap(tmp_path):
    base = tmp_path / "download_history.json"
    j = HistoryJournal(str(base))
    j.append([f"n{i}.jpg" for i in range(100)])
    assert j.maybe_compact(threshold_bytes=10) is True
    assert j.journal_bytes() == 0
    assert j.load() == {f"n{i}.jpg" for i in range(100)}
    assert json.loads(base.read_text(encoding="utf-8")) == \
        sorted(f"n{i}.jpg" for i in range(100))
    # crash between base-replace and journal-clear: overlap is absorbed
    j.append(["n0.jpg", "extra.jpg"])
    assert j.load() == {f"n{i}.jpg" for i in range(100)} | {"extra.jpg"}
    assert j.compact() == 101
    assert j.maybe_compact(threshold_bytes=1 << 20) is False


