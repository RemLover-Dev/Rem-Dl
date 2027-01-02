"""Regression tests for the workers audit fixes (each names its finding)."""
import asyncio
import io
import zipfile
from types import SimpleNamespace

import pytest
from PIL import Image

import workers.gelbooru as gelbooru_mod
import workers.pixiv as pixiv_mod
import workers.zerochan as zerochan_mod
from workers.gelbooru import GelbooruWorker
from workers.gsbooru import GsbooruWorker
from workers.nekosia import NekosiaWorker
from workers.rule34 import Rule34Worker
from workers.sankaku import SankakuWorker
from workers.zerochan import ZerochanWorker

NET_CONFIG = {
    "anti_ban_pause": 0.0,
    "download_retries": 1,
    "use_proxy": False,
    "api_timeout": 5,
}


def _master(tmp_path, monkeypatch):
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))


# --- finding 3: absent tags are not refetched every page -------------------

def test_absent_tag_not_refetched_within_run(tmp_path, monkeypatch):
    _master(tmp_path, monkeypatch)
    monkeypatch.setattr(gelbooru_mod, "TAG_TYPES_FILE", str(tmp_path / "gelbooru_tag_types.json"))
    w = GelbooruWorker("rem", 10, "", [], NET_CONFIG)

    class _Resp:
        status = 200

        async def json(self):
            return {"tag": []}  # 200 processed, tag genuinely absent

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class _Session:
        def __init__(self):
            self.calls = 0

        def get(self, *a, **k):
            self.calls += 1
            return _Resp()

    sess = _Session()
    setattr(w, "session", sess)
    asyncio.run(w._fetch_tag_types(["nope"]))
    asyncio.run(w._fetch_tag_types(["nope", "alsonope"]))
    # 'nope' asked once per run, not once per page; still not persisted
    assert sess.calls == 2
    assert "nope" not in w.tag_cache


# --- finding 1: gsbooru must not double-count a mid-page completion -------

def test_gsbooru_amount_not_double_counted(tmp_path, monkeypatch):
    _master(tmp_path, monkeypatch)
    monkeypatch.setenv("GSBOORU_API_KEY", "test-key")
    w = GsbooruWorker("rem", 2, "", [], NET_CONFIG)
    posts = [
        {"id": i, "file_url": f"https://x/{i}.jpg", "file_ext": "jpg",
         "rating": 0, "tag_string": "a", "md5": "0" * 32}
        for i in (1, 2, 3)
    ]

    async def fake_api_get(params, url=None):
        return {"posts": posts, "total_pages": 1}

    async def noop(*a, **k):
        return None

    calls = []

    async def fake_enqueue(url, filepath, filename, *a, **k):
        calls.append(filename)
        if len(calls) == 1:
            w.downloaded_count += 1  # a background worker finished mid-page
        return True

    w._api_get = fake_api_get
    w._fetch_tag_types = noop
    w.enqueue_download = fake_enqueue
    w.download_queue = SimpleNamespace(join=noop)
    asyncio.run(w.scraper_task())
    assert len(calls) == 2  # old math stopped after the first enqueue


# --- finding 2: nekosia stops when rounds add nothing, even with fresh IDs -

class _NekosiaSession:
    def __init__(self):
        self.calls = 0

    def get(self, *a, **k):
        self.calls += 1
        n = self.calls
        images = [{
            "id": f"n{n}-{i}", "tags": [],
            "image": {"original": {"url": f"https://x/n{n}-{i}.jpg", "extension": "jpg"}},
            "attribution": {},
        } for i in range(2)]

        class _Resp:
            status = 200

            def raise_for_status(self):
                pass

            async def json(self):
                return {"images": images}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

        return _Resp()


def test_nekosia_stops_when_everything_already_on_disk(tmp_path, monkeypatch):
    _master(tmp_path, monkeypatch)
    w = NekosiaWorker("catgirl", 10, "safe", NET_CONFIG)
    # every id the fake API will ever return is already downloaded
    w.dl_history.update(f"n{c}-{i}.jpg" for c in range(1, 30) for i in range(2))
    sess = _NekosiaSession()
    w.session = sess
    asyncio.run(w.scraper_task())
    assert sess.calls == 3  # 3 dead rounds, not the whole pool


# --- finding 7: zerochan enqueued_count balanced when stop hits mid-retry --

