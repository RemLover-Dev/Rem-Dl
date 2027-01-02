"""Guards from the deep-read queue: sandbox ext pin, empty-save refusal,
GalleryStore sibling JSON defaults.

- The media-sandbox child's reported ext was spliced into os.replace /
  cache paths unvalidated; only .jpg/.png are legitimate outputs and the
  mime is derived from the allowlist, never trusted from the child.
- save_entries([]) pruned the whole gallery + tags; the sole caller
  passes data.get("images", []), so an upstream load failure would wipe
  the store in one silent save.
- A GalleryStore on a tmp/test db defaulted its migration sources to the
  real user gallery.json/image_history.json, which migration renames.
"""
import os

import pytest

from core import display_thumb, gallery_store
from core.gallery_store import GalleryStore


# --- sandbox ext pin --------------------------------------------------------

@pytest.mark.parametrize("res,expected", [
    ({"ok": True, "ext": ".jpg", "mime": "image/jpeg"}, (".jpg", "image/jpeg")),
    ({"ok": True, "ext": ".png", "mime": "image/png"}, (".png", "image/png")),
    ({"ok": True}, (".jpg", "image/jpeg")),  # ext absent: historical default
    # mime is derived, not trusted from the child
    ({"ok": True, "ext": ".png", "mime": "text/html"}, (".png", "image/png")),
])
def test_sandbox_ext_allowlisted(res, expected):
    assert display_thumb._validated_sandbox_ext(res) == expected


@pytest.mark.parametrize("res", [
    None,
    {},
    {"ok": True, "ext": "../../evil"},
    {"ok": True, "ext": ".jpg/../../evil"},
    {"ok": True, "ext": ".exe"},
    {"ok": True, "ext": ""},
    {"ok": True, "ext": None},
    {"ok": True, "ext": ".JPG"},
    {"ok": True, "ext": "jpg"},
])
def test_sandbox_ext_rejected(res):
    assert display_thumb._validated_sandbox_ext(res) is None


# --- empty save_entries guard ----------------------------------------------

def _store(tmp_path):
    return GalleryStore(db_path=str(tmp_path / "gallery.db"))


def _seed(store):
    store.save_entries([
        {"id": "a", "filename": "a.jpg", "tags": {"tag": ["x"]}},
        {"id": "b", "filename": "b.jpg", "tags": {"tag": ["y"]}},
    ])


def test_empty_save_refused_and_store_intact(tmp_path):
    store = _store(tmp_path)
    _seed(store)
    with pytest.raises(ValueError):
        store.save_entries([])
    assert store.filenames() == {"a.jpg", "b.jpg"}
    assert store.get_tags("a") == {"tag": ["x"]}


def test_all_invalid_save_refused(tmp_path):
    store = _store(tmp_path)
    _seed(store)
    with pytest.raises(ValueError):
        store.save_entries([{"id": "no-filename"}, {}])
    assert store.filenames() == {"a.jpg", "b.jpg"}


def test_empty_save_allowed_explicitly(tmp_path):
    store = _store(tmp_path)
    _seed(store)
    assert store.save_entries([], allow_empty=True) == 2
    assert store.filenames() == set()


def test_empty_save_on_empty_store_is_fine(tmp_path):
    store = _store(tmp_path)
    assert store.save_entries([]) == 0


def test_normal_prune_still_works(tmp_path):
    store = _store(tmp_path)
    _seed(store)
    assert store.save_entries([{"id": "a", "filename": "a.jpg"}]) == 1
    assert store.filenames() == {"a.jpg"}


# --- sibling JSON defaults --------------------------------------------------

def test_tmp_db_defaults_to_sibling_json(tmp_path):
    store = GalleryStore(db_path=str(tmp_path / "gallery.db"))
    assert store.gallery_json == str(tmp_path / "gallery.json")
    assert store.history_json == str(tmp_path / "image_history.json")
    assert store.gallery_json != gallery_store.GALLERY_JSON_FILE
    assert store.history_json != gallery_store.HISTORY_JSON_FILE


def test_memory_db_has_no_migration_sources():
    store = GalleryStore(db_path=":memory:")
    assert store.gallery_json == ""
    assert store.history_json == ""
    assert not os.path.exists(store.gallery_json)


def test_default_db_keeps_real_json_paths():
    store = GalleryStore()
    assert store.db_path == gallery_store.GALLERY_DB_FILE
    assert store.gallery_json == gallery_store.GALLERY_JSON_FILE
    assert store.history_json == gallery_store.HISTORY_JSON_FILE


def test_explicit_json_paths_win(tmp_path):
    store = GalleryStore(
        db_path=str(tmp_path / "gallery.db"),
        gallery_json=str(tmp_path / "custom_gallery.json"),
        history_json=str(tmp_path / "custom_history.json"),
    )
    assert store.gallery_json == str(tmp_path / "custom_gallery.json")
    assert store.history_json == str(tmp_path / "custom_history.json")
