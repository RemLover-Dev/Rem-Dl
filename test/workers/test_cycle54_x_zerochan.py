"""Cycle54: X ext/cookie/stitch guards + Zerochan excludes/ext/items guards."""
import asyncio
import io

import pytest
from PIL import Image

pytestmark = pytest.mark.usefixtures("bypass_access_guard")

from workers.x_twitter import XWorker, stitch_strips
from workers.zerochan import (ZerochanWorker, _allowed_img_url, _derive_img_url,
                             parse_zerochan_subtags, parse_zerochan_tags)

NET = {"anti_ban_pause": 0}


def _zero_worker(tmp_path, monkeypatch, tag="Touhou -male, -Mob Cap"):
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    w = ZerochanWorker(tag, 0, dict(NET))
    w.proxy = "http://127.0.0.1:9"  # validated redirects: no live DNS
    w.log = lambda *_a: None
    w.download_queue = asyncio.Queue()
    return w


# --- X: orig_photo_url ext allowlist + fragment ---

@pytest.mark.parametrize("url", [
    "https://pbs.twimg.com/media/AbC.exe?name=orig",
    "https://pbs.twimg.com/media/AbC.svg",
    "https://pbs.twimg.com/media/AbC.html",
    "https://pbs.twimg.com/media/AbC?format=exe&name=small",
    "https://pbs.twimg.com/media/AbC?format=svg#frag",
    "",
    None,
])
def test_orig_photo_url_rejects_non_photo(url):
    assert XWorker.orig_photo_url(url) == (None, None)


def test_orig_photo_url_strips_fragment():
    ext, url = XWorker.orig_photo_url(
        "https://pbs.twimg.com/media/AbC.jpg?name=900x900#evil.exe")
    assert ext == "jpg"
    assert url == "https://pbs.twimg.com/media/AbC.jpg?name=orig"
    ext, url = XWorker.orig_photo_url(
        "https://pbs.twimg.com/media/AbC?format=webp#x")
    assert (ext, url) == ("webp", "https://pbs.twimg.com/media/AbC.webp?name=orig")


# --- X: handle validation ---

@pytest.mark.parametrize("raw", ["ab cd", "a" * 16, "rem/media", "rem!", None, 123])
def test_normalize_handle_rejects_invalid(raw):
    assert XWorker.normalize_handle(raw) == ""


def test_normalize_handle_keeps_valid():
    assert XWorker.normalize_handle("@rem_1") == "rem_1"
    assert XWorker.normalize_handle("https://x.com/rem_1/media") == "rem_1"


# --- X: cookie domain/name filtering ---

def test_cookie_netscape_keeps_only_x_auth_and_ct0():
    val = (
        ".x.com\tTRUE\t/\tTRUE\t1900000000\tauth_token\tabc\n"
        ".twitter.com\tTRUE\t/\tTRUE\t1900000000\tct0\tdef\n"
        ".x.com\tTRUE\t/\tTRUE\t1900000000\tguest_id\tghi\n"
        "evil.example\tTRUE\t/\tTRUE\t1900000000\tauth_token\tzzz\n"
        "notx.com\tTRUE\t/\tTRUE\t1900000000\tct0\tyyy\n")
    assert XWorker.load_cookie_string(val) == "auth_token=abc; ct0=def"


def test_cookie_json_keeps_only_x_auth_and_ct0():
    val = ('[{"name":"auth_token","value":"abc","domain":".x.com"},'
           '{"name":"ct0","value":"def","domain":"twitter.com"},'
           '{"name":"session","value":"zzz","domain":".x.com"},'
           '{"name":"auth_token","value":"evil","domain":"evil.example"}]')
    assert XWorker.load_cookie_string(val) == "auth_token=abc; ct0=def"


def test_cookie_raw_header_drops_extras_and_non_str():
    assert XWorker.load_cookie_string(
        "guest_id=g; auth_token=abc; ct0=def") == "auth_token=abc; ct0=def"
    assert XWorker.load_cookie_string(None) == ""
    assert XWorker.load_cookie_string(123) == ""
    assert XWorker.auth_mode({"x_cookies": 123}) == "none"


def test_build_tags_skips_non_str():
    tweet = type("T", (), {"hashtags": ["Rem", 42, None, "#Anime"]})()
    assert XWorker.build_tags(tweet) == ["rem", "anime"]


# --- X: stitch constant-edge reject ---

def _jpeg(im):
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def test_stitch_rejects_near_constant_edge():
    # horizontal-only gradient: seam diff is tiny, but each edge column is
    # constant, so the match proves nothing (any solid border would pass)
    im = Image.new("RGB", (200, 120))
    px = im.load()
    for y in range(120):
        for x in range(200):
            px[x, y] = (x, x, x)
    blobs = [_jpeg(im.crop((0, 0, 100, 120))), _jpeg(im.crop((100, 0, 200, 120)))]
    assert stitch_strips(blobs) is None


def test_stitch_rejects_garbage_blobs():
    assert stitch_strips([b"nope", b"also nope"]) is None
    assert stitch_strips([None, None]) is None


# --- Zerochan: excludes stripped from search, kept locally ---

def test_zerochan_excludes_stripped_from_encoded_tag(tmp_path, monkeypatch):
    w = _zero_worker(tmp_path, monkeypatch)
    assert w.encoded_tag == "Touhou"
    assert w.exclude_tags == {"male", "mob cap"}
    assert w._is_excluded(["Theme:Male"])
    assert w._is_excluded(["Mob Cap"])
    assert w._is_excluded(["mob_cap"])
    assert not w._is_excluded(["Female", "Touhou"])
    assert w._post_excluded({"tags": ["Solo", "Male"]})


