"""Multi-root gallery scan: extra folders (HDD) join the library and
moved/deleted images keep their gallery + hash records."""
import os

import pytest

pytestmark = pytest.mark.usefixtures("bypass_access_guard")
from PIL import Image

import Rems_Dl

H = {"User-Agent": "RemsDlDesktopApp/1.0"}


@pytest.fixture
def client():
    Rems_Dl.app.config["TESTING"] = True
    with Rems_Dl.app.test_client() as c:
        yield c


@pytest.fixture
def roots_env(tmp_path, monkeypatch):
    master = tmp_path / "ssd"
    hdd_root = tmp_path / "hdd"
    (master / "Zerochan").mkdir(parents=True)
    (hdd_root / "Danbooru").mkdir(parents=True)
    Image.new("RGB", (64, 64), color=(30, 60, 90)).save(master / "Zerochan" / "a.png")
    Image.new("RGB", (64, 64), color=(10, 200, 40)).save(hdd_root / "Danbooru" / "b.png")
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(master))
    monkeypatch.setattr(Rems_Dl, "_gallery_root_bases", lambda: [str(tmp_path)])
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    roots_added = []
    monkeypatch.setattr(Rems_Dl.DatabaseManager, "load_ui_config",
                        staticmethod(lambda: {"gallery_roots": list(roots_added)}))

    def fake_update(changes):
        if "gallery_roots" in changes:
            roots_added[:] = changes["gallery_roots"]
        return {"gallery_roots": list(roots_added)}
    monkeypatch.setattr(Rems_Dl.DatabaseManager, "update_ui_config",
                        staticmethod(fake_update))
    return Rems_Dl, master, hdd_root, roots_added


def test_extra_root_indexed_and_routes_allowed(client, roots_env, monkeypatch):
    Rems_Dl, master, hdd_root, roots = roots_env
    r = client.post("/api/gallery/roots", json={"path": str(hdd_root)}, headers=H)
    assert r.status_code == 200 and r.get_json()["roots"] == [str(hdd_root)]
    assert roots == [str(hdd_root)]
    monkeypatch.setattr(Rems_Dl.shared, "load_gallery", lambda: {"images": []})

    gallery, added, _fixed, _checked = Rems_Dl._scan_and_merge_gallery()
    paths = {i["filename"]: i["filepath"] for i in gallery["images"]}
    assert added == 2
    # master files stay relative to master, HDD files resolve through the
    # hidden .gallery_roots symlink (relative => URLs keep working)
    key = Rems_Dl._root_key(os.path.realpath(str(hdd_root)))
    assert paths["a.png"] == os.path.join("Zerochan", "a.png")
    # .gallery_roots rows are always forward-slash (URL-safe on every OS)
    assert paths["b.png"] == "/".join((".gallery_roots", key, "Danbooru", "b.png"))
    # the symlink exists and points at the real folder
    link = os.path.join(str(master), ".gallery_roots", key)
    assert os.path.islink(link) and os.path.realpath(link) == os.path.realpath(str(hdd_root))
    assert os.path.isfile(os.path.join(str(master), paths["b.png"].replace(os.sep, "/")))

    # extra-root image is fetchable through the file route under the guard
    r = client.get(f"/api/gallery/file/{paths['b.png']}", headers=H)
    assert r.status_code == 200
    # traversal into an unrelated folder stays forbidden
    r = client.get("/api/gallery/file/../../etc/passwd", headers=H)
    assert r.status_code == 403

    # removing the root drops the symlink: the route denies the HDD path
    r = client.delete("/api/gallery/roots", json={"path": str(hdd_root)}, headers=H)
    assert r.status_code == 200
    assert not os.path.islink(link)
    r = client.get(f"/api/gallery/file/{paths['b.png']}", headers=H)
    assert r.status_code == 404


