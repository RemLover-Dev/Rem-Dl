"""Worker override contracts: enqueue/download signatures and field survival.

The download queue item is a bare positional tuple and ``enqueue_download``
is a 15-parameter positional contract. Overrides that drift from the base
signature — or that accept fields and then drop them on the way to the
queue/downloader — break silently: no exception, just missing metadata
(outfits/groups/hair/eyes/rating) in the gallery. These tests pin the
contract so the next drift fails loudly in CI instead of after an update.
"""

import asyncio
import inspect
import os

import pytest

from core.shared import BaseDownloader
from workers.anime_dl import AnimeDlWorker
from workers.sankaku import SankakuWorker
from workers.zerochan import ZerochanWorker

NET_CONFIG = {
    "anti_ban_pause": 0.0,
    "download_retries": 1,
    "use_proxy": False,
    "api_timeout": 5,
}

# Sentinel values for every metadata field the contract carries. Distinct
# per field so a positional mix-up (not just a drop) also fails.
FIELDS = {
    "artists": ["artist_a"],
    "characters": ["char_a"],
    "copyrights": ["copy_a"],
    "metadata_tags": ["meta_a"],
    "outfits": ["outfit_a"],
    "groups": ["group_a"],
    "hair": ["hair_a"],
    "eyes": ["eyes_a"],
    "rating": "explicit",
}


def _params(fn):
    """(name, kind, default) per parameter, excluding self."""
    return [
        (p.name, p.kind, p.default)
        for p in inspect.signature(fn).parameters.values()
        if p.name != "self"
    ]


@pytest.mark.parametrize(
    "cls",
    [SankakuWorker, ZerochanWorker],
    ids=["sankaku", "zerochan"],
)
def test_enqueue_download_signature_matches_base(cls):
    assert _params(cls.enqueue_download) == _params(
        BaseDownloader.enqueue_download
    )


@pytest.mark.parametrize(
    "cls",
    [ZerochanWorker, AnimeDlWorker],
    ids=["zerochan", "anime_dl"],
)
def test_async_download_file_signature_matches_base(cls):
    assert _params(cls._async_download_file) == _params(
        BaseDownloader._async_download_file
    )


def _worker(cls, tmp_path, monkeypatch, *args):
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    w = cls(*args, NET_CONFIG)
    w.log = lambda msg: None
    w.download_queue = asyncio.Queue()
    return w


def _stub_claim(w):
    """Record _claim_source_md5 calls and always allow the enqueue."""
    calls = []

    def claim(*args):
        calls.append(args)
        return True

    w._claim_source_md5 = claim
    return calls


def _queue_item_fields(item):
    """Map a queue tuple onto _async_download_file's parameter names."""
    names = [name for name, _kind, _default in _params(
        BaseDownloader._async_download_file)]
    assert len(item) == len(names), (
        f"queue tuple arity {len(item)} != _async_download_file "
        f"parameters {len(names)}"
    )
    return dict(zip(names, item))


def test_base_enqueue_queue_tuple_carries_every_field(tmp_path, monkeypatch):
    w = _worker(SankakuWorker, tmp_path, monkeypatch, "rem", 10, "", [])
    claim_calls = _stub_claim(w)
    filepath = os.path.join(str(tmp_path), "img.jpg")

    ok = asyncio.run(BaseDownloader.enqueue_download(
        w, "https://example.invalid/img.jpg", filepath, "img.jpg",
        ["tag_a"], source_md5="a" * 32, prefetched=b"bytes", **FIELDS))

    assert ok is True
    item = w.download_queue.get_nowait()
    got = _queue_item_fields(item)
    for name, value in FIELDS.items():
        assert got[name] == value, f"base enqueue dropped/moved {name}"
    assert got["prefetched"] == b"bytes"
    # the source-md5 claim must see the same metadata it may absorb
    assert claim_calls and FIELDS["groups"] in claim_calls[0]
    assert FIELDS["hair"] in claim_calls[0]
    assert FIELDS["eyes"] in claim_calls[0]


def test_zerochan_enqueue_queue_tuple_carries_every_field(tmp_path, monkeypatch):
    w = _worker(ZerochanWorker, tmp_path, monkeypatch, "rem", 0)
    claim_calls = _stub_claim(w)
    filepath = os.path.join(str(tmp_path), "img.jpg")

    ok = asyncio.run(w.enqueue_download(
        "https://example.invalid/img.jpg", filepath, "img.jpg",
        ["tag_a"], source_md5="b" * 32, prefetched=b"bytes", **FIELDS))

    assert ok is True
    item = w.download_queue.get_nowait()
    got = _queue_item_fields(item)
    for name, value in FIELDS.items():
        assert got[name] == value, f"zerochan enqueue dropped/moved {name}"
    assert got["prefetched"] == b"bytes"
    assert claim_calls and FIELDS["groups"] in claim_calls[0]
    assert FIELDS["hair"] in claim_calls[0]
    assert FIELDS["eyes"] in claim_calls[0]


def test_sankaku_enqueue_forwards_every_field_to_downloader(tmp_path, monkeypatch):
    w = _worker(SankakuWorker, tmp_path, monkeypatch, "rem", 10, "", [])
    claim_calls = _stub_claim(w)
    seen = {}

    async def fake_download(*args, **kwargs):
        names = [name for name, _kind, _default in _params(
            BaseDownloader._async_download_file)]
        seen.update(dict(zip(names, args)))
        seen.update(kwargs)
        return True

    w._async_download_file = fake_download
    w._release_source_claims = lambda filepaths=None: None
    filepath = os.path.join(str(tmp_path), "img.jpg")

    ok = asyncio.run(w.enqueue_download(
        "https://example.invalid/img.jpg", filepath, "img.jpg",
        ["tag_a"], source_md5="c" * 32, prefetched=b"bytes", **FIELDS))

    assert ok is True
    for name, value in FIELDS.items():
        assert seen[name] == value, f"sankaku enqueue dropped/moved {name}"
    assert seen["prefetched"] == b"bytes"
    assert claim_calls and FIELDS["outfits"] in claim_calls[0]
    assert FIELDS["groups"] in claim_calls[0]
    assert FIELDS["hair"] in claim_calls[0]
    assert FIELDS["eyes"] in claim_calls[0]


class _SankakuResp:
    status = 200
    ok = True

    def __init__(self, payload):
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        return None

    async def json(self):
        return self._payload


class _SankakuSession:
    headers = {}

    def __init__(self, payload):
        self._payload = payload

    def get(self, url, params=None, headers=None):
        return _SankakuResp(self._payload)


@pytest.mark.parametrize(
    "post_rating,expected",
    [("s", "safe"), ("q", "questionable"), ("e", "explicit")],
)
def test_sankaku_scraper_passes_post_rating_to_enqueue(
        tmp_path, monkeypatch, post_rating, expected):
    """The post's rating is known at the call site; it must reach enqueue
    as the canonical gallery rating, not only as a folder name."""
    w = _worker(SankakuWorker, tmp_path, monkeypatch, "rem", 1, "", [])
    post = {
        "id": 123,
        "rating": post_rating,
        "file_url": "https://example.invalid/img.jpg",
        "file_ext": "jpg",
        "md5": "d" * 32,
        "tags": [{"name": "rem", "type": 0}],
    }
    w.session = _SankakuSession({"data": [post]})
    seen = {}

    async def fake_enqueue(*args, **kwargs):
        seen.update(kwargs)
        w.enqueued_count += 1
        return True

    w.enqueue_download = fake_enqueue
    asyncio.run(w.scraper_task())

    assert seen.get("rating") == expected
