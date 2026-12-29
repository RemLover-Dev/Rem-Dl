import pathlib

import pytest

import Rems_Dl

pytestmark = pytest.mark.usefixtures("bypass_access_guard")

ROOT = pathlib.Path(__file__).resolve().parent.parent
INDEX = (ROOT / "web/index.html").read_text(encoding="utf-8")
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")
HDR = {"User-Agent": "RemsDlDesktopApp/1.0"}


def test_malformed_job_cannot_poison_queue():
    # queue_add appends before _queue_entry runs: a non-str tag/category
    # used to crash on append and then on every later queue emission
    before = {k: list(v) for k, v in Rems_Dl.DOWNLOAD_QUEUES.items()}
    for payload in ({"worker": "neko", "category": 123},
                    {"worker": [], "tag": "x"},
                    {"worker": "neko", "tag": None, "category": ["x"]},
                    {"worker": 7, "tag": "x"}):
        Rems_Dl.handle_queue_add(payload)  # must not raise
        Rems_Dl.handle_start_worker(payload)
    assert {k: list(v) for k, v in Rems_Dl.DOWNLOAD_QUEUES.items()} == before
    Rems_Dl._emit_queue_state()  # emission still works


def test_queue_entry_is_total():
    assert Rems_Dl._queue_entry({"worker": [], "tag": 123}) == {
        "site": "?", "tag": "?"}
    assert Rems_Dl._queue_entry({"worker": "neko", "tag": " rem "}) == {
        "site": "neko", "tag": "rem"}


def test_normalize_job_sanitizes_containers():
    job = {"worker": "neko", "tag": "x", "net_config": "junk",
           "exclusions": ["a", 1, None, "b"]}
    assert Rems_Dl._normalize_job(job)
    assert job["net_config"] == {}
    assert job["exclusions"] == ["a", "b"]
    assert not Rems_Dl._normalize_job({"worker": "neko", "user_id": 42})


def test_queue_ops_tolerate_unhashable_site():
    for handler in (Rems_Dl.handle_queue_move, Rems_Dl.handle_queue_cancel,
                    Rems_Dl.handle_queue_bump):
        handler({"site": [], "index": 0, "from": 0, "to": 1})


def test_malformed_http_inputs_are_400_not_500():
    client = Rems_Dl.app.test_client()
    assert client.post("/api/folder", json={"folder": 123},
                       headers=HDR).status_code == 400
    assert client.post("/api/extensions/check_update",
                       json={"id": 123, "repo": []},
                       headers=HDR).status_code == 400


def test_gallery_dim_token_digit_limit():
    conds, _ = Rems_Dl._parse_dim_terms("h:<" + "9" * 5000)
    assert conds and conds[0][2] == 999999999




SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")


def test_enhanced_select_disabled_mirrored():
    assert "trigger.disabled = select.disabled" in SCRIPT
    assert "if (select.disabled || opt.disabled) return;" in SCRIPT
    assert 'setSelectValue(methodSelect, "and")' in SCRIPT


def test_viewer_cooldown_only_swallows_repeat():
    assert "if (e.repeat) return;" in SCRIPT


def test_autosuggest_active_index_reset():
    assert "activeIndex = -1; cfg.showSubtags" in SCRIPT


def test_thumb_retry_not_double_wired():
    assert "i.onerror = () => thumbRetry(i)" not in SCRIPT


def test_dead_call_actions_removed():
    for dead in ("startFullscreenKeyCapture:", "cancelFullscreenKeyCapture:",
                 "captureFullscreenKey:"):
        assert dead not in UX