def test_clipboard_accepts_extra_root_paths(client, roots_env):
    """Copy-to-clipboard sends .gallery_roots/<key>/... URIs: they must pass
    the path guard like master files (403 here made the UI paste the bitmap
    instead of the file URI). No clipboard tool on the test box -> 501 is the
    success-shape; only the guard verdict matters."""
    Rems_Dl, _master, hdd_root, _roots = roots_env
    r = client.post("/api/gallery/roots", json={"path": str(hdd_root)}, headers=H)
    assert r.status_code == 200
    key = Rems_Dl._root_key(os.path.realpath(str(hdd_root)))
    rel = f".gallery_roots/{key}/Danbooru/b.png"
    # a clipboard tool on the box may fail without a display (500/501): only
    # the path-guard verdict matters — 403/404 mean the guard still blocks
    r = client.post("/api/clipboard?uri=1", data=rel.encode(), headers=H)
    assert r.status_code not in (403, 404), r.get_data(as_text=True)
    r = client.post("/api/clipboard?uri=1", data=b"Zerochan/a.png", headers=H)
    assert r.status_code not in (403, 404)
    r = client.post("/api/clipboard?uri=1", data=b"../../etc/passwd", headers=H)
    assert r.status_code == 403


def test_moved_image_adopted_from_extra_root(client, roots_env, monkeypatch):
    Rems_Dl, master, hdd_root, roots_added = roots_env
    Image.new("RGB", (64, 64), color=(1, 2, 3)).save(master / "Zerochan" / "moved.png")
    roots_added.append(str(hdd_root))
    gal = {"images": [{"id": "x", "filename": "moved.png",
                       "filepath": "Zerochan/moved.png", "site": "Zerochan",
                       "tags": {"tag": ["original tags"]},
                       "downloaded_at": "2026-01-01T00:00:00"}]}
    monkeypatch.setattr(Rems_Dl.shared, "load_gallery", lambda: gal)
    # the SSD copy is gone: moved to the HDD
    (master / "Zerochan" / "moved.png").unlink()
    Image.new("RGB", (64, 64), color=(1, 2, 3)).save(hdd_root / "Danbooru" / "moved.png")

    gallery, added, _fixed, _checked = Rems_Dl._scan_and_merge_gallery()
    row = {i["filename"]: i for i in gallery["images"]}
    # a.png (master) + b.png (hdd) are genuinely new; moved.png is adopted
    assert added == 2
    assert len(gallery["images"]) == 3
    key = Rems_Dl._root_key(os.path.realpath(str(hdd_root)))
    # .gallery_roots rows are always forward-slash (URL-safe on every OS)
    assert row["moved.png"]["filepath"] == "/".join(
        (".gallery_roots", key, "Danbooru", "moved.png"))
    assert row["moved.png"]["tags"] == {"tag": ["original tags"]}  # identity kept


def test_filenames_do_not_shadow_between_roots(client, roots_env, monkeypatch):
    Rems_Dl, master, hdd_root, roots_added = roots_env
    # SAME filename on both folders: master copy exists, so it wins and the
    # HDD twin is NOT adopted as a move
    Image.new("RGB", (64, 64), color=(200, 10, 10)).save(master / "Zerochan" / "twin.png")
    Image.new("RGB", (64, 64), color=(5, 5, 200)).save(hdd_root / "Danbooru" / "twin.png")
    roots_added.append(str(hdd_root))
    gal = {"images": [{"id": "t", "filename": "twin.png",
                       "filepath": "Zerochan/twin.png", "site": "Zerochan",
                       "tags": {}, "downloaded_at": "2026-01-01T00:00:00"}]}
    monkeypatch.setattr(Rems_Dl.shared, "load_gallery", lambda: gal)
    gallery, added, _fixed, _checked = Rems_Dl._scan_and_merge_gallery()
    row = {i["filename"]: i for i in gallery["images"]}
    # a.png + b.png from the fixture are new; twin.png is NOT adopted as a move
    assert added == 2
    assert len(gallery["images"]) == 3
    assert row["twin.png"]["filepath"] == "Zerochan/twin.png"  # master stays


