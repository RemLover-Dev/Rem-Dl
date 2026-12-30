"""Cycle 59: offline-root prune, rating filter, basename twin, history
migration/date, int-id gid."""
import json
import os

import Rems_Dl
from core.gallery_store import GalleryStore


def test_prune_keeps_broken_root_link(tmp_path, monkeypatch):
    master = tmp_path / "master"
    linkdir = master / Rems_Dl._ROOTS_LINK_DIR
    linkdir.mkdir(parents=True)
    root = tmp_path / "ext"
    root.mkdir()
    key = Rems_Dl._root_key(str(root))
    os.symlink(root, linkdir / key)
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(master))
    monkeypatch.setattr(Rems_Dl, "_configured_gallery_roots",
                        lambda: [str(root)])
    gallery = {"images": [{"filename": "a.jpg",
                           "filepath": f"{Rems_Dl._ROOTS_LINK_DIR}/{key}/a.jpg"}]}
    # root online but file missing -> prune; root offline (broken link) -> keep
    root.rmdir()
    assert Rems_Dl._prune_dead_gallery_entries(gallery) == []
    assert len(gallery["images"]) == 1


def test_rating_filter_windows_and_exact_tags():
    imgs = [
        {"site": "nekosapi", "filepath": r"NekosAPI\cat\Safe\1.webp", "tags": {}},
        {"site": "pixiv", "filepath": r"pixiv\rem\R18\images\1.jpg", "tags": {}},
        {"site": "rule34", "filepath": "rule34/x/1.jpg", "rating": "safe",
         "tags": {}},
        {"site": "danbooru", "filepath": "danbooru/x/2.jpg",
         "tags": {"tag": ["unsafe"]}},
    ]
    safe = Rems_Dl._apply_gallery_filters(
        list(imgs), None, [], False, [], ["safe"], None)
    fps = [i["filepath"] for i in safe]
    assert r"NekosAPI\cat\Safe\1.webp" in fps
    assert r"pixiv\rem\R18\images\1.jpg" not in fps
    assert "rule34/x/1.jpg" in fps  # stored rating wins over rule34 shortcut
    assert "danbooru/x/2.jpg" not in fps  # 'unsafe' is not 'safe'


def test_basename_twin_not_adopted():
    cache = {"__path__:k": None, "__by_name__": {"same.jpg": ["Pixiv/same.jpg"]},
             "same.jpg": "Pixiv/same.jpg"}
    img = {"filename": "same.jpg", "filepath": "Danbooru/tag/same.jpg"}
    assert Rems_Dl._filepath_cache_lookup(cache, img) is None
    legacy = {"filename": "same.jpg", "filepath": ""}
    assert Rems_Dl._filepath_cache_lookup(cache, legacy) == "Pixiv/same.jpg"


def test_history_only_migration(tmp_path):
    (tmp_path / "image_history.json").write_text(json.dumps(
        [{"site": "danbooru", "filename": "a.jpg", "filepath": "d/a.jpg",
          "tags": ["blue_hair"], "downloaded_at": 1700000000}]))
    store = GalleryStore(str(tmp_path / "g.db"),
                         gallery_json=str(tmp_path / "gallery.json"),
                         history_json=str(tmp_path / "image_history.json"))
    rows = store.history_all()
    assert len(rows) == 1
    # list-shaped tags must not crash search
    assert store.history_page(10, 0, terms=["blue"])[1] == 1
    store.close()


def test_duplicate_filename_migration_keeps_both(tmp_path):
    entries = [
        {"filename": "same.jpg", "filepath": "a/same.jpg",
         "tags": {"tag": ["one"]}},
        {"filename": "same.jpg", "filepath": "b/same.jpg",
         "tags": {"tag": ["two"]}},
    ]
    (tmp_path / "gallery.json").write_text(json.dumps({"images": entries}))
    store = GalleryStore(str(tmp_path / "g.db"),
                         gallery_json=str(tmp_path / "gallery.json"),
                         history_json=str(tmp_path / "image_history.json"))
    assert store.count() == 2
    store.close()


def test_history_iso():
    assert Rems_Dl._history_iso(1700000000).startswith("2023-")
    assert Rems_Dl._history_iso("2024-01-01") == "2024-01-01"
    assert Rems_Dl._history_iso(None) == ""
