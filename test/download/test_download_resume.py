import asyncio
import hashlib
import os
from typing import Any, cast

import aiohttp

from core import shared
from core.shared import BaseDownloader


class MockContent:
    def __init__(self, chunks, fail_after=False):
        self.chunks = chunks
        self.fail_after = fail_after

    async def iter_chunked(self, n):
        for c in self.chunks:
            yield c
        if self.fail_after:
            raise aiohttp.ClientPayloadError("Response payload is not completed")


class MockResponse:
    def __init__(self, status, headers, content):
        self.status = status
        self.headers = headers
        self.content = content

    def raise_for_status(self):
        if self.status >= 400:
            raise aiohttp.ClientResponseError(
                request_info=cast(Any, None), history=(), status=self.status
            )

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass


class MockSession:
    def __init__(self, responses):
        self.headers = {}
        self.responses = responses
        self.calls = []

    def get(self, url, headers=None, timeout=None, **kwargs):
        self.calls.append(dict(headers or {}))
        return self.responses.pop(0)


def test_truncated_download_resumes_with_range(monkeypatch, tmp_path):
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr("core.shared.check_duplicate", lambda *a, **k: None)
    monkeypatch.setattr("core.shared._embed_metadata_isolated", lambda *a, **k: None)
    monkeypatch.setattr("core.shared.add_to_gallery", lambda *a, **k: None)
    monkeypatch.setattr("core.shared.send_tags", lambda *a, **k: None)

    full = bytes(range(256)) * 500
    half = len(full) // 2
    digest = hashlib.md5(full).hexdigest()
    filename = f"payload-{digest}.jpg"

    dl = BaseDownloader(
        "test_worker",
        "Test:Site",
        10,
        {"anti_ban_pause": 0, "download_retries": 3},
    )
    logs = []
    setattr(dl, "log", logs.append)
    session = MockSession(
        [
            MockResponse(
                200,
                {"Content-Length": str(len(full))},
                MockContent([full[:half]], fail_after=True),
            ),
            MockResponse(
                206,
                {
                    "Content-Length": str(len(full) - half),
                    "Content-Range": f"bytes {half}-{len(full) - 1}/{len(full)}",
                },
                MockContent([full[half:]]),
            ),
        ]
    )
    setattr(dl, "session", session)

    async def _run():
        folder = os.path.join(dl.site_root, "Safe_Tag")
        os.makedirs(folder, exist_ok=True)
        filepath = os.path.join(folder, filename)
        return await dl._async_download_file(
            url="http://example.com/img.jpg",
            filepath=filepath,
            filename=filename,
            tags_list=["rem"],
            artists=["artist"],
            file_size=len(full),
        )

    ok = asyncio.run(_run())

    assert ok is True
    assert len(session.calls) == 2
    assert "Range" not in session.calls[0]
    assert session.calls[1].get("Range") == f"bytes={half}-"
    filepath = os.path.join(dl.site_root, "Safe_Tag", filename)
    with open(filepath, "rb") as f:
        assert f.read() == full
    assert not os.path.exists(filepath + ".part")
    assert not any("[FAILED]" in m for m in logs)
    # the publish reaper is a daemon thread: a spec left here fires after
    # teardown with the real send_tags and leaks a history row into whatever
    # test runs next (seen on the Windows runner)
    with shared._PUBLISH_HOLD_LOCK:
        shared._PENDING_PUBLISH.clear()


def test_prefetched_bytes_publish_without_a_transfer(monkeypatch, tmp_path):
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr("core.shared.check_duplicate", lambda *a, **k: None)
    monkeypatch.setattr("core.shared._embed_metadata_isolated", lambda *a, **k: None)
    monkeypatch.setattr("core.shared.add_to_gallery", lambda *a, **k: None)
    monkeypatch.setattr("core.shared.send_tags", lambda *a, **k: None)

    payload = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 100
    filename = "stitched_1.png"
    dl = BaseDownloader(
        "test_worker",
        "Test:Site",
        10,
        {"anti_ban_pause": 0, "download_retries": 3},
    )
    setattr(dl, "log", [].append)
    session = MockSession([])  # a transfer attempt would IndexError
    setattr(dl, "session", session)

    async def _run():
        folder = os.path.join(dl.site_root, "Safe_Tag")
        os.makedirs(folder, exist_ok=True)
        return await dl._async_download_file(
            url="http://example.com/a.jpg",
            filepath=os.path.join(folder, filename),
            filename=filename,
            tags_list=["rem"],
            artists=["artist"],
            prefetched=payload,
        )

    assert asyncio.run(_run()) is True
    assert session.calls == []
    filepath = os.path.join(dl.site_root, "Safe_Tag", filename)
    with open(filepath, "rb") as f:
        assert f.read() == payload
    assert not os.path.exists(filepath + ".part")
    with shared._PUBLISH_HOLD_LOCK:
        shared._PENDING_PUBLISH.clear()


