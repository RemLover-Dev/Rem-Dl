"""Cycle 54: gsbooru/pixiv rating fail-closed, ext forcing, payload guards."""
import asyncio
import io
import zipfile
from types import SimpleNamespace

import pytest

from workers import INVALID_RATING
from workers.gsbooru import GsbooruWorker
from workers.pixiv import PixivAppAPI, PixivWorker, _allowed_x_restrict, _encode_ugoira

NET_CONFIG = {
    "anti_ban_pause": 0.0,
    "download_retries": 1,
    "use_proxy": False,
    "api_timeout": 5,
}


@pytest.fixture
def master(tmp_path, monkeypatch):
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    return tmp_path


# --- gsbooru rating parsing -------------------------------------------------

def test_gsbooru_duplicate_rating_does_not_become_all(master):
    # rating:s x3 used to inflate len(codes) to 3 = no filter at all
    w = GsbooruWorker("rem", 10, "rating:s rating:s rating:s", [], NET_CONFIG)
    assert w.filter_code == "s"
    assert w.filter_words == {"sensitive"}


def test_gsbooru_invalid_rating_fails_closed(master):
    w = GsbooruWorker("rem", 10, "rating:bogus", [], NET_CONFIG)
    assert w.filter_code == ""
    assert w.filter_words == {INVALID_RATING}
    assert w.rating_display == "Invalid"


def test_gsbooru_comma_and_case_rating(master):
    w = GsbooruWorker("rem", 10, "Rating:G,rating:g", [], NET_CONFIG)
    assert w.filter_code == "g"
    assert w.filter_words == {"general"}


def test_gsbooru_all_three_keeps_client_filter(master):
    w = GsbooruWorker("rem", 10, "rating:g rating:s rating:q", [], NET_CONFIG)
    assert w.filter_code == ""
    # explicit (rating=3) is not in the set, so it cannot leak
    assert w.filter_words == {"general", "sensitive", "questionable"}


def test_gsbooru_non_list_exclusions_and_non_str_tag(master):
    w = GsbooruWorker(None, 10, "", "junk", NET_CONFIG)
    assert w.exclusions == []
    assert w.original_tag == ""


# --- gsbooru scraper: ext forcing, id-less, bool rating, repeated page ------

def _gsbooru_scrape(master, rating, pages):
    w = GsbooruWorker("solo", 10, rating, [], NET_CONFIG)
    calls = {"api": 0, "enqueued": []}

    async def fake_api(params, url=None):
        calls["api"] += 1
        return pages[min(calls["api"] - 1, len(pages) - 1)]

    async def fake_enqueue(url, filepath, filename, *a, **k):
        calls["enqueued"].append(filename)
        return True

    async def noop(*a, **k):
        return None

    w._api_get = fake_api
    w.enqueue_download = fake_enqueue
    w._fetch_tag_types = noop
    w._sleep_or_stop = noop
    w.download_queue = None
    asyncio.run(w.scraper_task())
    return w, calls


def test_gsbooru_ext_forced_and_bad_posts_skipped(master):
    posts = [
        # basename says .php, validated file_ext says jpg -> saved as .jpg
        {"id": 1, "rating": 0, "file_url": "https://x/evil.php?token=.exe",
         "file_ext": "jpg", "tag_string": "solo"},
        # id-less: would collide on gsbooru_None.jpg
        {"rating": 0, "file_url": "https://x/a.jpg", "file_ext": "jpg",
         "tag_string": "solo"},
        # bool rating is not rating 1/0
        {"id": 3, "rating": True, "file_url": "https://x/b.jpg",
         "file_ext": "jpg", "tag_string": "solo"},
        # non-str file_url / tag_string must not crash
        {"id": 4, "rating": 0, "file_url": ["https://x/c.jpg"],
         "file_ext": "jpg", "tag_string": ["solo"]},
        "not-a-dict",
    ]
    _, calls = _gsbooru_scrape(
        master, "rating:g", [{"posts": posts, "total_pages": 1}])
    assert calls["enqueued"] == ["evil.jpg"]


def test_gsbooru_repeated_page_stops(master):
    page = {"posts": [{"id": 1, "rating": 0, "file_url": "https://x/a.jpg",
                       "file_ext": "jpg", "tag_string": "solo"}],
            "total_pages": "junk"}  # non-int total_pages ignored, sig guard stops
    _, calls = _gsbooru_scrape(master, "", [page, page, page])
    assert calls["api"] == 2
    assert calls["enqueued"] == ["a.jpg"]


def test_gsbooru_posts_not_list(master):
    _, calls = _gsbooru_scrape(master, "", [{"posts": {"id": 1}}])
    assert calls["enqueued"] == []


