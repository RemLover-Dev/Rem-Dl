import asyncio
import hashlib
import os

import pytest

import workers.anime_dl as anime_mod
import workers.eshuushuu as eshuu_mod
from workers.anime_dl import (
    AnimeDlWorker,
    _detail_tags,
    _dl_url,
    _exclude_norm,
    _norm_ext as anime_ext,
    _valid_post_id,
)
from workers.eshuushuu import EShuushuuWorker, _norm_ext as eshuu_ext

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


class Resp:
    def __init__(self, status_code=200, payload=None, text="", url=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.url = url
        self.headers = {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code != 200:
            raise RuntimeError(f"HTTP {self.status_code}")

    def close(self):
        pass


# --- anime_dl helpers -------------------------------------------------------

@pytest.mark.parametrize("file_url,ext", [
    ("123/pic.jpg", "jpg"),
    ("123/pic.JPG?dl=1", "jpg"),
    ("123/pic.png#frag", "png"),
    ("123/pic.webm?x=.exe", "webm"),
    ("123/pic.exe", ""),
    ("123/pic.svg", ""),
    ("123/pic.html?x=.jpg", ""),
    ("123/pic.avif", ""),  # watcher preview format only, not a download ext
    ("123/noext", ""),
    ("", ""),
])
def test_anime_norm_ext(file_url, ext):
    assert anime_ext(file_url) == ext


def test_anime_dl_url_quotes_path_keeps_query():
    assert _dl_url("a b/pic 1.jpg?tok=x") == (
        "https://api.anime-pictures.net/pictures/download_image/"
        "a%20b/pic%201.jpg?tok=x")
    assert _dl_url("/a/b.jpg#frag").endswith("/a/b.jpg")


@pytest.mark.parametrize("pid,ok", [
    (1, True), ("42", True), (True, False), (1.5, False),
    ("1/../2", False), (None, False), ("", False),
])
def test_anime_valid_post_id(pid, ok):
    assert _valid_post_id(pid) is ok


def test_anime_detail_tags_malformed_levels():
    names, artists, *_ = _detail_tags({"tags": "junk"})
    assert names == [] and artists == []
    detail = {"tags": [
        "junk",
        {"tag": "junk"},
        {"tag": {"tag": 42, "type": 4}},
        {"tag": {"tag": "some_artist", "type": 4}},
        {"tag": {"tag": "solo", "type": 0}},
        {"nope": {}},
    ]}
    names, artists, characters, copyrights, metadata, general = \
        _detail_tags(detail)
    assert artists == ["some artist"]
    assert general == ["solo"]
    assert sorted(names) == ["solo", "some artist"]


def test_anime_double_dash_exclusion_and_whitespace_norm(master):
    w = AnimeDlWorker("rem --explicit", 10, NET_CONFIG,
                      exclusions=["--long  hair"])
    assert w.tag == "rem"
    assert w._excluded(["explicit"]) is True
    assert w._excluded(["long_hair"]) is True
    assert _exclude_norm("a\t b_c") == "a b c"


def test_anime_exclusions_fail_closed_without_tags(master):
    w = AnimeDlWorker("rem -explicit", 10, NET_CONFIG)
    assert w._excluded([]) is True
    assert w._excluded(["solo"]) is False
    w2 = AnimeDlWorker("rem", 10, NET_CONFIG)
    assert w2._excluded([]) is False


def test_anime_exclusion_only_aborts_scraper(master):
    w = AnimeDlWorker("-explicit", 10, NET_CONFIG)
    logs = []
    w.log = logs.append
    asyncio.run(w.scraper_task())
    assert w.curl_session is None  # never even opened a session
    assert any("whole feed" in m for m in logs)


def _anime_scraper(monkeypatch, list_resps, details, tag="rem",
                   exclusions=None):
    """Worker wired to a fake curl session; returns (w, enqueued, calls, sleeps)."""
    calls, enqueued, sleeps = [], [], []

    class FakeSession:
        impersonate = None
        proxies = None

        class cookies:
            @staticmethod
            def set(*a, **k):
                pass

        def get(self, url, params=None, timeout=None):
            calls.append(url)
            if url.endswith("/tags"):
                return Resp(404)
            if url.endswith("/posts"):
                status, payload = list_resps.pop(0)
                return Resp(status, payload)
            pid = url.rsplit("/", 1)[-1]
            return Resp(200, details[int(pid)])

    monkeypatch.setattr(anime_mod.curl_requests, "Session", FakeSession)
    monkeypatch.setattr(anime_mod, "_rate_limit_session", lambda s: s)
    w = AnimeDlWorker(tag, 10, NET_CONFIG, exclusions=exclusions)
    w.log = lambda m: None

    async def fake_enqueue(url, filepath, filename, *a, **k):
        enqueued.append((url, filename, k.get("source_md5")))
        return True

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    w.enqueue_download = fake_enqueue
    w._sleep_or_stop = fake_sleep
    return w, enqueued, calls, sleeps


def test_anime_list_transient_retries(master, monkeypatch):
    w, enqueued, calls, sleeps = _anime_scraper(monkeypatch, [
        (429, None), (503, None), (200, {"posts": [], "posts_count": 0}),
    ], {})
    asyncio.run(w.scraper_task())
    assert sleeps[:2] == [30, 5]
    assert enqueued == []


def test_anime_list_malformed_payload_breaks(master, monkeypatch):
    for payload in (["junk"], {"posts": {"x": 1}}, {"posts": "junk"}):
        w, enqueued, calls, sleeps = _anime_scraper(
            monkeypatch, [(200, payload)], {})
        asyncio.run(w.scraper_task())
        assert enqueued == []


def test_anime_detail_guards_skip_bad_posts(master, monkeypatch):
    details = {
        1: {"id": 1, "file_url": "a/pic.exe", "tags": []},
        3: {"id": 999, "file_url": "a/pic.jpg", "tags": []},  # id mismatch
        4: {"id": 4, "file_url": "a b/pic.JPG?tok=1#frag",
            "md5": "a" * 32,
            "tags": ["junk", {"tag": {"tag": "solo", "type": 0}}]},
    }
    w, enqueued, calls, sleeps = _anime_scraper(monkeypatch, [
        (200, {"posts": [{"id": 1}, {"id": "2/../evil"}, {"id": True},
                         {"id": 3}, {"id": 4}, "junk"],
               "posts_count": True}),
        (200, {"posts": [], "posts_count": 0}),
    ], details)
    asyncio.run(w.scraper_task())
    assert len(enqueued) == 1
    url, filename, md5 = enqueued[0]
    assert url.endswith("/a%20b/pic.JPG?tok=1")
    assert filename.endswith("_4.jpg")
    assert md5 == "a" * 32
    detail_calls = [c for c in calls if "/posts/" in c]
    assert sorted(c.rsplit("/", 1)[-1] for c in detail_calls) == ["1", "3", "4"]


def test_anime_unreadable_tags_fail_closed_in_scraper(master, monkeypatch):
    details = {1: {"id": 1, "file_url": "a/pic.jpg", "tags": "junk"}}
    w, enqueued, calls, sleeps = _anime_scraper(monkeypatch, [
        (200, {"posts": [{"id": 1}], "posts_count": 1}),
        (200, {"posts": [], "posts_count": 0}),
    ], details, exclusions=["-explicit"])
    asyncio.run(w.scraper_task())
    assert enqueued == []


def _anime_download_worker(master, payload, headers):
    w = AnimeDlWorker("rem", 10, NET_CONFIG)
    w.log = lambda m: None
    w.enqueued_count = 1

    class DlResp(Resp):
        def iter_content(self):
            yield payload

    resp = DlResp(200)
    resp.headers = headers
    w.curl_session = type("CS", (), {"get": lambda self, *a, **k: resp})()
    return w


def test_anime_download_truncated_body_fails(master):
    payload = b"x" * 2000
    w = _anime_download_worker(master, payload,
                               {"Content-Length": str(len(payload) + 5)})
    fp = os.path.join(w.tag_dir, "img.jpg")
    ok = asyncio.run(w._async_download_file(
        "http://example.com/img.jpg", fp, "img.jpg", [], []))
    assert ok is False
    assert w.failed_count == 1
    assert not os.path.exists(fp)
    assert not os.path.exists(fp + ".part")


def test_anime_download_md5_mismatch_fails(master):
    payload = b"x" * 2000
    w = _anime_download_worker(master, payload,
                               {"Content-Length": str(len(payload))})
    w._expected_md5["img.jpg"] = "0" * 32
    fp = os.path.join(w.tag_dir, "img.jpg")
    ok = asyncio.run(w._async_download_file(
        "http://example.com/img.jpg", fp, "img.jpg", [], []))
    assert ok is False
    assert not os.path.exists(fp)


def test_anime_download_encoded_body_skips_length_check(master, monkeypatch):
    payload = b"x" * 2000
    w = _anime_download_worker(master, payload, {
        "Content-Length": "9999", "Content-Encoding": "gzip"})
    w._expected_md5["img.jpg"] = hashlib.md5(payload).hexdigest()
    monkeypatch.setattr(anime_mod, "check_duplicate", lambda *a, **k: None)

    async def fake_finish(*a, **k):
        return True

    w._finish_download = fake_finish
    fp = os.path.join(w.tag_dir, "img.jpg")
    ok = asyncio.run(w._async_download_file(
        "http://example.com/img.jpg", fp, "img.jpg", [], []))
    assert ok is True
    assert os.path.exists(fp)


# --- eshuushuu --------------------------------------------------------------

@pytest.mark.parametrize("ext,ok", [
    ("jpg", "jpg"), ("JPG", "jpg"), (".png", "png"),
    ("mp4?dl=1", "mp4"), ("gif#frag", "gif"),
    ("zip", ""), ("svg", ""), ("exe", ""), ("", ""), (None, ""),
])
def test_eshuu_norm_ext(ext, ok):
    assert eshuu_ext(ext) == ok


def _eshuu(monkeypatch, tag="solo", exclusions=None, user_id="",
           net_config=None):
    monkeypatch.setattr(EShuushuuWorker, "_resolve_many",
                        lambda self, toks: (["42"] if toks else [], []))
    monkeypatch.setattr(EShuushuuWorker, "_resolve_user_id",
                        lambda self, name: "")
    return EShuushuuWorker(tag, 10, exclusions or [], user_id,
                           net_config or NET_CONFIG)


def test_eshuu_double_dash_exclusion_fail_closed(master, monkeypatch):
    w = _eshuu(monkeypatch, tag="solo --explicit")
    assert w.exclude_names == ["explicit"]
    assert w._excluded(["explicit"]) is True
    assert w._excluded([]) is True  # tags regex found nothing
    assert w._excluded(["solo"]) is False


def test_eshuu_exclusions_non_list_guard_and_format(master, monkeypatch):
    w = _eshuu(monkeypatch, exclusions="-video")
    assert w.exclusions == []
    w = _eshuu(monkeypatch, exclusions=["--video", "-image", "-gif"])
    assert w._format_excluded("mp4") is True
    assert w._format_excluded("webm") is True
    assert w._format_excluded("jpg") is True
    assert w._format_excluded("gif") is True
    w = _eshuu(monkeypatch, exclusions=["-video"])
    assert w._format_excluded("jpg") is False


def test_eshuu_unresolved_username_aborts(master, monkeypatch):
    w = _eshuu(monkeypatch, tag="solo", user_id="alice")
    assert w._user_unresolved is True
    logs = []
    w.log = logs.append
    monkeypatch.setattr(w, "_http_session",
                        lambda: pytest.fail("session opened"))
    asyncio.run(w.scraper_task())
    assert any("could not be resolved" in m for m in logs)


def test_eshuu_both_empty_aborts(master, monkeypatch):
    for tag in ("", "-smile"):
        w = _eshuu(monkeypatch, tag=tag, user_id="")
        monkeypatch.setattr(w, "_http_session",
                            lambda: pytest.fail("session opened"))
        w.log = lambda m: None
        asyncio.run(w.scraper_task())


def test_eshuu_verify_tls_parsing(master, monkeypatch):
    w = _eshuu(monkeypatch, net_config={**NET_CONFIG, "verify_tls": "false"})
    assert w._http_session().verify is False
    w = _eshuu(monkeypatch, net_config={**NET_CONFIG, "verify_tls": "banana"})
    assert w._http_session().verify is True


def test_eshuu_tag_db_dict_hit_skips_online(master, monkeypatch):
    w = _eshuu(monkeypatch)
    w._tag_db = {"solo": "42"}
    monkeypatch.setattr(w, "_resolve_tag_id_online",
                        lambda name, _depth=0: pytest.fail("online hit"))
    assert w._resolve_tag_id("solo") == "42"


def _eshuu_scraper(monkeypatch, w, search_pages, image_pages):
    """Fake session; returns (enqueued, search_params, logs)."""
    enqueued, search_params, logs = [], [], []
    w.log = logs.append

    class FakeSession:
        def get(self, url, params=None, timeout=None):
            if url.endswith("/search"):
                search_params.append(params)
                html = search_pages.pop(0)
                return Resp(200, text=html,
                            url="https://e-shuushuu.net/search")
            img_id = url.rsplit("/", 1)[-1]
            return Resp(200, text=image_pages[img_id], url=url)

    w._http_session = lambda: FakeSession()

    async def fake_enqueue(url, filepath, filename, *a, **k):
        enqueued.append((url, filename))
        return True

    async def fake_sleep(seconds):
        pass

    w.enqueue_download = fake_enqueue
    w._sleep_or_stop = fake_sleep
    return enqueued, search_params, logs


def _thumb_page(*ids):
    return "".join(f"/thumbs/2024-01-01-{i}.webp" for i in ids)


def _image_page(filename="a b/c", ext="JPG", tags=(("solo", 0),)):
    tag_js = "".join(
        f'{{tag_id:{n},title:"{t}",type:{ty},}}'
        for n, (t, ty) in enumerate(tags, 1))
    return (f'image:{{filename:"{filename}",ext:"{ext}",}}'
            f'user:{{username:"bob"}} {tag_js}')


def test_eshuu_exclusion_only_with_user_allowed(master, monkeypatch):
    w = _eshuu(monkeypatch, tag="-smile", user_id="123")
    enqueued, params, logs = _eshuu_scraper(
        monkeypatch, w, [_thumb_page(7), ""], {"7": _image_page()})
    asyncio.run(w.scraper_task())
    assert params[0] == {"user_id": "123", "page": 1}  # no tags= feed
    assert enqueued == [("https://cdn.e-shuushuu.net/fullsize/a%20b%2Fc.jpg",
                         "7.jpg")]
    assert any("Enqueued 1 items" in m for m in logs)


def test_eshuu_repeated_page_stops(master, monkeypatch):
    w = _eshuu(monkeypatch, tag="solo")
    page = _thumb_page(7)
    enqueued, params, logs = _eshuu_scraper(
        monkeypatch, w, [page, page, page], {"7": _image_page()})
    asyncio.run(w.scraper_task())
    assert len(enqueued) == 1
    assert len(params) == 2  # second identical page breaks the run
    assert any("Repeated results page" in m for m in logs)


def test_eshuu_format_and_tagless_exclusions_skip(master, monkeypatch):
    w = _eshuu(monkeypatch, tag="solo", exclusions=["-video", "-explicit"])
    enqueued, params, logs = _eshuu_scraper(monkeypatch, w, [
        _thumb_page(7, 8, 9), "",
    ], {
        "7": _image_page(ext="MP4?dl=1"),          # -video on normalized ext
        "8": _image_page(ext="zip"),               # allowlist
        "9": _image_page(tags=()),                 # exclusions + no tags
    })
    asyncio.run(w.scraper_task())
    assert enqueued == []
