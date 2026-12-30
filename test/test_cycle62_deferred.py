"""Cycle 62 deferred-queue regressions.

- bool("false") routes: extension toggle and planning completed must
  reject non-boolean values instead of treating "false" as True.
- favourite_batch: matched/missing split "already in target state"
  from "every id stale".
- planning import: one batch load/save, dedupe within the paste,
  note/rating caps, truncation reported; normalize size cap.
"""
import pytest

from core.database import DatabaseManager

pytestmark = pytest.mark.usefixtures("bypass_access_guard")

H = {"User-Agent": "RemsDlDesktopApp/1.0"}


@pytest.fixture()
def client():
    import Rems_Dl
    Rems_Dl.app.config["TESTING"] = True
    with Rems_Dl.app.test_client() as c:
        yield c


@pytest.fixture(autouse=True)
def fresh_planning():
    DatabaseManager.clear_planning_list("all")
    yield
    DatabaseManager.clear_planning_list("all")


def test_extension_toggle_rejects_string_false(client, monkeypatch):
    monkeypatch.delenv("REMS_ALLOW_LOCAL_EXT", raising=False)
    r = client.post("/api/extensions/toggle",
                    json={"id": "whatever", "enabled": "false"}, headers=H)
    assert r.status_code == 400
    # a real false still reaches the disable path (unknown id -> ok False,
    # but never the enable gate)
    r = client.post("/api/extensions/toggle",
                    json={"id": "whatever", "enabled": False}, headers=H)
    assert r.status_code == 200
    assert r.get_json()["enabled"] is False


def test_planning_completed_rejects_string_false(client):
    entry = DatabaseManager.add_planning_entry("dan", "rem")
    r = client.post("/api/planning/update",
                    json={"id": entry["id"], "completed": "false"}, headers=H)
    assert r.status_code == 400
    stored = DatabaseManager.load_planning_list()[0]
    assert stored["completed"] is False


def test_favourite_batch_matched_missing(client, monkeypatch):
    from core import shared
    gal = {"images": [{"id": "a", "favourite": True},
                      {"id": "b", "favourite": False}]}

    class Store:
        def set_favourite(self, gid, value):
            pass

    monkeypatch.setattr(shared, "load_gallery", lambda: gal)
    monkeypatch.setattr(shared, "_store", lambda: Store())
    # all already in target state: flipped 0 but matched 1, missing 0
    r = client.post("/api/gallery/favourite_batch",
                    json={"ids": ["a"], "favourite": True}, headers=H)
    assert r.get_json() == {"success": True, "flipped": 0, "matched": 1,
                            "missing": 0, "favourite": True}
    # stale ids only: flipped 0, matched 0, missing 2
    r = client.post("/api/gallery/favourite_batch",
                    json={"ids": ["x", "y"], "favourite": True}, headers=H)
    body = r.get_json()
    assert (body["flipped"], body["matched"], body["missing"]) == (0, 0, 2)


def test_planning_batch_add_dedupes_and_orders():
    DatabaseManager.add_planning_entry("dan", "existing")
    added, skipped = DatabaseManager.add_planning_entries([
        ("dan", "one", "", ""),
        ("dan", "existing", "", ""),   # duplicate of stored
        ("kona", "two", "rating:g", "n"),
        ("dan", "one", "", ""),        # duplicate within the paste
        ("", "nope", "", ""),          # invalid
    ])
    assert len(added) == 2 and skipped == 3
    tags = [e["tags"] for e in DatabaseManager.load_planning_list()]
    # sequential insert-at-0 semantics: last added first
    assert tags == ["two", "one", "existing"]


def test_planning_batch_add_single_save(monkeypatch):
    saves = []
    real_save = DatabaseManager.save_planning_list
    monkeypatch.setattr(DatabaseManager, "save_planning_list",
                        lambda data: (saves.append(len(data)), real_save(data)))
    DatabaseManager.add_planning_entries(
        [("dan", f"tag{i}", "", "") for i in range(50)])
    assert saves == [50]  # one whole-list write, not fifty


def test_planning_import_route_caps_and_truncation(client):
    rows = [{"site": "dan", "tags": "rem"},
            {"site": "dan", "tags": "rem"},                      # duplicate
            {"site": "dan", "tags": "x", "note": "n" * 501},     # note cap
            {"site": "nope", "tags": "y"}]                       # unknown site
    r = client.post("/api/planning/import", json={"rows": rows}, headers=H)
    body = r.get_json()
    assert body == {"success": True, "added": 1, "skipped": 3,
                    "truncated": False}
    assert [e["tags"] for e in DatabaseManager.load_planning_list()] == ["rem"]


def test_planning_normalize_size_cap(client):
    r = client.post("/api/planning/normalize",
                    json={"text": "x" * 1_000_001}, headers=H)
    assert r.status_code == 413


def test_planning_batch_survives_legacy_nonstring_rows():
    DatabaseManager.save_planning_list(
        [{"id": "x", "site": ["dan"], "tags": {"a": 1}, "rating": 5,
          "note": None},
         "not-a-dict"])
    added, skipped = DatabaseManager.add_planning_entries(
        [("dan", "rem", "", "")])
    assert len(added) == 1 and skipped == 0
