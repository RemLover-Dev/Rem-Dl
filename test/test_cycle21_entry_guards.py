import pathlib

import pytest

import Rems_Dl

pytestmark = pytest.mark.usefixtures("bypass_access_guard")

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = (ROOT / "Rems_Dl.py").read_text(encoding="utf-8")
JS = (ROOT / "web/js/script.js").read_text(encoding="utf-8")


def test_api_settings_malformed_json_is_400_not_false_success():
    client = Rems_Dl.app.test_client()
    r = client.post("/api/api-settings", data="{bad json",
                    content_type="application/json",
                    headers={"User-Agent": "RemsDlDesktopApp/1.0"})
    assert r.status_code == 400
    r = client.post("/api/api-settings", json=["not", "a", "dict"],
                    headers={"User-Agent": "RemsDlDesktopApp/1.0"})
    assert r.status_code == 400


def test_favorites_rejects_bad_types():
    client = Rems_Dl.app.test_client()
    for payload in ({"site": 1, "tag": "x"}, {"site": "dan", "tag": None},
                    {"site": " ", "tag": "x"}, ["nope"]):
        r = client.post("/api/favorites", json=payload,
                        headers={"User-Agent": "RemsDlDesktopApp/1.0"})
        assert r.status_code == 400, payload


def test_socket_handlers_tolerate_non_dict_payloads():
    for handler in (Rems_Dl.handle_start_worker, Rems_Dl.handle_queue_add,
                    Rems_Dl.handle_stop_worker, Rems_Dl.handle_queue_move,
                    Rems_Dl.handle_queue_cancel, Rems_Dl.handle_queue_bump):
        handler("junk")  # must not raise
        handler(None)
        handler([1, 2])


def test_tab_close_timer_rechecks_connected_sids():
    assert "a tab reconnected after the timer was armed" in SRC
    assert SRC.count("with _CONNECTED_LOCK:") >= 3


def test_js_guards_pinned():
    assert "_apiSettingsLoaded" in JS
    assert "favoriteTags.slice()" in JS
    assert "_favoriteSeq" in JS
    # START commits a typed-but-uncommitted tag like queue-add does
    start = JS.split("function startWorker")[1].split("function addWorkerToQueue")[0]
    assert "PENDING_TAG_ADD[workerName]" in start
