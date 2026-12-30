"""Cycle 63: backfill_tags batch-prefetches stored tags (no per-row
entry_tags query) and saves each changed entry once."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "backfill_tags", ROOT / "tools" / "backfill_tags.py")
backfill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backfill)


def test_backfill_prefetches_tags_and_saves_once(tmp_path, monkeypatch):
    from core import shared
    from core.database import DatabaseManager

    img_file = tmp_path / "1.jpg"
    img_file.write_bytes(b"x")
    images = [{"id": "a", "filename": "1.jpg", "filepath": "1.jpg",
               "site": "old"},
              {"id": "b", "filename": "1.jpg", "filepath": "1.jpg",
               "site": "dan"}]
    calls = {"batch": [], "saved": None}
    monkeypatch.setattr(shared, "MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr(shared, "load_gallery", lambda: {"images": images})
    monkeypatch.setattr(shared, "load_tag_caches", lambda: {})
    monkeypatch.setattr(
        shared, "gallery_tags_for",
        lambda ids: calls["batch"].append(list(ids)) or
        {i: {"tag": ["a"]} for i in ids})
    monkeypatch.setattr(
        shared, "entry_tags",
        lambda img: pytest.fail("per-row entry_tags query (N+1)"))
    monkeypatch.setattr(shared, "read_image_metadata",
                        lambda path: {"meta": True})
    monkeypatch.setattr(shared, "parse_meta",
                        lambda meta: (["danbooru"], {"tag": ["a", "b"]}))
    monkeypatch.setattr(shared, "count_tags",
                        lambda d: sum(len(v) for v in d.values()))
    monkeypatch.setattr(shared, "normalize_site", lambda s: "dan")
    monkeypatch.setattr(shared, "recategorize_tags",
                        lambda tags, site, caches: False)
    monkeypatch.setattr(shared, "write_image_metadata",
                        lambda *a, **k: None)
    monkeypatch.setattr(shared, "save_gallery_partial",
                        lambda changed: calls.__setitem__("saved", changed))
    monkeypatch.setattr(DatabaseManager, "recat_image_history",
                        staticmethod(lambda caches: 0))

    assert backfill.main([]) == 0
    # one batched tag read for the whole gallery, not one per image
    assert calls["batch"] == [["a", "b"]]
    # image a was appended by both the restore and the site fix;
    # it must reach the partial save exactly once
    saved_ids = [img["id"] for img in calls["saved"]]
    assert saved_ids.count("a") == 1
