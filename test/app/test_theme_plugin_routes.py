"""Route-level T2: theme import/assign/export + plugin approve/external."""
import json
import os

import pytest

pytestmark = pytest.mark.usefixtures("bypass_access_guard")

from core.plugins import PluginManager
from Rems_Dl import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    manager = PluginManager(plugins_dir=str(tmp_path / "plugins"),
                            state_file=str(tmp_path / "plugins.json"))
    monkeypatch.setattr("core.plugins._manager", manager)
    return app.test_client(), manager


THEME = {"name": "Route Pink", "variant": "dark",
         "colors": {"accent": "#ff5fa2", "background": "#120a12",
                    "surface": "#1c111c", "text": "#fff5f9"}}


def test_theme_routes_import_assign_export_delete(client):
    http, _manager = client
    r = http.post("/api/themes/import", json={"text": json.dumps(THEME)})
    assert r.status_code == 200 and r.get_json()["success"]
    r = http.post("/api/themes/assign",
                  json={"variant": "dark", "id": "route-pink-dark"})
    assert r.status_code == 200
    r = http.get("/api/themes")
    data = r.get_json()
    assert data["assignment"]["dark"] == "route-pink-dark"
    assert any(t["id"] == "rem-pink-dark" for t in data["themes"])
    r = http.get("/api/themes/export?id=route-pink-dark")
    assert r.status_code == 200
    assert json.loads(r.data)["colors"]["accent"] == "#ff5fa2"
    r = http.post("/api/themes/delete", json={"id": "route-pink-dark"})
    assert r.status_code == 200
    r = http.get("/api/themes")
    assert r.get_json()["assignment"]["dark"] == "rem-default-dark"


def test_theme_import_rejects_css_injection(client):
    http, _manager = client
    evil = dict(THEME, colors=dict(THEME["colors"],
                                   accent="url(https://evil.example)"))
    r = http.post("/api/themes/import", json={"theme": evil})
    assert r.status_code == 400
    assert any("colors.accent" in e for e in r.get_json()["errors"])


def _drop_external(manager):
    folder = os.path.join(manager.plugins_dir, "tool")
    os.makedirs(folder)
    with open(os.path.join(folder, "plugin.json"), "w",
              encoding="utf-8") as fh:
        json.dump({"id": "tool", "name": "Tool", "version": "1.0.0",
                   "type": "external-tool",
                   "capabilities": ["read-state", "run-commands"]}, fh)


def test_plugin_routes_approve_external_flow(client):
    http, manager = client
    _drop_external(manager)
    r = http.get("/api/plugins")
    plugin = r.get_json()["plugins"][0]
    assert plugin["trust"] == "untrusted" and plugin["enabled"] is False
    # Approval without explicit confirmation is refused.
    r = http.post("/api/plugins/approve",
                  json={"id": "tool", "hash": plugin["hash"]})
    assert r.status_code == 400
    r = http.post("/api/plugins/approve",
                  json={"id": "tool", "hash": plugin["hash"],
                        "confirm": True})
    assert r.status_code == 200
    token = r.get_json()["token"]
    assert token
    r = http.post("/api/plugins/enable", json={"id": "tool", "enabled": True})
    assert r.status_code == 200
    http.post("/api/plugins/state", json={
        "current": {"id": 1, "filename": "a.jpg", "evil": "x"},
        "list": [{"id": 1, "filename": "a.jpg"}], "selection": [1]})
    headers = {"X-Rems-Plugin-Token": token}
    r = http.get("/api/plugins/external/state", headers=headers,
                 environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert r.status_code == 200
    state = r.get_json()["state"]
    assert state["current"] == {"id": 1, "filename": "a.jpg"}
    # Allowlist only, no arguments.
    r = http.post("/api/plugins/external/command", headers=headers,
                  json={"command": "viewer.next", "arg": "rm -rf"},
                  environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert r.status_code == 400
    r = http.post("/api/plugins/external/command", headers=headers,
                  json={"command": "viewer.next"},
                  environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert r.status_code == 200
    r = http.get("/api/plugins/commands/pending")
    assert [c["command"] for c in r.get_json()["commands"]] == ["viewer.next"]
    # Bad token and non-loopback both fail at the route too.
    r = http.get("/api/plugins/external/state",
                 headers={"X-Rems-Plugin-Token": "wrong"},
                 environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert r.status_code == 401
    r = http.get("/api/plugins/external/state", headers=headers,
                 environ_base={"REMOTE_ADDR": "192.168.1.5"})
    assert r.status_code == 401


def test_theme_import_object_body_size_cap(client):
    http, _manager = client
    from core.theme_packs import MAX_THEME_BYTES
    big = dict(THEME, padding="y" * (MAX_THEME_BYTES + 1))
    r = http.post("/api/themes/import", json={"theme": big})
    assert r.status_code == 413


def test_theme_slug_collision_import_and_delete_one(client):
    http, _manager = client
    ids = []
    try:
        for name, accent in (("Collide!", "#ff5fa2"),
                             ("Collide?", "#00ff00")):
            theme = dict(THEME, name=name,
                         colors=dict(THEME["colors"], accent=accent))
            r = http.post("/api/themes/import", json={"theme": theme})
            assert r.status_code == 200, r.get_json()
            ids.append(r.get_json()["theme"]["id"])
        assert ids == ["collide-dark", "collide-dark-2"]
        # Deleting one colliding pack leaves the other standing.
        r = http.post("/api/themes/delete", json={"id": ids[0]})
        assert r.status_code == 200
        themes = http.get("/api/themes").get_json()["themes"]
        remaining = [t["id"] for t in themes if t["id"].startswith("collide")]
        assert remaining == ["collide-dark-2"]
    finally:
        for tid in ids:
            http.post("/api/themes/delete", json={"id": tid})


def test_theme_remove_builtin_dl_assign_restore(client):
    http, _manager = client
    # Any pack serves either slot: dark pack assigned to light (L).
    r = http.post("/api/themes/assign",
                  json={"variant": "light", "id": "rem-pink-dark"})
    assert r.status_code == 200
    assert r.get_json()["assignment"]["light"] == "rem-pink-dark"
    # Built-in removal hides it and clears its slot to the default.
    r = http.post("/api/themes/delete", json={"id": "rem-pink-dark"})
    assert r.status_code == 200
    data = http.get("/api/themes").get_json()
    assert not any(t["id"] == "rem-pink-dark" for t in data["themes"])
    assert data["assignment"]["light"] == "rem-default-light"
    assert "rem-pink-dark" in data["removed"]
    # Removed pack cannot be assigned or exported.
    assert http.post("/api/themes/assign", json={
        "variant": "dark", "id": "rem-pink-dark"}).status_code == 404
    assert http.get(
        "/api/themes/export?id=rem-pink-dark").status_code == 404
    # Restore brings it back.
    r = http.post("/api/themes/restore", json={})
    assert r.status_code == 200 and r.get_json()["removed"] == []
    data = http.get("/api/themes").get_json()
    assert any(t["id"] == "rem-pink-dark" for t in data["themes"])