# --- gsbooru tag absent/failed ----------------------------------------------

def test_gsbooru_tag_absent_and_uncacheable_not_refetched(master):
    w = GsbooruWorker("solo", 10, "", [], NET_CONFIG)
    w.tag_cache = {}
    calls = []

    async def fake_throttled(params_list):
        calls.append(params_list)
        if any("tag_string" in p and p["tag_string"].endswith("*")
               for p in params_list):
            return [{"tags": [
                {"name": "known_tag", "type": 1},
                {"name": "weird_tag", "type": True},   # bool type: no cache
                {"name": 42, "type": 1},               # non-str name
                "junk",
            ]}] * len(params_list)
        return [{"tags": []}] * len(params_list)  # exact: genuinely absent

    w._throttled_get = fake_throttled
    tags = ["known_tag", "weird_tag", "absent_tag"]
    asyncio.run(w._fetch_tag_types_impl(tags))
    assert w.tag_cache == {"known_tag": "artist"}
    assert "weird_tag" in w._absent_tags
    assert "absent_tag" in w._absent_tags
    n = len(calls)
    asyncio.run(w._fetch_tag_types_impl(tags))
    assert len(calls) == n  # no refetch storm


def test_gsbooru_tag_failure_marks_failed(master):
    w = GsbooruWorker("solo", 10, "", [], NET_CONFIG)
    w.tag_cache = {}
    calls = []

    async def fake_throttled(params_list):
        calls.append(params_list)
        return [None] * len(params_list)

    w._throttled_get = fake_throttled
    asyncio.run(w._fetch_tag_types_impl(["some_tag"]))
    assert "some_tag" in w._failed_tags
    asyncio.run(w._fetch_tag_types_impl(["some_tag"]))
    assert len(calls) == 1


# --- pixiv rating parsing ----------------------------------------------------

def test_pixiv_rating_parsing():
    assert _allowed_x_restrict("") == {0, 1, 2}
    assert _allowed_x_restrict(None) == {0, 1, 2}
    assert _allowed_x_restrict("rating:g") == {0}
    assert _allowed_x_restrict("rating:g ") == {0}       # trailing space
    assert _allowed_x_restrict("rating:s") == {0}        # watcher mapping
    assert _allowed_x_restrict("rating:q") == {1}
    assert _allowed_x_restrict("rating:r18") == {1}
    assert _allowed_x_restrict("rating:e") == {1, 2}
    assert _allowed_x_restrict("rating:r18g") == {2}
    assert _allowed_x_restrict("rating:g rating:r18") == {0, 1}   # union
    assert _allowed_x_restrict("rating:g,rating:r18g") == {0, 2}
    assert _allowed_x_restrict("rating:bogus") == set()  # fail closed
    assert _allowed_x_restrict("bogus") == set()


def _pixiv_work(**over):
    work = {"id": 7, "x_restrict": 0, "tags": [{"name": "solo"}],
            "user": {"id": 1, "name": "artist"},
            "meta_single_page": {"original_image_url": "https://x/7.jpg"}}
    work.update(over)
    return work


def _pixiv_worker(master, rating="", exclusions=None, **net):
    cfg = {**NET_CONFIG, **net}
    w = PixivWorker("artworks:1", 10, rating, exclusions or [], cfg)
    w.captured = []

    async def fake_enqueue(url, filepath, filename, *a, **k):
        w.captured.append((url, filename, k.get("rating")))
        return True

    w.enqueue_download = fake_enqueue
    return w


def test_pixiv_missing_or_bool_x_restrict_skipped(master):
    w = _pixiv_worker(master)
    work = _pixiv_work()
    del work["x_restrict"]
    assert asyncio.run(w._process_work(work)) == 0
    assert asyncio.run(w._process_work(_pixiv_work(x_restrict=True))) == 0
    assert asyncio.run(w._process_work(_pixiv_work(x_restrict=9))) == 0
    assert asyncio.run(w._process_work("not-a-dict")) == 0
    assert w.captured == []


def test_pixiv_invalid_rating_matches_nothing(master):
    w = _pixiv_worker(master, rating="rating:bogus")
    assert asyncio.run(w._process_work(_pixiv_work(x_restrict=0))) == 0


def test_pixiv_multi_rating_union(master):
    w = _pixiv_worker(master, rating="rating:g rating:r18 ")
    assert asyncio.run(w._process_work(_pixiv_work(x_restrict=1))) == 1
    assert w.captured[0][2] == "questionable"
    assert asyncio.run(w._process_work(_pixiv_work(x_restrict=2))) == 0


# --- pixiv ext allowlist / payload guards ------------------------------------

