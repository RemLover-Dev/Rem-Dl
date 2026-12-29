import pytest

import Rems_Dl

pytestmark = pytest.mark.usefixtures("bypass_access_guard")
from core.database import DatabaseManager

def _post(client, payload):
    return client.post("/api/favorites", json=payload, headers={"User-Agent": "RemsDlDesktopApp/1.0"}).get_json()["favorites"]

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
