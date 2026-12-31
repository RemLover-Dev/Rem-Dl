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
    entries = batch_ops.plan([src], str(dest), profile="jpeg-web",
                   roots=[str(tmp_path)])
    assert entries[0]["status"] == "ok"
    assert entries[0]["dst"].endswith(os.path.join("out", "a.jpg"))
    result = batch_ops.execute(entries, dry_run=True, roots=[str(tmp_path)])
    assert result["done"] == 1 and "WOULD CONVERT" in result["log"][0]
    assert not dest.exists()


def test_convert_copy_move_and_no_clobber(tmp_path):
    src = _make(tmp_path)
    dest = tmp_path / "out"
    entries = batch_ops.plan([src], str(dest), profile="png-lossless",
                   roots=[str(tmp_path)])
    result = batch_ops.execute(entries, dry_run=False, roots=[str(tmp_path)])
    assert result["done"] == 1 and (dest / "a.png").exists()
    assert Image.open(dest / "a.png").size == (30, 20)  # never resized
    # second run: destination exists -> skipped, bytes untouched
    before = (dest / "a.png").read_bytes()
    again = batch_ops.plan([src], str(dest), profile="png-lossless",
                   roots=[str(tmp_path)])
    assert again[0]["status"] == "skip-exists"
    assert batch_ops.execute(again, dry_run=False, roots=[str(tmp_path)])["skipped"] == 1
    assert (dest / "a.png").read_bytes() == before
    # copy keeps the exact name; move removes the source
    src2 = _make(tmp_path, "b.png")
    batch_ops.execute(
        batch_ops.plan([src2], str(dest), action="copy",
                       roots=[str(tmp_path)]),
        dry_run=False, roots=[str(tmp_path)])
    assert (dest / "b.png").exists() and os.path.exists(src2)
    src3 = _make(tmp_path, "c.png")
    batch_ops.execute(
        batch_ops.plan([src3], str(dest), action="move",
                       roots=[str(tmp_path)]),
        dry_run=False, roots=[str(tmp_path)])
    assert (dest / "c.png").exists() and not os.path.exists(src3)


def test_filters_and_duplicate_destinations(tmp_path):
    a = _make(tmp_path, "keep_me.png")
    b = _make(tmp_path, "skip_me.jpg")
    sub = tmp_path / "sub"
    sub.mkdir()
    twin = _make(sub, "keep_me.png")
    entries = batch_ops.plan(
        [a, b, twin], str(tmp_path / "out"), action="copy",
        filters={"extensions": ["png"], "name_contains": "keep"},
        roots=[str(tmp_path)])
    statuses = [e["status"] for e in entries]
    assert statuses == ["ok", "skip-filter", "skip-duplicate"]


def test_unknown_profile_and_action_rejected(tmp_path):
    with pytest.raises(ValueError):
        batch_ops.plan([], str(tmp_path), profile="resize-half",
                       roots=[str(tmp_path)])
    with pytest.raises(ValueError):
        batch_ops.plan([], str(tmp_path), action="rename",
                       roots=[str(tmp_path)])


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


def test_batch_containment_enforced_by_batch_ops(tmp_path):
    """plan/execute refuse paths outside roots themselves — the route
    check is not the only barrier (CodeQL path-injection fixes)."""
    src = _make(tmp_path, "inside.png")
    outside_dir = tmp_path.parent / (tmp_path.name + "-outside")
    outside_dir.mkdir(exist_ok=True)
    outside = _make(outside_dir, "outside.png")
    roots = [str(tmp_path)]
    # destination outside roots: hard error, nothing planned
    with pytest.raises(ValueError):
        batch_ops.plan([src], str(outside_dir), action="copy", roots=roots)
    # source outside roots: error entry, never ok
    entries = batch_ops.plan([outside], str(tmp_path / "out"),
                             action="copy", roots=roots)
    assert entries[0]["status"] == "error"
    assert "outside" in entries[0]["reason"]
    # a tampered ok-entry pointing outside fails at execute time
    entries = batch_ops.plan([src], str(tmp_path / "out"),
                             action="copy", roots=roots)
    assert entries[0]["status"] == "ok"
    entries[0]["dst"] = str(outside_dir / "stolen.png")
    result = batch_ops.execute(entries, dry_run=False, roots=roots)
    assert result["failed"] == 1 and result["done"] == 0
    assert not (outside_dir / "stolen.png").exists()


@pytest.mark.usefixtures("bypass_access_guard")
def test_batch_route_error_messages_are_curated(tmp_path, monkeypatch):
    """Validation errors reach the client only through the allowlist:
    no exception text (paths, reprs) in the response."""
    import Rems_Dl
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr(Rems_Dl.shared, "MASTER_FOLDER", str(tmp_path))
    _make(tmp_path, "pic.png")
    http = Rems_Dl.app.test_client()
    r = http.post("/api/gallery/batch", json={
        "filepaths": ["pic.png"], "dest_dir": "batch-out",
        "profile": "/etc/passwd-profile"})
    assert r.status_code == 400
    assert r.get_json()["error"] == "unknown batch profile"
    r = http.post("/api/gallery/edit_export", json={
        "filepath": "pic.png", "crop": None,
        "ops": [{"type": "/etc/passwd-op"}]})
    assert r.status_code == 400
    assert r.get_json()["error"] == "unknown annotation op type"
    assert "/etc" not in r.get_data(as_text=True)
