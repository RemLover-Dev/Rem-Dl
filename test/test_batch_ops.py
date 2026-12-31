"""Lane C T4: batch convert/copy/move — dry-run, no-clobber, filters."""
import os

import pytest
from PIL import Image

from core import batch_ops


def _make(tmp_path, name="a.png", size=(30, 20)):
    path = tmp_path / name
    Image.new("RGB", size, (200, 100, 50)).save(path)
    return str(path)


def test_dry_run_preview_touches_nothing(tmp_path):
    src = _make(tmp_path)
    dest = tmp_path / "out"
    entries = batch_ops.plan([src], str(dest), profile="jpeg-web")
    assert entries[0]["status"] == "ok"
    assert entries[0]["dst"].endswith(os.path.join("out", "a.jpg"))
    result = batch_ops.execute(entries, dry_run=True)
    assert result["done"] == 1 and "WOULD CONVERT" in result["log"][0]
    assert not dest.exists()


def test_convert_copy_move_and_no_clobber(tmp_path):
    src = _make(tmp_path)
    dest = tmp_path / "out"
    entries = batch_ops.plan([src], str(dest), profile="png-lossless")
    result = batch_ops.execute(entries, dry_run=False)
    assert result["done"] == 1 and (dest / "a.png").exists()
    assert Image.open(dest / "a.png").size == (30, 20)  # never resized
    # second run: destination exists -> skipped, bytes untouched
    before = (dest / "a.png").read_bytes()
    again = batch_ops.plan([src], str(dest), profile="png-lossless")
    assert again[0]["status"] == "skip-exists"
    assert batch_ops.execute(again, dry_run=False)["skipped"] == 1
    assert (dest / "a.png").read_bytes() == before
    # copy keeps the exact name; move removes the source
    src2 = _make(tmp_path, "b.png")
    batch_ops.execute(batch_ops.plan([src2], str(dest), action="copy"),
                      dry_run=False)
    assert (dest / "b.png").exists() and os.path.exists(src2)
    src3 = _make(tmp_path, "c.png")
    batch_ops.execute(batch_ops.plan([src3], str(dest), action="move"),
                      dry_run=False)
    assert (dest / "c.png").exists() and not os.path.exists(src3)


def test_filters_and_duplicate_destinations(tmp_path):
    a = _make(tmp_path, "keep_me.png")
    b = _make(tmp_path, "skip_me.jpg")
    sub = tmp_path / "sub"
    sub.mkdir()
    twin = _make(sub, "keep_me.png")
    entries = batch_ops.plan(
        [a, b, twin], str(tmp_path / "out"), action="copy",
        filters={"extensions": ["png"], "name_contains": "keep"})
    statuses = [e["status"] for e in entries]
    assert statuses == ["ok", "skip-filter", "skip-duplicate"]


def test_unknown_profile_and_action_rejected(tmp_path):
    with pytest.raises(ValueError):
        batch_ops.plan([], str(tmp_path), profile="resize-half")
    with pytest.raises(ValueError):
        batch_ops.plan([], str(tmp_path), action="rename")


@pytest.mark.usefixtures("bypass_access_guard")
def test_batch_route_dry_run_then_run(tmp_path, monkeypatch):
    import Rems_Dl
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr(Rems_Dl.shared, "MASTER_FOLDER", str(tmp_path))
    _make(tmp_path, "pic.png")
    http = Rems_Dl.app.test_client()
    payload = {"filepaths": ["pic.png"], "dest_dir": "batch-out",
               "profile": "jpeg-web"}
    r = http.post("/api/gallery/batch", json=payload)
    assert r.status_code == 200, r.data
    assert r.get_json()["dry_run"] is True  # default: preview only
    assert not (tmp_path / "batch-out").exists()
    r = http.post("/api/gallery/batch", json={**payload, "dry_run": False})
    assert r.get_json()["done"] == 1
    assert (tmp_path / "batch-out" / "pic.jpg").exists()
    r = http.post("/api/gallery/batch",
                  json={**payload, "dest_dir": "/etc/batch-out"})
    assert r.status_code == 403  # destination containment
