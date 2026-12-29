"""Cycle 43: deterministic gallery order + Pixiv token mask wiring."""
from pathlib import Path

from core.gallery_order import sort_gallery_images

ROOT = Path(__file__).resolve().parents[1]


def _ts(img):
    return img.get("ts", 0)


def _rows():
    return [
        {"id": "b", "filepath": "/g/b.jpg", "ts": 100},
        {"id": "a", "filepath": "/g/a.jpg", "ts": 100},
        {"id": "c", "filepath": "/g/c.jpg", "ts": 50},
        {"id": "d", "filepath": "/g/d.jpg"},  # missing ts -> 0
    ]


def test_equal_timestamps_order_is_input_independent():
    for sort_by in ("newest", "oldest", "favourites"):
        forward = [r["id"] for r in sort_gallery_images(_rows(), sort_by, _ts)]
        backward = [r["id"] for r in
                    sort_gallery_images(list(reversed(_rows())), sort_by, _ts)]
        assert forward == backward, sort_by


def test_newest_oldest_and_favourites_first():
    newest = [r["id"] for r in sort_gallery_images(_rows(), "newest", _ts)]
    assert newest == ["b", "a", "c", "d"]
    oldest = [r["id"] for r in sort_gallery_images(_rows(), "oldest", _ts)]
    assert oldest == ["d", "c", "a", "b"]
    rows = _rows()
    rows[2]["favourite"] = True
    fav = [r["id"] for r in sort_gallery_images(rows, "whatever", _ts)]
    assert fav[0] == "c"
    assert fav[1:] == ["d", "a", "b"]


def test_wiring_and_pixiv_token_mask():
    src = (ROOT / "Rems_Dl.py").read_text(encoding="utf-8")
    assert "from core.gallery_order import sort_gallery_images" in src
    assert "sort_gallery_images(images, sort_by, _image_timestamp)" in src
    # OAuth completion must not echo the real refresh token to the page.
    assert '"refresh_token": _SETTINGS_MASK' in src
    assert '"refresh_token": refresh_token}' not in src
