"""Filtered history_page (SQL prefilter + exact haystack) semantics."""
from core.gallery_store import GalleryStore


def _store(tmp_path):
    s = GalleryStore(db_path=str(tmp_path / "g.db"),
                     gallery_json=str(tmp_path / "gallery.json"),
                     history_json=str(tmp_path / "image_history.json"))
    s.history_insert({"site": "gelbooru", "filename": "a.png",
                      "filepath": "gelbooru/a.png",
                      "tags": {"tag": ["red_eyes", ">_<"]},
                      "downloaded_at": 1000.0})
    s.history_insert({"site": "danbooru", "filename": "b.png",
                      "filepath": "danbooru/b.png",
                      "tags": {"tag": ["blue_hair"]},
                      "downloaded_at": 2000.0})
    s.history_insert({"site": "gelbooru", "filename": "c.png",
                      "filepath": "gelbooru/c.png",
                      "tags": {"tag": ["red_scales"]},
                      "downloaded_at": 3000.0})
    return s


def test_space_term_matches_underscore_tag(tmp_path):
    rows, total = _store(tmp_path).history_page(10, 0, terms=["red eyes"])
    assert total == 1
    assert rows[0]["filename"] == "a.png"


def test_emoticon_term_matches_verbatim(tmp_path):
    rows, total = _store(tmp_path).history_page(10, 0, terms=["> <"])  # route-normalized: _ becomes space
    assert total == 1
    assert rows[0]["filename"] == "a.png"


def test_escaped_emoticon_spelling_matches(tmp_path):
    s = _store(tmp_path)
    s.history_insert({"site": "gelbooru", "filename": "d.png",
                      "filepath": "gelbooru/d.png",
                      "tags": {"tag": [r">_\u003c"]},
                      "downloaded_at": 4000.0})
    rows, total = s.history_page(10, 0, terms=["> <"])  # route-normalized: _ becomes space
    assert total == 2
    assert {r["filename"] for r in rows} == {"a.png", "d.png"}


def test_date_bound_and_paging_still_work(tmp_path):
    s = _store(tmp_path)
    rows, total = s.history_page(1, 0, terms=["red"], from_ts=1500)
    assert total == 1  # only c.png (red_scales, ts 3000) is >= 1500 with "red"
    assert rows[0]["filename"] == "c.png"
    rows, total = s.history_page(10, 0, terms=["red"])
    assert total == 2
