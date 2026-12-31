"""User star rating / comment / colour label + viewer filmstrip.

The user rating is deliberately apart from the content ``rating``
(safe/questionable/explicit): these tests pin that separation, the
DB-first persistence with an XMP sidecar mirror (originals never
rewritten), star sort/filter, and the filmstrip wiring.
"""
from pathlib import Path

import pytest

from core import user_rating
from core.gallery_order import sort_gallery_images
from core.gallery_store import GalleryStore

ROOT = Path(__file__).resolve().parents[1]
H = {"User-Agent": "RemsDlDesktopApp/1.0"}


# --- validation -------------------------------------------------------

def test_validate_stars_rejects_guesses():
    assert user_rating.validate_stars(0) == 0
    assert user_rating.validate_stars(5) == 5
    assert user_rating.validate_stars(4.0) == 4
    for bad in (True, -1, 6, "4", 4.5, None):
        assert user_rating.validate_stars(bad) is None, bad


def test_validate_label_and_comment():
    assert user_rating.validate_label(" Pink ") == "pink"
    assert user_rating.validate_label("") == ""
    assert user_rating.validate_label("orange") is None
    assert user_rating.validate_label(3) is None
    assert user_rating.validate_comment("  hi ") == "hi"
    assert user_rating.validate_comment("x" * 2001) is None
    assert user_rating.validate_comment(None) is None


# --- XMP sidecar ------------------------------------------------------

def test_sidecar_round_trip_and_original_untouched(tmp_path):
    img = tmp_path / "a.jpg"
    img.write_bytes(b"\xff\xd8original-bytes")
    assert user_rating.write_sidecar(str(img), 4, "best one", "pink")
    assert img.read_bytes() == b"\xff\xd8original-bytes"
    sidecar = tmp_path / "a.jpg.xmp"
    text = sidecar.read_text(encoding="utf-8")
    assert 'Rating="4"' in text and 'Label="Pink"' in text
    assert user_rating.read_sidecar(str(img)) == {
        "user_rating": 4, "user_comment": "best one",
        "color_label": "pink"}


def test_sidecar_preserves_foreign_properties(tmp_path):
    img = tmp_path / "b.png"
    img.write_bytes(b"png")
    (tmp_path / "b.png.xmp").write_text(
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:subject><rdf:Bag><rdf:li>keepme</rdf:li></rdf:Bag>'
        '</dc:subject></rdf:Description></rdf:RDF></x:xmpmeta>',
        encoding="utf-8")
    assert user_rating.write_sidecar(str(img), 2, "", "")
    text = (tmp_path / "b.png.xmp").read_text(encoding="utf-8")
    assert "keepme" in text and 'Rating="2"' in text


def test_sidecar_unparseable_is_left_alone(tmp_path):
    img = tmp_path / "c.jpg"
    img.write_bytes(b"jpg")
    (tmp_path / "c.jpg.xmp").write_text("not xml at all", encoding="utf-8")
    assert user_rating.write_sidecar(str(img), 5, "", "") is False
    assert (tmp_path / "c.jpg.xmp").read_text() == "not xml at all"
    assert user_rating.read_sidecar(str(img)) is None


def test_sidecar_clear_and_no_create_for_unrated(tmp_path):
    img = tmp_path / "d.jpg"
    img.write_bytes(b"jpg")
    # clearing a never-rated image must not litter a sidecar
    assert user_rating.write_sidecar(str(img), 0, "", "") is True
    assert not (tmp_path / "d.jpg.xmp").exists()
    assert user_rating.write_sidecar(str(img), 3, "note", "red")
    assert user_rating.write_sidecar(str(img), 0, "", "")
    assert user_rating.read_sidecar(str(img)) is None


