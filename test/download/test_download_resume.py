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

    def get(self, url, headers=None, timeout=None):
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
    full = bytes(range(256)) * 200
    ok, filepath, expected, _logs = _resume_scenario(
        monkeypatch, tmp_path,
        {"Content-Length": str(len(full)),
         "Content-Range": f"bytes 0-{len(full) - 1}/{len(full)}"},
        full,  # 206 starts at 0, not at the held half — must not append
        file_size=len(full))
    assert ok is True
    with open(filepath, "rb") as f:
        assert f.read() == expected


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
