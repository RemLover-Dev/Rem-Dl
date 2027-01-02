"""nekos.best image results carry artist_name — it must ride the queue as the artist bucket.

The fake enqueue_download copies BaseDownloader.enqueue_download's exact
signature (no **kw) so a call-site/signature drift breaks these tests
instead of being silently absorbed."""
import asyncio
import os

from workers.nekos_best import NekosBestWorker

NET_CONFIG = {"anti_ban_pause": 0.0, "download_retries": 1, "use_proxy": False, "api_timeout": 5}


class _Resp:
    def __init__(self, payload):
        self._p = payload
        self.status = 200

    def raise_for_status(self):
        pass

    async def json(self):
        return self._p

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    def __init__(self, payload):
        self._p = payload

    def get(self, url):
        return _Resp(self._p)


def _worker(tmp_path, monkeypatch, payload, category="neko", amount=1):
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    w = NekosBestWorker(category, amount, NET_CONFIG)
    setattr(w, "session", _Session(payload))
    calls = []

    async def fake_enqueue(url, filepath, filename, tags_list, artists=None,
                           characters=None, copyrights=None, metadata_tags=None,
                           outfits=None, groups=None, hair=None, eyes=None,
                           rating=None, source_md5=None, prefetched=None):
        calls.append((tags_list, artists, copyrights or []))
        return True

    setattr(w, "enqueue_download", fake_enqueue)
    return w, calls


def test_artist_name_becomes_artist_bucket(tmp_path, monkeypatch):
    w, calls = _worker(tmp_path, monkeypatch, {"results": [
        {"url": "https://nekos.best/api/v2/neko/abc.png",
         "artist_name": "John Doe", "artist_href": "https://x/1", "source_url": "https://x/2",
         "dimensions": {"width": 1, "height": 1}}]})
    asyncio.run(w.scraper_task())
    assert calls == [(["neko"], ["John Doe"], [])], calls


def test_gif_anime_name_becomes_copyright_tag(tmp_path, monkeypatch):
    w, calls = _worker(tmp_path, monkeypatch, {"results": [
        {"url": "https://nekos.best/api/v2/hug/xyz.gif",
         "anime_name": "Generic Anime", "dimensions": {"width": 1, "height": 1}}]}, category="hug")
    asyncio.run(w.scraper_task())
    assert calls == [(["hug"], [], ["Generic Anime"])], calls


def test_blank_artist_treated_as_missing(tmp_path, monkeypatch):
    # category tag comes from the worker's configured category, not the URL
    w, calls = _worker(tmp_path, monkeypatch, {"results": [
        {"url": "https://nekos.best/api/v2/neko/abc.png", "artist_name": ""}]})
    asyncio.run(w.scraper_task())
    assert calls == [(["neko"], [], [])], calls


def test_multi_category_round_robin(tmp_path, monkeypatch):
    # the dropdown sends "neko hug" — batches must rotate and tag with the fetched category
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    w = NekosBestWorker("neko hug", 2, NET_CONFIG)
    urls = []

    class _S:
        def get(self, url):
            urls.append(url)
            return _Resp({"results": [{"url": url.split("?")[0] + "/x.png", "artist_name": "A"}]})

    setattr(w, "session", _S())
    calls = []

    async def fake_enqueue(url, filepath, filename, tags_list, artists=None,
                           characters=None, copyrights=None, metadata_tags=None,
                           outfits=None, groups=None, hair=None, eyes=None,
                           rating=None, source_md5=None, prefetched=None):
        calls.append((url, tags_list))
        return True

    setattr(w, "enqueue_download", fake_enqueue)
    asyncio.run(w.scraper_task())
    assert urls == ["https://nekos.best/api/v2/neko?amount=2",
                    "https://nekos.best/api/v2/hug?amount=1"], urls
    assert calls == [("https://nekos.best/api/v2/neko/x.png", ["neko"]),
                     ("https://nekos.best/api/v2/hug/x.png", ["hug"])], calls
    # each category downloads into its own folder
    assert os.path.isdir(os.path.join(str(tmp_path), "Nekos.best", "Neko"))
    assert os.path.isdir(os.path.join(str(tmp_path), "Nekos.best", "Hug"))


def test_empty_category_falls_back_to_neko(tmp_path, monkeypatch):
    w, _calls = _worker(tmp_path, monkeypatch, {"results": [
        {"url": "https://nekos.best/api/v2/neko/abc.png"}]}, category="")
    assert w.categories == ["neko"]


def test_exhausted_category_does_not_cascade(tmp_path, monkeypatch):
    # an exhausted pool must not count its duplicate rounds against the next category
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    w = NekosBestWorker("neko hug", 0, NET_CONFIG)
    hits = {"neko": 0, "hug": 0}

    class _S:
        def get(self, url):
            cat = url.split("/api/v2/", 1)[1].split("?", 1)[0]
            hits[cat] += 1
            return _Resp({"results": [{"url": f"https://nekos.best/api/v2/{cat}/x.png"}]})

    setattr(w, "session", _S())

    async def fake_enqueue(url, filepath, filename, tags_list, artists=None,
                           characters=None, copyrights=None, metadata_tags=None,
                           outfits=None, groups=None, hair=None, eyes=None,
                           rating=None, source_md5=None, prefetched=None):
        return False

    setattr(w, "enqueue_download", fake_enqueue)
    asyncio.run(w.scraper_task())
    assert hits == {"neko": 20, "hug": 20}, hits