def test_sidecar_foreign_rating_forms(tmp_path):
    img = tmp_path / "e.jpg"
    img.write_bytes(b"jpg")
    # element form + rejected (-1) reads as unrated, label kept
    (tmp_path / "e.jpg.xmp").write_text(
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" '
        'xmlns:xmp="http://ns.adobe.com/xap/1.0/">'
        '<xmp:Rating>-1</xmp:Rating><xmp:Label>Blue</xmp:Label>'
        '</rdf:Description></rdf:RDF></x:xmpmeta>', encoding="utf-8")
    assert user_rating.read_sidecar(str(img)) == {
        "user_rating": 0, "user_comment": "", "color_label": "blue"}


# --- store persistence --------------------------------------------------

def test_store_user_rating_survives_tagless_upsert(tmp_path):
    store = GalleryStore(db_path=str(tmp_path / "g.db"))
    store.insert_entry({"id": "1", "filename": "a.jpg",
                        "filepath": "/g/a.jpg", "rating": "explicit"})
    assert store.set_user_rating("1", stars=5, comment="top", label="pink")
    # a stale/tagless entry rewrite (fresh download record shape)
    # must not wipe the user's marks, nor touch the content rating
    store.save_entries_partial([{"id": "1", "filename": "a.jpg",
                                 "filepath": "/g/a.jpg",
                                 "rating": "explicit"}])
    (row,) = store.lightweight_entries()
    assert row["user_rating"] == 5
    assert row["user_comment"] == "top"
    assert row["color_label"] == "pink"
    assert row["rating"] == "explicit"
    # explicit clear works, partial update leaves the rest
    assert store.set_user_rating("1", stars=0)
    (row,) = store.lightweight_entries()
    assert not row.get("user_rating")
    assert row["user_comment"] == "top"
    assert store.set_user_rating("missing", stars=1) is False
    store.close()