def test_startup_rescan_keeps_rows_of_offline_roots(client, roots_env, monkeypatch):
    Rems_Dl, _master, _hdd_root, roots_added = roots_env
    # root path is configured but "unmounted" (does not exist): the roots
    # list drops it, no link is healed, and stored .gallery_roots rows must
    # be KEPT instead of pruned as dead
    ghost = "/mnt/definitely_not_a_mounted_rems_test_root"
    roots_added.append(ghost)
    # rows and _configured_gallery_roots() both key off realpath; on Windows
    # realpath("/mnt/x") is "\mnt\x", so the raw string would hash differently
    key = Rems_Dl._root_key(os.path.realpath(ghost))
    gal = {"images": [
        {"id": "1", "filename": "a.png", "filepath": os.path.join("Zerochan", "a.png"),
         "site": "Zerochan", "tags": {}, "downloaded_at": ""},
        {"id": "2", "filename": "b.png",
         "filepath": os.path.join(".gallery_roots", key, "Danbooru", "b.png"),
         "site": "Danbooru", "tags": {}, "downloaded_at": ""},
        {"id": "3", "filename": "gone.png", "filepath": os.path.join("Zerochan", "gone.png"),
         "site": "Zerochan", "tags": {}, "downloaded_at": ""},
    ]}
    monkeypatch.setattr(Rems_Dl.shared, "load_gallery", lambda: gal)
    saved = []
    monkeypatch.setattr(Rems_Dl.shared, "save_gallery", lambda g: saved.append(g))
    Rems_Dl.startup_rescan()
    assert saved, "startup rescan must persist"
    rows = {i["filename"]: i for i in saved[0]["images"]}
    assert "a.png" in rows          # live master file
    assert "b.png" in rows          # offline-root row: KEPT, not pruned
    assert "gone.png" not in rows   # genuinely dead master row: pruned


def test_slash_merged_abs_url_recovers(client, roots_env, monkeypatch):
    # the frontend builds "/api/gallery/file//mnt/hdd/..." for absolute rows;
    # werkzeug's slash-merge 308s to "/api/gallery/file/mnt/hdd/..." (leading
    # slash eaten) — the route must still serve the real file
    Rems_Dl, _master, hdd_root, _roots = roots_env
    client.post("/api/gallery/roots", json={"path": str(hdd_root)}, headers=H)
    monkeypatch.setattr(Rems_Dl.shared, "load_gallery", lambda: {"images": []})
    Rems_Dl._scan_and_merge_gallery()
    # forward slashes so the URL is routable on every OS (Windows realpath
    # has no leading slash — "fileC:\..." would never match the route)
    root_url = os.path.realpath(str(hdd_root)).replace(os.sep, "/")
    merged = f"/api/gallery/file/{root_url}/Danbooru/b.png"
    if not os.name == "nt":
        # exact post-308 shape on POSIX: the leading slash of the absolute
        # path is eaten by werkzeug's slash-merge 308
        merged = merged.replace("//", "/")
    r = client.get(merged, headers=H)
    assert r.status_code == 200
    # and the thumbnails/display routes recover the same way
    r2 = client.get(f"/api/gallery/thumb{merged[len('/api/gallery/file'):]}", headers=H)
    assert r2.status_code == 200


def test_same_basename_inside_master_uses_distinct_path_ids(client, roots_env, monkeypatch):
    Rems_Dl, master, _hdd_root, _roots = roots_env
    first = master / "Danbooru" / "tag-a" / "same.jpg"
    second = master / "Pixiv" / "tag-b" / "same.jpg"
    first.parent.mkdir(parents=True)
    second.parent.mkdir(parents=True)
    Image.new("RGB", (64, 64), color=(220, 20, 20)).save(first)
    Image.new("RGB", (64, 64), color=(20, 20, 220)).save(second)

    gallery = {"images": []}
    monkeypatch.setattr(Rems_Dl.shared, "MASTER_FOLDER", str(master))
    monkeypatch.setattr(Rems_Dl.shared, "load_gallery", lambda: gallery)
    scanned, added, _fixed, _checked = Rems_Dl._scan_and_merge_gallery()
    # a.png from the fixture joins too; the two same.jpg rows are the subject
    assert added == 3
    assert len(scanned["images"]) == 3
    same = [row for row in scanned["images"] if row["filename"] == "same.jpg"]
    assert {row["filepath"].replace(os.sep, "/") for row in same} == {
        "Danbooru/tag-a/same.jpg", "Pixiv/tag-b/same.jpg",
    }
    ids = {row["filepath"].replace(os.sep, "/"): row["id"] for row in same}
    assert len(set(ids.values())) == 2

    # Live-download registration for a scanned file must find the same
    # canonical path and retain the scan-generated ID.
    monkeypatch.setattr(Rems_Dl.shared, "_gallery_cache", {
        "data": scanned, "filenames": set(), "by_fn": {},
        "by_path": {}, "by_fn_paths": {},
    })
    Rems_Dl.shared._reindex_gallery_locked(scanned)
    Rems_Dl.shared.add_to_gallery("danbooru", "same.jpg", "Danbooru/tag-a/same.jpg",
                                  ["later-tag"], [])
    # gallery_path_key canonicalizes separators, so the forward-slash input
    # matches the scanned row even though scan rows carry os.sep on Windows
    # (and registration rewrites the row's filepath to the input form) —
    # compare ids by separator-normalized path on both sides
    canon = "Danbooru/tag-a/same.jpg"
    after = [row for row in scanned["images"]
             if row["filepath"].replace(os.sep, "/") == canon]
    assert len(after) == 1
    assert after[0]["id"] == ids[canon]
    # registration reused the scanned row: no duplicate appended (3 = a.png + 2)
    assert len(scanned["images"]) == 3


