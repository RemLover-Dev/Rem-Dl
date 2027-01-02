"""_finish_download: the tail every download path now shares."""
import asyncio
import os
from types import SimpleNamespace

from core import shared
from core.shared import BaseDownloader


def test_finish_download_cleans_replaced_and_fires_hook(monkeypatch, tmp_path):
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr("core.shared._embed_metadata_isolated", lambda *a, **k: None)

    cleaned = []
    monkeypatch.setattr("core.shared.cleanup_replaced",
                        lambda path, stat_info=None: cleaned.append((path, stat_info)))
    hooked = []
    monkeypatch.setattr("core.shared.post_download_callback", hooked.append)

    dl = BaseDownloader("test_worker", "TestSite", 10, {"anti_ban_pause": 0})
    dl.log = lambda msg=None: None
    filepath = os.path.join(dl.site_root, "img.jpg")
    with open(filepath, "wb") as f:
        f.write(b"x")
    dup = SimpleNamespace(is_duplicate=False,
                          replaced_path=str(tmp_path / "gone.jpg"),
                          replaced_stat=(111, 222))
    try:
        ok = asyncio.run(dl._finish_download(
            filepath, "img.jpg", "http://example.com/img.jpg", "abc123",
            ["rem"], ["artist"], dup=dup))
        assert ok is True
        assert cleaned == [(str(tmp_path / "gone.jpg"), (111, 222))]
        assert hooked == [filepath]
        assert dl.downloaded_count == 1
        with shared._PUBLISH_HOLD_LOCK:
            assert filepath in shared._PENDING_PUBLISH
    finally:
        with shared._PUBLISH_HOLD_LOCK:
            shared._PENDING_PUBLISH.clear()