def _resume_scenario(monkeypatch, tmp_path, second_headers, second_body, file_size):
    """First attempt truncates at half; the retry answers per second_headers."""
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr("core.shared.check_duplicate", lambda *a, **k: None)
    monkeypatch.setattr("core.shared._embed_metadata_isolated", lambda *a, **k: None)
    monkeypatch.setattr("core.shared.add_to_gallery", lambda *a, **k: None)
    monkeypatch.setattr("core.shared.send_tags", lambda *a, **k: None)

    full = bytes(range(256)) * 200
    half = len(full) // 2
    filename = f"payload-{hashlib.md5(full).hexdigest()}.jpg"
    dl = BaseDownloader("test_worker", "Test:Site", 10,
                        {"anti_ban_pause": 0, "download_retries": 3})
    logs = []
    setattr(dl, "log", logs.append)
    session = MockSession([
        MockResponse(200, {"Content-Length": str(len(full))},
                     MockContent([full[:half]], fail_after=True)),
        MockResponse(206, second_headers, MockContent([second_body])),
    ])
    setattr(dl, "session", session)
    folder = os.path.join(dl.site_root, "Safe_Tag")
    os.makedirs(folder, exist_ok=True)
    filepath = os.path.join(folder, filename)

    async def _run():
        return await dl._async_download_file(
            url="http://example.com/img.jpg", filepath=filepath,
            filename=filename, tags_list=["rem"], artists=["artist"],
            file_size=file_size)

    ok = asyncio.run(_run())
    with shared._PUBLISH_HOLD_LOCK:
        shared._PENDING_PUBLISH.clear()
    return ok, filepath, full, logs


def test_resume_with_wrong_offset_restarts_instead_of_appending(monkeypatch, tmp_path):
    # A 206 slice that does not start at the held offset is unusable —
    # neither appended nor written as the whole file. The .part is
    # discarded and the next attempt restarts from byte 0, so this
    # scenario needs a third (full) response; _resume_scenario's two
    # responses would leave the retry with nothing.
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr("core.shared.check_duplicate", lambda *a, **k: None)
    monkeypatch.setattr("core.shared._embed_metadata_isolated", lambda *a, **k: None)
    monkeypatch.setattr("core.shared.add_to_gallery", lambda *a, **k: None)
    monkeypatch.setattr("core.shared.send_tags", lambda *a, **k: None)
    full = bytes(range(256)) * 200
    half = len(full) // 2
    filename = f"payload-{hashlib.md5(full).hexdigest()}.jpg"
    dl = BaseDownloader("test_worker", "Test:Site", 10,
                        {"anti_ban_pause": 0, "download_retries": 3})
    setattr(dl, "log", lambda m: None)
    session = MockSession([
        MockResponse(200, {"Content-Length": str(len(full))},
                     MockContent([full[:half]], fail_after=True)),
        MockResponse(206, {"Content-Length": str(len(full) - 100),
                           "Content-Range": f"bytes 100-{len(full) - 1}/{len(full)}"},
                     MockContent([full[100:]])),  # slice, wrong offset
        MockResponse(200, {"Content-Length": str(len(full))},
                     MockContent([full])),
    ])
    setattr(dl, "session", session)
    folder = os.path.join(dl.site_root, "Safe_Tag")
    os.makedirs(folder, exist_ok=True)
    filepath = os.path.join(folder, filename)
    ok = asyncio.run(dl._async_download_file(
        url="http://example.com/img.jpg", filepath=filepath,
        filename=filename, tags_list=["rem"], artists=["artist"],
        file_size=len(full)))
    with shared._PUBLISH_HOLD_LOCK:
        shared._PENDING_PUBLISH.clear()
    assert ok is True
    assert len(session.calls) == 3
    assert "Range" not in session.calls[2]  # restarted from byte 0
    with open(filepath, "rb") as f:
        assert f.read() == full


def test_resume_without_content_length_uses_range_total(monkeypatch, tmp_path):
    full = bytes(range(256)) * 200
    half = len(full) // 2
    ok, filepath, expected, logs = _resume_scenario(
        monkeypatch, tmp_path,
        {"Content-Range": f"bytes {half}-{len(full) - 1}/{len(full)}"},  # no CL
        full[half:], file_size=0)
    assert ok is True
    with open(filepath, "rb") as f:
        assert f.read() == expected
    assert not any("[FAILED]" in m for m in logs)


