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


def test_filmstrip_thumbs_zorder_and_ctrl_wheel_zoom():
    """Hanekawa 2026-12-31: broken filmstrip thumbs, strip under the
    side nav button, plain wheel zooming."""
    js = (ROOT / "web/js/filmstrip.js").read_text(encoding="utf-8")
    script = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
    css = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
    server = (ROOT / "Rems_Dl.py").read_text(encoding="utf-8")
    # thumbs: strip=1 exempts filmstrip cells from the viewer mute;
    # cells reuse the gallery default-bucket thumb (no ?px= bucket);
    # client hides + retries instead of painting the ? glyph
    assert "?strip=1" in js
    assert 'request.args.get("strip") != "1"' in server
    assert "im.dataset.retry" in js
    assert "im.style.visibility = 'hidden'" in js
    # strip above side nav/top/meta (z 10010), below menus
    assert ".viewer-filmstrip { position: absolute; z-index: 10011;" in css
    # wheel: zoom only with Ctrl (pinch reports ctrlKey), plain
    # wheel steps prev/next; strip wheel never reaches the viewer
    assert "if (e.ctrlKey || e.metaKey)" in script
    assert "viewerNav((e.deltaY || e.deltaX) > 0 ? 1 : -1)" in script
    assert "closest('.viewer-filmstrip')" in script
    assert "e.stopPropagation(); // never reaches the viewer's wheel" in js


def test_tag_box_follows_customize_material():
    """Tag box follows Customize glass/frost/solid + lite + theme."""
    shell = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")
    shader = (ROOT / "web/js/glass-shader.js").read_text(encoding="utf-8")
    # frost = frost popover recipe, solid = flat surface, lite frost
    # goes opaque without blur, light theme text follows tokens
    assert ':root[data-surface="frost"] .gallery-viewer-meta,' in shell
    assert "background:var(--frost);color:var(--text-color);" in shell
    assert "backdrop-filter:blur(14px) saturate(120%);" in shell
    assert ':root[data-surface="solid"] .gallery-viewer-meta,' in shell
    assert "background:var(--surface);color:var(--text-color);" in shell
    assert ('[data-theme="light"]:root[data-surface="frost"] .g-tag-pill'
            in shell)
    # shader paints meta/pills only under glass material, and a
    # material flip invalidates the render signature
    assert "dataset.surface === 'glass'" in shader
    assert "dataset.surface\n" in shader or "dataset.surface" in shader
    # no plum fills left in lite/reduced meta rules
    assert "20 10 18" not in shell


def test_settings_perf_card_uses_width_not_height():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    css = (ROOT / "web" / "css" / "shell.css").read_text(encoding="utf-8")
    assert 'class="settings-card pk-card"' in html
    assert html.count('class="pk-col"') == 3
    assert ".pk-card{grid-column:1/-1}" in css
    assert "grid-template-columns:repeat(3,minmax(0,1fr))" in css
    # every control of the old tall stack survives the regrouping
    for cid in ("performanceMode", "fullscreenKey", "viewerZoomStep",
                "viewerPostSharpen", "viewerHdr", "viewerHdrStatus",
                "viewerIntent", "filmstripOn", "filmstripSide",
                "filmstripSize", "filmstripCols", "filmstripLabels",
                "filenameTemplate", "tagBlacklistMode"):
        assert html.count(f'id="{cid}"') == 1, cid


def test_filmstrip_spans_full_gallery_and_reuses_gallery_thumbs():
    """Hanekawa 2026-12-31: filmstrip not limited to the current
    gallery page, and it must use the gallery's thumbnails instead
    of generating its own size bucket."""
    js = (ROOT / "web/js/filmstrip.js").read_text(encoding="utf-8")
    server = (ROOT / "Rems_Dl.py").read_text(encoding="utf-8")
    # sparse full-total list, range-filled, jump crosses pages
    assert "galleryState.total" in js
    assert "_filmstripFetchRange" in js
    assert "params.set('warm', '0')" in js
    assert "loadGalleryPage(page" in js
    # gallery thumb URL, default bucket: no filmstrip-only ?px=
    assert "galleryThumbUrl(item.filepath) +" in js
    assert "?px=" not in js
    assert "'?strip=1\"" in js
    # metadata range reads do not queue thumbnail generation
    assert 'request.args.get("warm") != "0"' in server


def test_viewer_open_direct_raster_and_parallel_probes():
    """Direct original only when known to fit display size: large
    originals + neighbor preloads regressed loading on WebKitGTK
    (warm display copy decodes ~2.5x faster); probes race."""
    script = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
    assert "function viewerStageUrl" in script
    assert "viewerDirectRaster" in script
    assert "const firstPromise = preloadViewerRaster(stageUrl);" in script
    assert "const pixelsPromise = fetchViewerPixels" in script
    assert "const animated = await sniffPromise;" in script
    # hover + neighbor preload warm the same stage URL the open uses
    assert script.count("viewerStageUrl(") >= 4
    # size gate: large/unknown dims take the display copy
    assert "Math.max(Number(width), Number(height)) <= 2560" in script
    assert "img.width, img.height" in script


def test_filmstrip_dragend_and_hover_unblur():
    """Native drag-out must not strand the strip open; rating blur
    clears on hover like gallery cards (Hanekawa 2026-12-31)."""
    js = (ROOT / "web/js/filmstrip.js").read_text(encoding="utf-8")
    css = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
    assert "addEventListener('dragend'" in js
    assert "_filmstrip.drag = null;" in js
    assert ".filmstrip-cell.is-nsfw:hover img" in css
    assert ".filmstrip-cell.is-nsfw:focus-visible img" in css