def test_zerochan_enqueue_drops_categorized_exclude(tmp_path, monkeypatch):
    w = _zero_worker(tmp_path, monkeypatch, tag="Touhou -male")
    post = {
        "id": 123,
        "file_url": "https://static.zerochan.net/Touhou.full.123.jpg",
        "tags": ["Female"],
        "page_html": ('<ul id="tags"><li class="theme" data-tag="Male">'
                      "</li></ul>"),
    }
    assert asyncio.run(w._enqueue_post_dict(post)) is False
    assert len(w.download_queue._queue) == 0


def test_zerochan_unknown_category_falls_back_to_general(tmp_path, monkeypatch):
    w = _zero_worker(tmp_path, monkeypatch, tag="Touhou")
    post = {
        "id": 124,
        "file_url": "https://static.zerochan.net/Touhou.full.124.jpg",
        "tags": ["Female"],
        "page_html": ('<ul id="tags">'
                      '<li class="brandnew" data-tag="Sparkles"></li>'
                      '<li class="character" data-tag="Remilia"></li></ul>'),
    }
    assert asyncio.run(w._enqueue_post_dict(post)) is True
    item = w.download_queue._queue[0]
    assert item[3] == ["Sparkles"]  # tags_list
    assert item[6] == ["Remilia"]  # characters


# --- Zerochan: ext allowlist ---

@pytest.mark.parametrize("url,ok", [
    ("https://static.zerochan.net/x.full.1.jpg", True),
    ("https://static.zerochan.net/x.full.1.png?dl=1", True),
    ("https://static.zerochan.net/x.full.1.gif#frag", True),
    ("https://static.zerochan.net/x.full.1.exe", False),
    ("https://static.zerochan.net/x.full.1.html", False),
    ("https://static.zerochan.net/x.full.1.mp4", False),
    ("https://static.zerochan.net/x.exe?y=.jpg", False),
    ("https://static.zerochan.net/noext", False),
    (None, False),
])
def test_zerochan_ext_allowlist(url, ok):
    assert (_allowed_img_url(url) is not None) is ok


def test_zerochan_derive_skips_disallowed_candidate():
    assert _derive_img_url({"full": "https://static.zerochan.net/x.exe",
                            "thumb": "https://static.zerochan.net/x.thumb.1.jpg"}) \
        == "https://static.zerochan.net/x.1.jpg"
    assert _derive_img_url({"full": "https://static.zerochan.net/x.html"}) is None
    assert _derive_img_url("junk") is None


# --- Zerochan: JSON items shape guard ---

class _Resp:
    def __init__(self, body):
        self.status_code = 200
        self.content = body.encode()
        self.text = body
        self.headers = {}


class _Session:
    def __init__(self, body):
        self.resp = _Resp(body)

    def get(self, url, **kw):
        return self.resp


@pytest.mark.parametrize("body,expected", [
    ('{"items": [{"id": 1}, "junk", 42, null]}', ([{"id": 1}], True)),
    ('{"items": {"id": 1}}', ([], False)),
    ('{"items": "nope"}', ([], False)),
    ('[1, 2]', ([], False)),
])
def test_zerochan_items_guard(tmp_path, monkeypatch, body, expected):
    w = _zero_worker(tmp_path, monkeypatch, tag="Touhou")
    monkeypatch.setattr(w, "_ensure_curl_session", lambda: _Session(body))
    assert asyncio.run(w._curl_json_enumerate(page=1)) == expected


def test_zerochan_pid_must_be_digits(tmp_path, monkeypatch):
    w = _zero_worker(tmp_path, monkeypatch, tag="Touhou")
    assert asyncio.run(w._fetch_post_page("../login")) == ("", "")
    assert asyncio.run(w._probe_static_url("1;evil")) is None


def test_zerochan_empty_tag_aborts(tmp_path, monkeypatch):
    w = _zero_worker(tmp_path, monkeypatch, tag="   ")
    logs = []
    w.log = logs.append
    asyncio.run(w.scraper_task())
    assert any("Enter a tag" in m for m in logs)


def test_zerochan_tag_parse_slices_block_and_keeps_result():
    filler = "<div><p>nav filler</p></div>" * 500
    html = (filler + '<ul id="tags">'
            '<li class="character primary" data-tag="Kafka"></li>'
            '<li class="copyright" data-tag="Honkai"></li></ul>' + filler)
    assert parse_zerochan_tags(html) == [
        {"tag": "Kafka", "category": "character", "primary": True,
         "favorite": False},
        {"tag": "Honkai", "category": "copyright", "primary": False,
         "favorite": False},
    ]
    assert parse_zerochan_tags("<html>no tags here</html>") == []


def test_zerochan_subtag_parse_slices_carousel_and_keeps_result():
    filler = "<div><p>nav filler</p></div>" * 500
    html = (filler + '<section class="carousel thumbs"><ul>'
            '<li><a href="/Reze+%28Default+Outfit%29" title="235 entries">'
            '<div class="thumb" data-src="t.jpg"></div>'
            '<p class="outfit">Default Outfit</p></a><i>235</i></li>'
            "</ul></section>" + filler)
    got = parse_zerochan_subtags(html)
    assert len(got) == 1
    assert got[0]["name"] == "Reze (Default Outfit)"
    assert got[0]["count"] == 235
    assert parse_zerochan_subtags("<html>nothing</html>") == []
