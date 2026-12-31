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
    # no toggle button: hover edge / G reveal the strip instead
    assert 'id="galleryViewerFilmstrip"' not in html
    assert "toggleFilmstrip" not in ux
    assert "saveFilmstripSettings" in ux
    # windowed rendering + drag-out + G key
    for token in ("overscan", "DownloadURL", "filmstripSync",
                  "e.key === 'g'"):
        assert token in js, token
    assert script.count("filmstripSync()") >= 3
    assert ".viewer-filmstrip.side-left" in css
    assert ".filmstrip-cell.current" in css
    assert "onclick=" not in js


def test_filmstrip_hidden_on_open_hover_edge_reveals():
    """No button; hidden on image open, edge hover/G reveals.

    Hanekawa, 2026-12-31: filmstrip off by default when opening an
    image, then superseded — it does not need its button, it should
    work like the tag box (hover that side of the screen, left by
    default), be scrollable/draggable, and its scrollbar must be
    hidden when the app opens.
    """
    html = (ROOT / "web/index.html").read_text(encoding="utf-8")
    js = (ROOT / "web/js/filmstrip.js").read_text(encoding="utf-8")
    css = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
    # feature enabled by default, strip itself hidden until reveal;
    # only a persisted 'false' (Settings checkbox) disables it
    assert "on: storeGet('filmstrip_on') !== 'false'," in js
    assert "? storeGet('filmstrip_side') : 'left'," in js
    checkbox = next(line for line in html.splitlines()
                    if 'id="filmstripOn"' in line)
    assert " checked" in checkbox
    assert "hover edge or G" in html
    # no toggle button anywhere in the viewer chrome
    assert 'id="galleryViewerFilmstrip"' not in html
    assert "filmstrip-btn" not in css
    # hover hot zone on the docked side + slide-in + delayed hide
    for token in ("viewerFilmstripEdge", "_filmstripReveal",
                  "_filmstripScheduleHide", "pointerenter",
                  "pointerleave", "350"):
        assert token in js, token
    for token in (".viewer-filmstrip-edge.side-left",
                  ".viewer-filmstrip-edge.side-bottom",
                  "translateX(-105%)", "translateY(105%)",
                  ".viewer-filmstrip.revealed",
                  "visibility: hidden"):
        assert token in css, token
    # wheel + drag scroll; scrollbar hidden unless actively scrolling
    for token in ("'wheel'", "el.scrollTop += delta",
                  "el.scrollLeft += delta", "_filmstrip.drag",
                  "suppressClick", "_filmstripMarkScrolling"):
        assert token in js, token
    assert "scrollbar-width: none" in css
    assert ".viewer-filmstrip::-webkit-scrollbar { width: 0; height: 0; }" in css
    assert ".viewer-filmstrip.scrolling::-webkit-scrollbar" in css
    # keyboard preserved: G pins/unpins, cells focusable + Enter jumps
    assert "e.key === 'g'" in js
    assert "_filmstrip.pinned" in js
    assert 'tabindex="-1"' in js
    # sync never reveals on its own: render/scroll only when revealed
    assert "if (available && _filmstrip.revealed)" in js
    assert "if (!available) _filmstripHide();" in js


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