def test_zerochan_count_balanced_on_stop_between_retries(tmp_path, monkeypatch):
    _master(tmp_path, monkeypatch)
    w = ZerochanWorker("rem", 10, NET_CONFIG)
    w.enqueued_count = 1
    w.dl_retries = 3

    class _BoomSession:
        def get(self, *a, **k):
            raise RuntimeError("boom")

    async def fake_sleep(_s):
        w.stop_event.set()

    monkeypatch.setattr(w, "_ensure_curl_session", lambda: _BoomSession())
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    result = asyncio.run(w._async_download_file(
        "https://x/a.jpg", str(tmp_path / "a.jpg"), "a.jpg", ["t"], []))
    assert result is False
    assert w.enqueued_count == 0


# --- finding 6: sankaku skip paths count as skipped ------------------------

def test_sankaku_skipped_count_on_history_hit(tmp_path, monkeypatch):
    _master(tmp_path, monkeypatch)
    w = SankakuWorker("rem", 10, "", [], NET_CONFIG)
    w.dl_history.add("1.jpg")
    ok = asyncio.run(w.enqueue_download(
        "https://x/1.jpg", str(tmp_path / "1.jpg"), "1.jpg", []))
    assert ok is False
    assert w.skipped_count == 1


# --- finding 8: pixiv ugoira response is closed ----------------------------

def test_pixiv_ugoira_closes_response(tmp_path, monkeypatch):
    _master(tmp_path, monkeypatch)
    w = pixiv_mod.PixivWorker("artworks:1", 10, "", [], NET_CONFIG)
    buf = io.BytesIO()
    img = Image.new("RGB", (10, 10), (255, 0, 0))
    b = io.BytesIO()
    img.save(b, format="PNG")
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("0.png", b.getvalue())

    class _Resp:
        def __init__(self):
            self.content = buf.getvalue()
            self.closed = False

        def iter_content(self, n):
            yield self.content

        def raise_for_status(self):
            pass

        def close(self):
            self.closed = True

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()
            return False

    resp = _Resp()
    w._api = SimpleNamespace(ugoira_meta=lambda wid: {
        "frames": [{"file": "0.png", "delay": 50}], "originalSrc": "https://x/z.zip"})
    w.api_session = SimpleNamespace(get=lambda *a, **k: resp, proxies={"https": "http://proxy.invalid"})
    monkeypatch.setattr(pixiv_mod, "check_duplicate", lambda *a, **k: None)

    async def fake_finish(*a, **k):
        return True

    w._finish_download = fake_finish
    ok = asyncio.run(w._process_ugoira(123, ["t"], [], str(tmp_path / "r"), "safe"))
    assert ok is True
    assert resp.closed


# --- finding 5 (rule34 part): transient errors retry; malformed != empty ---

def _rule34_worker(tmp_path, monkeypatch, client):
    _master(tmp_path, monkeypatch)
    w = Rule34Worker("rem", 1, "and", "id", "desc", [], NET_CONFIG)
    w.client = client
    msgs = []
    w.log = msgs.append

    async def noop_sleep(_s):
        return None

    w._sleep_or_stop = noop_sleep
    return w, msgs


def test_rule34_retries_transient_search_errors(tmp_path, monkeypatch):
    class _Client:
        def __init__(self):
            self.calls = 0

        def search(self, *a, **k):
            self.calls += 1
            if self.calls < 3:
                raise RuntimeError("boom")
            return []

    client = _Client()
    w, _msgs = _rule34_worker(tmp_path, monkeypatch, client)
    asyncio.run(w.scraper_task())
    assert client.calls == 3


def test_rule34_malformed_response_is_not_reported_as_empty(tmp_path, monkeypatch):
    class _Client:
        def __init__(self):
            self.calls = 0

        def search(self, *a, **k):
            self.calls += 1
            raise TypeError("string indices must be integers")

    client = _Client()
    w, msgs = _rule34_worker(tmp_path, monkeypatch, client)
    asyncio.run(w.scraper_task())
    assert client.calls == 1
    assert any("malformed" in m for m in msgs)
    assert not any("ZERO images" in m for m in msgs)


# --- finding 4 (helper part): _sleep_or_stop returns promptly on stop ------

def test_sleep_or_stop_returns_immediately_when_stopped(tmp_path, monkeypatch):
    _master(tmp_path, monkeypatch)
    w = SankakuWorker("rem", 10, "", [], NET_CONFIG)
    w.stop_event.set()

    async def run():
        await w._sleep_or_stop(30)

    asyncio.run(asyncio.wait_for(run(), timeout=2))