def test_store_migrates_existing_db(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE gallery (id TEXT PRIMARY KEY, "
                 "filename TEXT NOT NULL, filepath TEXT, site TEXT, "
                 "favourite INTEGER NOT NULL DEFAULT 0, "
                 "downloaded_at TEXT, rating TEXT, sources TEXT, "
                 "meta_mtime REAL, md5_misses INTEGER)")
    conn.execute("INSERT INTO gallery (id, filename) VALUES ('x', 'x.jpg')")
    conn.commit()
    conn.close()
    store = GalleryStore(db_path=str(db))
    assert store.set_user_rating("x", stars=3)
    (row,) = store.lightweight_entries()
    assert row["user_rating"] == 3
    store.close()


# --- sort ---------------------------------------------------------------

def _ts(img):
    return img.get("ts", 0)


def test_stars_sort_both_directions_deterministic():
    rows = [
        {"id": "a", "filepath": "/g/a.jpg", "ts": 10, "user_rating": 5},
        {"id": "b", "filepath": "/g/b.jpg", "ts": 99, "user_rating": 5},
        {"id": "c", "filepath": "/g/c.jpg", "ts": 50, "user_rating": 1},
        {"id": "d", "filepath": "/g/d.jpg", "ts": 99},  # unrated = 0
        {"id": "e", "filepath": "/g/e.jpg", "ts": 1, "user_rating": True},
    ]
    desc = [r["id"] for r in sort_gallery_images(list(rows), "stars", _ts)]
    assert desc == ["b", "a", "c", "d", "e"]
    asc = [r["id"] for r in
           sort_gallery_images(list(reversed(rows)), "stars_asc", _ts)]
    assert asc == ["d", "e", "c", "b", "a"]


# --- endpoint + gallery filter -----------------------------------------

@pytest.fixture()
def client():
    import Rems_Dl
    Rems_Dl.app.config["TESTING"] = True
    with Rems_Dl.app.test_client() as c:
        yield c


@pytest.mark.usefixtures("bypass_access_guard")
def test_user_rating_endpoint(client, monkeypatch, tmp_path):
    from core import shared
    img_path = tmp_path / "pic.jpg"
    img_path.write_bytes(b"jpg-bytes")
    gal = {"images": [{"id": "a", "filename": "pic.jpg",
                       "filepath": str(img_path), "rating": "safe"}]}
    saved = {}

    class Store:
        def set_user_rating(self, gid, stars=None, comment=None, label=None):
            saved.update(gid=gid, stars=stars, comment=comment, label=label)
            return gid == "a"

    monkeypatch.setattr(shared, "load_gallery", lambda: gal)
    monkeypatch.setattr(shared, "_store", lambda: Store())

    r = client.post("/api/gallery/user_rating",
                    json={"id": "a", "stars": 4, "comment": "nice",
                          "color_label": "green"}, headers=H)
    body = r.get_json()
    assert r.status_code == 200 and body["success"] is True
    assert body["sidecar"] is True
    assert (body["user_rating"], body["user_comment"],
            body["color_label"]) == (4, "nice", "green")
    assert saved == {"gid": "a", "stars": 4, "comment": "nice",
                     "label": "green"}
    # resident row updated, content rating untouched, original intact
    assert gal["images"][0]["user_rating"] == 4
    assert gal["images"][0]["rating"] == "safe"
    assert img_path.read_bytes() == b"jpg-bytes"
    assert user_rating.read_sidecar(str(img_path))["user_rating"] == 4

    for bad in ({"id": "a", "stars": 9}, {"id": "a", "stars": True},
                {"id": "a", "color_label": "orange"},
                {"id": "a"}, {"id": "a", "comment": "x" * 2001}):
        r = client.post("/api/gallery/user_rating", json=bad, headers=H)
        assert r.status_code == 400, bad
    r = client.post("/api/gallery/user_rating",
                    json={"id": "nope", "stars": 1}, headers=H)
    assert r.status_code == 404


@pytest.mark.usefixtures("bypass_access_guard")
def test_gallery_stars_filter_and_sort(client, monkeypatch):
    from core import shared
    gal = {"images": [
        {"id": "a", "filename": "a.jpg", "filepath": "/g/a.jpg",
         "user_rating": 5, "color_label": "pink"},
        {"id": "b", "filename": "b.jpg", "filepath": "/g/b.jpg",
         "user_rating": 2},
        {"id": "c", "filename": "c.jpg", "filepath": "/g/c.jpg"},
    ]}
    monkeypatch.setattr(shared, "load_gallery", lambda: gal)
    monkeypatch.setattr(shared, "gallery_tags_for", lambda ids: {})

    r = client.get("/api/gallery?stars_min=3", headers=H)
    assert [i["id"] for i in r.get_json()["images"]] == ["a"]
    r = client.get("/api/gallery?color_label=pink", headers=H)
    assert [i["id"] for i in r.get_json()["images"]] == ["a"]
    r = client.get("/api/gallery?sort=stars", headers=H)
    assert [i["id"] for i in r.get_json()["images"]] == ["a", "b", "c"]
    # invalid filter values mean "no filter", never a crash or a
    # silent empty gallery
    r = client.get("/api/gallery?stars_min=99&color_label=orange",
                   headers=H)
    assert len(r.get_json()["images"]) == 3


# --- frontend wiring -----------------------------------------------------

def test_filmstrip_frontend_wiring():
    html = (ROOT / "web/index.html").read_text(encoding="utf-8")
    js = (ROOT / "web/js/filmstrip.js").read_text(encoding="utf-8")
    script = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
    ux = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")
    css = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
    assert 'src="js/filmstrip.js"' in html
    assert 'id="galleryViewerFilmstrip"' in html
    assert 'data-arg="stars"' in html and 'id="starsDropdown"' in html
    for token in ("toggleFilmstrip", "saveFilmstripSettings",
                  "select-stars", "select-label"):
        assert token in ux, token
    # windowed rendering + drag-out + G / Alt+digit keys
    for token in ("overscan", "DownloadURL", "filmstripSync",
                  "/api/gallery/user_rating", "e.key === 'g'"):
        assert token in js, token
    assert script.count("filmstripSync()") >= 3
    assert "stars_min" in script and "gallery-card-stars" in script
    assert ".viewer-filmstrip.side-left" in css
    assert ".filmstrip-cell.current" in css
    # no inline handlers snuck in with the new markup
    assert "onclick=" not in js