def test_download_expectation_rejects_unusable_206():
    import pytest
    exp = shared._download_expectation
    # whole-file reply: Range ignored by server is fine
    assert exp(500, 200, {"Content-Length": "1000"}, 1000) == (False, 1000)
    # exact resume, agreeing totals
    assert exp(500, 206, {"Content-Length": "500",
                           "Content-Range": "bytes 500-999/1000"}, 1000) == (True, 1000)
    # unknown total, enqueue size is the expectation
    assert exp(500, 206, {"Content-Length": "500",
                           "Content-Range": "bytes 500-999/*"}, 1000) == (True, 1000)
    for headers in (
        {},  # 206 without Content-Range: slice of unknown offset
        {"Content-Range": "bytes 100-999/1000"},  # wrong offset
        {"Content-Range": "bytes 500-499/1000"},  # end before start
        {"Content-Range": "bytes 500-999/2000"},  # total != enqueue size
        {"Content-Length": "400",
         "Content-Range": "bytes 500-999/1000"},  # CL != slice length
        {"Content-Range": "bytes 500-1500/*"},  # ends past enqueue size
    ):
        with pytest.raises(shared._ResumeMismatch):
            exp(500, 206, headers, 1000)


def test_curl_segment_strips_range_and_reports_expected_total(monkeypatch, tmp_path):
    # The curl fallback rewrites from byte 0: the aiohttp attempt's
    # Range header must not ride along (a honoring server answers 206,
    # which the segment cannot splice), and total_expected must come
    # from Content-Length, not from bytes that happened to arrive.
    import sys
    import types

    seen = {}

    class FakeResp:
        status_code = 200
        headers = {"Content-Length": "1000"}

        def iter_content(self, n):
            yield b"x" * 400  # silently truncated stream

        def close(self):
            pass

    fake = types.ModuleType("curl_cffi")
    fake.requests = types.SimpleNamespace(
        get=lambda url, **kw: seen.update(kw) or FakeResp())
    monkeypatch.setitem(sys.modules, "curl_cffi", fake)
    dl = BaseDownloader("test_worker", "Test:Site", 10,
                        {"anti_ban_pause": 0, "download_retries": 1})
    part = os.path.join(tmp_path, "f.jpg.part")
    downloaded, total = dl._curl_download_segment(
        "http://example.com/f.jpg", part,
        {"Referer": "http://example.com/", "Range": "bytes=500-"},
        hashlib.md5(), hashlib.sha1(), hashlib.sha256(), file_size=1000)
    assert "Range" not in seen["headers"]
    assert (downloaded, total) == (400, 1000)  # mismatch is caller's raise


def test_write_and_hash_matches_hashlib(tmp_path):
    data = b"x" * 100000 + b"tail"
    part = tmp_path / "f.jpg.part"
    digests = (hashlib.md5(), hashlib.sha1(), hashlib.sha256())
    with open(part, "wb") as f:
        shared._write_and_hash(f, data[:50000], digests)
        shared._write_and_hash(f, data[50000:], digests)
    assert part.read_bytes() == data
    assert digests[0].hexdigest() == hashlib.md5(data).hexdigest()
    assert digests[1].hexdigest() == hashlib.sha1(data).hexdigest()
    assert digests[2].hexdigest() == hashlib.sha256(data).hexdigest()
    # prefetched path: same digests, computed with the write
    got = shared._write_prefetched(str(tmp_path / "g.jpg.part"), data)
    assert [d.hexdigest() for d in got] == [d.hexdigest() for d in digests]


def test_download_worker_pickup_not_poll_delayed(tmp_path, monkeypatch):
    import time
    monkeypatch.setattr(shared, "MASTER_FOLDER", str(tmp_path))
    dl = BaseDownloader.__new__(BaseDownloader)
    dl.stop_event = __import__("threading").Event()
    dl.is_scanning = True
    dl._inflight = {}
    dl.log = lambda *a, **k: None
    dl._release_source_claims = lambda paths: None
    seen = []

    async def fake_download(*item):
        seen.append((item[0], time.monotonic()))
        dl.is_scanning = False
        return True

    dl._async_download_file = fake_download

    async def run():
        dl.download_queue = asyncio.Queue()
        worker = asyncio.create_task(dl._download_worker())
        await asyncio.sleep(0.05)  # worker is waiting on get()
        t0 = time.monotonic()
        await dl.download_queue.put(("u", str(tmp_path / "a.jpg")))
        await asyncio.wait_for(worker, timeout=5)
        return t0

    t0 = asyncio.run(run())
    assert seen and seen[0][1] - t0 < 0.4  # no 0.5s poll latency
