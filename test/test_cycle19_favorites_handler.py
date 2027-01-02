import pytest

import Rems_Dl
from core import database

pytestmark = pytest.mark.usefixtures("bypass_access_guard")


@pytest.fixture(autouse=True)
def _isolated_favorites(tmp_path, monkeypatch):
    """Point the favorites store at a per-test file.

    conftest already redirects FAV_TAGS_FILE to a session temp dir, but
    that file is shared by the whole session: residue from an earlier
    test (or a crashed run) could pre-seed these entries and make the
    idempotency assertions pass/fail for the wrong reason.
    """
    monkeypatch.setattr(database, "FAV_TAGS_FILE", str(tmp_path / "fav_tags.json"))


def _post(client, payload):
    resp = client.post("/api/favorites", json=payload,
                       headers={"User-Agent": "RemsDlDesktopApp/1.0"})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()["favorites"]


def test_add_idempotent_and_remove_idempotent():
    client = Rems_Dl.app.test_client()
    entry = {"site": "danbooru", "tag": "cycle19_tag"}
    favs = _post(client, {**entry, "action": "add"})
    assert favs.count(entry) == 1
    favs = _post(client, {**entry, "action": "add"})  # retry
    assert favs.count(entry) == 1
    favs = _post(client, {**entry, "action": "remove"})
    assert entry not in favs
    favs = _post(client, {**entry, "action": "remove"})
    assert entry not in favs


def test_legacy_toggle_still_works():
    client = Rems_Dl.app.test_client()
    entry = {"site": "danbooru", "tag": "cycle19_legacy"}
    assert entry in _post(client, entry)
    assert entry not in _post(client, entry)


def test_unknown_action_is_rejected_not_toggled():
    # A typo'd action must not silently toggle the favorite; only a
    # missing action keeps the legacy toggle behaviour.
    client = Rems_Dl.app.test_client()
    entry = {"site": "danbooru", "tag": "cycle19_unknown"}
    resp = client.post("/api/favorites", json={**entry, "action": "bogus"})
    assert resp.status_code == 400
    assert entry not in _post(client, {**entry, "action": "remove"})
