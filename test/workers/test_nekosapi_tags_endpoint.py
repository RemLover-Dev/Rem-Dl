"""POST /api/tags/nekosapi serves the whole harvested vocabulary for the dropdown."""
import pytest

pytestmark = pytest.mark.usefixtures("bypass_access_guard")
import json
import os
import time

import Rems_Dl

HEADERS = {"User-Agent": "RemsDlDesktopApp/1.0"}
TAGS = ["catgirl", "blue_hair", "tail", "glasses"]


def _pin(tmp_path, monkeypatch, tags=TAGS, age_s=0):
    monkeypatch.setattr(Rems_Dl, "DATABASE_DIR", str(tmp_path))
    monkeypatch.setattr(Rems_Dl, "_nekosapi_live_cache", {"tags": [], "at": 0.0})
    at = time.time() - age_s
    with open(os.path.join(str(tmp_path), "nekosapi_live_tags.json"), "w", encoding="utf-8") as f:
        json.dump({"tags": list(tags), "at": at}, f)

    def boom(*a, **k):
        raise AssertionError("fresh disk cache must not trigger a live harvest")

    monkeypatch.setattr(Rems_Dl, "get_session", boom)


def test_no_query_returns_full_list(tmp_path, monkeypatch):
    _pin(tmp_path, monkeypatch)
    resp = Rems_Dl.app.test_client().post("/api/tags/nekosapi", headers=HEADERS, json={})
    assert resp.status_code == 200
    assert resp.get_json() == TAGS


def test_single_char_query_returns_full_list(tmp_path, monkeypatch):
    # the dropdown's own request has no query; a 1-char leftover still gets everything
    _pin(tmp_path, monkeypatch)
    resp = Rems_Dl.app.test_client().post("/api/tags/nekosapi", headers=HEADERS, json={"query": "c"})
    assert resp.get_json() == TAGS


def test_two_char_query_prefix_filters(tmp_path, monkeypatch):
    _pin(tmp_path, monkeypatch)
    resp = Rems_Dl.app.test_client().post("/api/tags/nekosapi", headers=HEADERS, json={"query": "ta"})
    assert resp.get_json() == ["tail"]


def test_disk_load_preserves_saved_timestamp(tmp_path, monkeypatch):
    # resetting "at" to now on startup kept a day-old vocabulary fresh
    # forever; the in-memory stamp must stay the saved one
    _pin(tmp_path, monkeypatch, age_s=3600)
    saved_at = json.loads(
        (tmp_path / "nekosapi_live_tags.json").read_text())["at"]
    resp = Rems_Dl.app.test_client().post("/api/tags/nekosapi", headers=HEADERS, json={})
    assert resp.get_json() == TAGS
    assert Rems_Dl._nekosapi_live_cache["at"] == saved_at


def test_failed_harvest_does_not_stamp_stale_tags_fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(Rems_Dl, "DATABASE_DIR", str(tmp_path))
    monkeypatch.setattr(Rems_Dl, "_nekosapi_live_cache",
                        {"tags": list(TAGS), "at": 123.0})

    class _Resp:
        status_code = 503

        def json(self):
            return {}

    class _Sess:
        def get(self, url, params=None, timeout=None):
            return _Resp()

    monkeypatch.setattr(Rems_Dl, "get_session", lambda site, cfg: _Sess())
    Rems_Dl._harvest_nekosapi_tags(time.time(), list(TAGS))
    # cache stamp untouched and nothing written: next request retries
    assert Rems_Dl._nekosapi_live_cache["at"] == 123.0
    assert not (tmp_path / "nekosapi_live_tags.json").exists()


def test_query_caps_at_50(tmp_path, monkeypatch):
    tags = [f"tag{i:03d}" for i in range(80)]
    _pin(tmp_path, monkeypatch, tags=tags)
    resp = Rems_Dl.app.test_client().post("/api/tags/nekosapi", headers=HEADERS, json={"query": "tag"})
    assert len(resp.get_json()) == 50
