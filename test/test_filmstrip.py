"""Viewer filmstrip wiring + user star rating removal pins.

The filmstrip stays; the user star rating / colour label / comment
system (rating bar, Alt+0-5, card/filmstrip stars, star sorts and
filter, XMP sidecar writes, DB columns) was removed completely on
2026-12-31. The content rating (safe/questionable/explicit) is a
different system and must remain untouched.
"""
import sqlite3
from pathlib import Path

from core.gallery_order import sort_gallery_images
from core.gallery_store import ENTRY_FIELDS, GalleryStore

ROOT = Path(__file__).resolve().parents[1]


def test_filmstrip_frontend_wiring():
    html = (ROOT / "web/index.html").read_text(encoding="utf-8")
    js = (ROOT / "web/js/filmstrip.js").read_text(encoding="utf-8")
    script = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
    ux = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")
    css = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
    assert 'src="js/filmstrip.js"' in html
    assert 'id="galleryViewerFilmstrip"' in html
    for token in ("toggleFilmstrip", "saveFilmstripSettings"):
        assert token in ux, token
    # windowed rendering + drag-out + G key
    for token in ("overscan", "DownloadURL", "filmstripSync",
                  "e.key === 'g'"):
        assert token in js, token
    assert script.count("filmstripSync()") >= 3
    assert ".viewer-filmstrip.side-left" in css
    assert ".filmstrip-cell.current" in css
    assert "onclick=" not in js


def test_user_star_rating_removed_everywhere():
    assert not (ROOT / "core/user_rating.py").exists()
    sources = {
        rel: (ROOT / rel).read_text(encoding="utf-8")
        for rel in ("Rems_Dl.py", "core/gallery_order.py",
                    "web/index.html", "web/js/filmstrip.js",
                    "web/js/script.js", "web/js/ux.js",
                    "web/css/style.css")
    }
    for rel, text in sources.items():
        for token in ("user_rating", "user_comment", "color_label",
                      "stars_min", "starsDropdown", "Most Stars",
                      "Fewest Stars", "All Stars", "rating-bar",
                      "viewerRatingBar", "select-stars", "select-label",
                      "gallery-card-stars", "filmstrip-stars",
                      "/api/gallery/user_rating"):
            assert token not in text, (rel, token)
    # content rating filter/sort surface is untouched
    assert 'id="ratingDropdown"' in sources["web/index.html"]
    assert "rating_filters" in sources["Rems_Dl.py"]


def test_store_drops_rating_columns_and_keeps_content_rating(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE gallery (id TEXT PRIMARY KEY, "
        "filename TEXT NOT NULL, filepath TEXT, site TEXT, "
        "favourite INTEGER NOT NULL DEFAULT 0, downloaded_at TEXT, "
        "rating TEXT, sources TEXT, meta_mtime REAL, "
        "md5_misses INTEGER, width INTEGER, height INTEGER, "
        "user_rating INTEGER, user_comment TEXT, color_label TEXT)")
    conn.execute(
        "INSERT INTO gallery (id, filename, rating, user_rating, "
        "user_comment, color_label) VALUES ('x', 'x.jpg', 'explicit', "
        "5, 'note', 'pink')")
    conn.commit()
    conn.close()
    store = GalleryStore(db_path=str(db))
    cols = {r[1] for r in store._connect().execute(
        "PRAGMA table_info(gallery)")}
    assert not cols & {"user_rating", "user_comment", "color_label"}
    assert "user_rating" not in ENTRY_FIELDS
    (row,) = store.lightweight_entries()
    assert row["rating"] == "explicit"  # content rating untouched
    assert "user_rating" not in row
    store.close()


def test_star_sorts_fall_back_to_default_order():
    rows = [{"id": "a", "filepath": "/g/a.jpg", "ts": 10,
             "favourite": False},
            {"id": "b", "filepath": "/g/b.jpg", "ts": 99,
             "favourite": True}]
    for sort in ("stars", "stars_asc"):
        ordered = [r["id"] for r in sort_gallery_images(
            list(rows), sort, lambda img: img["ts"])]
        # unknown sort = favourites first, then oldest (existing rule)
        assert ordered == ["b", "a"], sort


def test_focus_eye_slides_right_in_focus_mode():
    shell = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")
    # right never changes; the transform carries the slide both ways
    assert ".gallery-viewer-top-btn.focus-mode{" in shell
    assert "transition:transform .45s" in shell
    assert "right:144px!important" in shell
    assert "transform:translateX(128px)!important" in shell
    # dim in focus, restored on hover / keyboard focus
    assert "opacity:.16!important" in shell
    assert (".gallery-viewer.focus .gallery-viewer-top-btn.focus-mode:hover"
            in shell)
    assert "opacity:1!important" in shell
    # reduced motion: no slide
    assert ("@media (prefers-reduced-motion:reduce){\n"
            " .gallery-viewer-top-btn.focus-mode{transition:none!important}}"
            in shell)