def test_pixiv_extract_files_ext_and_guards(master):
    w = _pixiv_worker(master)
    assert w._extract_files(_pixiv_work(
        meta_single_page={"original_image_url": "https://x/7.PNG?token=.php"}),
    ) == [{"url": "https://x/7.PNG?token=.php", "ext": "png", "num": 0}]
    assert w._extract_files(_pixiv_work(
        meta_single_page={"original_image_url": "https://x/7.php"})) == []
    assert w._extract_files(_pixiv_work(
        meta_single_page={"original_image_url": "https://x/7.mp4"})) == []
    assert w._extract_files({"meta_pages": "junk",
                             "meta_single_page": ["junk"],
                             "image_urls": "junk"}) == []
    assert w._extract_files({"meta_pages": [
        "junk", {"image_urls": "junk"},
        {"image_urls": {"original": 42}},
        {"image_urls": {"original": "https://x/a.webp#frag=.php"}},
        {"image_urls": {"original": "https://x/b.zip"}},
    ]}) == [{"url": "https://x/a.webp#frag=.php", "ext": "webp", "num": 0}]


def test_pixiv_malformed_tags_and_user(master):
    w = _pixiv_worker(master)
    work = _pixiv_work(tags="junk", user="junk")
    assert asyncio.run(w._process_work(work)) == 1
    work = _pixiv_work(tags=[{"name": 1}, "x", {"name": "ok"}], user={"id": 1, "name": 5})
    assert asyncio.run(w._process_work(work)) == 1


def test_pixiv_gif_exclusion(master):
    w = _pixiv_worker(master, exclusions=["-gif"])
    work = _pixiv_work(
        meta_single_page={"original_image_url": "https://x/7.gif"})
    assert asyncio.run(w._process_work(work)) == 0


def test_pixiv_verify_and_proxy_guards(master):
    w = _pixiv_worker(master, verify_tls="false", use_proxy=True, proxy_url="")
    assert w.api_session.verify is False
    assert not w.api_session.proxies
    w = _pixiv_worker(master, verify_tls="junk", use_proxy=True, proxy_url=42)
    assert w.api_session.verify is True  # junk falls back to verifying
    assert not w.api_session.proxies


# --- pixiv next_url whitelist -------------------------------------------------

def test_pixiv_next_url_whitelist(master):
    w = _pixiv_worker(master)
    pages = [
        {"illusts": [_pixiv_work(), "junk", None],
         "next_url": "https://app-api.pixiv.net/v1/user/illusts"
                     "?user_id=999&offset=30&evil=1"},
        {"illusts": [], "next_url": 42},
    ]
    calls = []

    def fake_call(endpoint, params):
        calls.append(dict(params))
        return pages.pop(0)

    w._api = SimpleNamespace(_call=fake_call)
    asyncio.run(w.scraper_task())
    assert calls[0] == {"user_id": "1"}
    assert calls[1] == {"user_id": "1", "offset": "30"}


# --- pixiv login guards --------------------------------------------------------

def test_pixiv_login_guards_and_no_body_log():
    logs, seen = [], {}

    class Resp:
        status_code = 500
        text = "SECRET-BODY"

        def json(self):
            return {}

    class Session:
        headers = {}

        def post(self, url, **k):
            seen.update(k)
            return Resp()

    api = PixivAppAPI(Session(), logs.append, "refresh")
    with pytest.raises(ValueError):
        api.login()
    assert seen["allow_redirects"] is False
    assert not any("SECRET-BODY" in m for m in logs)


def test_pixiv_login_malformed_payload():
    class Resp:
        status_code = 200

        def json(self):
            return {"response": {"user": "junk"}}  # no access_token

    class Session:
        headers = {}

        def post(self, url, **k):
            return Resp()

    api = PixivAppAPI(Session(), lambda m: None, "refresh")
    with pytest.raises(ValueError):
        api.login()


# --- ugoira dupe / encode guards ----------------------------------------------

def test_pixiv_ugoira_existing_gif_untouched(master, tmp_path):
    w = _pixiv_worker(master)
    gif = tmp_path / "7.gif"
    gif.write_bytes(b"GOOD-GIF")
    w._api = SimpleNamespace(
        ugoira_meta=lambda wid: (_ for _ in ()).throw(AssertionError("fetched")))
    assert asyncio.run(
        w._process_ugoira(7, [], [], str(tmp_path), "safe")) is False
    assert gif.read_bytes() == b"GOOD-GIF"


def test_encode_ugoira_malformed_frames(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("0.png", b"not-an-image")
    resp = SimpleNamespace(content=buf.getvalue())
    out = str(tmp_path / "a.gif")
    assert _encode_ugoira(resp, "junk", out) is False
    assert _encode_ugoira(resp, [None, {"file": 42}, {"file": "0.png"}], out) is False