def test_auto_cull_trusts_walk_set_without_statting(monkeypatch):
    gallery = {"images": [{"id": "a", "filename": "a.jpg", "filepath": "A/a.jpg"}]}
    calls = []
    monkeypatch.setattr(Rems_Dl.os.path, "isfile", lambda p: calls.append(p) or False)
    assert Rems_Dl._prune_dead_gallery_entries(gallery, {"A/a.jpg"}) == []
    assert calls == []


def test_gallery_roots_reject_home_and_its_ancestors(client):
    home = os.path.realpath(os.path.expanduser("~"))
    for path in (home, os.path.dirname(home) or os.sep, os.sep):
        r = client.post("/api/gallery/roots", json={"path": path}, headers=H)
        assert r.status_code == 400, path


def test_gallery_roots_reject_outside_allowed_roots(client):
    # tmp_path sits inside the user profile on Windows (so it is a valid
    # home folder there); a sibling of home is outside the allowed roots on
    # every OS and needs no mkdir — the guard rejects it before isdir.
    home = os.path.realpath(os.path.expanduser("~"))
    outside = os.path.join(os.path.dirname(home), "rem_dl_outside_root_test")
    r = client.post("/api/gallery/roots", json={"path": outside}, headers=H)
    assert r.status_code == 400


def test_offline_configured_root_listed_and_removable(client, tmp_path, monkeypatch):
    """An unplugged drive must stay visible so its ghost rows can be removed."""
    missing = os.path.realpath(str(tmp_path / "unplugged"))
    monkeypatch.setattr(Rems_Dl.DatabaseManager, "load_ui_config",
                        staticmethod(lambda: {"gallery_roots": [missing]}))
    saved = {}
    monkeypatch.setattr(Rems_Dl.DatabaseManager, "update_ui_config",
                        staticmethod(lambda c: saved.update(c) or {}))
    data = client.get("/api/gallery/roots", headers=H).get_json()
    assert data["roots"] == [] and data["offline"] == [missing]
    r = client.delete("/api/gallery/roots", json={"path": missing}, headers=H)
    assert r.status_code == 200
    assert saved.get("gallery_roots") == []


def test_filepath_cache_resolves_each_same_named_row_by_path(client, roots_env):
    Rems_Dl, master, _hdd_root, _roots = roots_env
    first = "Danbooru/tag-a/same.jpg"
    second = "Pixiv/tag-b/same.jpg"
    fp_cache: dict[str, object] = {"__by_name__": {"same.jpg": [first, second]}}
    fp_cache["__path__:" + Rems_Dl.shared.gallery_path_key(first, master_root=str(master))] = first
    fp_cache["__path__:" + Rems_Dl.shared.gallery_path_key(second, master_root=str(master))] = second
    assert Rems_Dl._filepath_cache_lookup(fp_cache, {"filename": "same.jpg", "filepath": first}) == first
    assert Rems_Dl._filepath_cache_lookup(fp_cache, {"filename": "same.jpg", "filepath": second}) == second
    assert Rems_Dl._filepath_cache_lookup(fp_cache, {"filename": "same.jpg", "filepath": ""}) is None
