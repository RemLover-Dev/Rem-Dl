import os
import time

import pytest

pytestmark = pytest.mark.usefixtures("bypass_access_guard")

# import Rems_Dl with the same env snapshot/restore dance as
# test_download_queue, so load_dotenv side effects don't leak into test_settings
_ENV_KEYS = [
    "USE_PROXY", "PROXY_URL", "VERIFY_TLS", "PIXIV_REFRESH_TOKEN",
]
_env_before = {k: os.environ.get(k) for k in _ENV_KEYS}

import core.pixiv_notify as pn
import Rems_Dl
from core import notifications

for _k, _v in _env_before.items():
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v


def _work(wid, user=7, title=None, name="Artist"):
    return {
        "id": wid,
        "title": title or f"work {wid}",
        "user": {"id": user, "name": name},
        "image_urls": {"square_medium": f"https://i.pximg.net/thumb/{wid}.jpg"},
        "create_date": "2026-09-30T12:00:00+09:00",
    }


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(notifications, "NOTIF_FILE", str(tmp_path / "notifications.json"))
    monkeypatch.setattr(notifications, "LEGACY_PIXIV_FILE", str(tmp_path / "legacy_missing.json"))
    monkeypatch.setattr(notifications, "_migration_done", True)
    pn.STATE.update({"error": "", "checking": False, "last_new": 0, "pending_toast": 0})
    return tmp_path


def test_ingest_dedup(store):
    fresh = pn.ingest([_work(1), _work(2), _work(3)])
    assert [e["work_id"] for e in fresh] == ["1", "2", "3"]
    again = pn.ingest([_work(1), _work(2), _work(3)])
    assert again == []
    assert len(pn.load_items()) == 3


def test_persistence_across_restart(store):
    pn.ingest([_work(1), _work(2)])
    pn.mark_read(["1"])
    # fresh read from disk = simulated app restart
    items = pn.load_items()
    assert [i["work_id"] for i in items] == ["1", "2"]
    assert {i["work_id"]: i["read"] for i in items} == {"1": True, "2": False}
    assert pn.last_check_ts() == 0  # no check stamped yet


def test_read_vs_unread(store):
    pn.ingest([_work(1), _work(2), _work(3)])
    assert pn.unread_count() == 3
    assert pn.mark_read() == 0
    pn.ingest([_work(4)])
    assert pn.unread_count() == 1
    assert pn.mark_read(["4"]) == 0
    pn.ingest([_work(5), _work(6)])
    assert pn.mark_read(["5"]) == 1  # subset marking leaves 6 unread


def test_startup_discovery_and_toast(store, monkeypatch):
    monkeypatch.setattr(pn, "_get_config_fn", lambda: {"refresh_token": "tok"})
    monkeypatch.setattr(pn, "_build_api", lambda cfg: object())
    batch = [_work(1), _work(2), _work(3)]
    monkeypatch.setattr(pn, "_fetch_works",
                        lambda api, known: [w for w in batch if str(w["id"]) not in known])
    res = pn.run_check()
    assert res["error"] == "" and res["new"] == 3
    assert pn.take_pending_toast() == 3
    assert pn.take_pending_toast() == 0
    # next launch finds nothing new -> no toast
    assert pn.run_check()["new"] == 0
    assert pn.take_pending_toast() == 0


def test_multi_upload_batch(store, monkeypatch):
    monkeypatch.setattr(pn, "_get_config_fn", lambda: {"refresh_token": "tok"})
    monkeypatch.setattr(pn, "_build_api", lambda cfg: object())
    seen = []
    monkeypatch.setattr(pn, "_fetch_works",
                        lambda api, known: [w for w in seen if str(w["id"]) not in known])
    seen.extend([_work(1, user=9), _work(2, user=9), _work(3, user=9)])
    assert pn.run_check()["new"] == 3
    seen.extend([_work(4, user=9), _work(5, user=9)])
    assert pn.run_check()["new"] == 2  # same artist, later batch: 3 + 2 = 5
    assert len(pn.load_items()) == 5


def test_auth_failure_isolated(store, monkeypatch):
    monkeypatch.setattr(pn, "_get_config_fn", lambda: {"refresh_token": "bad"})
    monkeypatch.setattr(pn, "_build_api",
                        lambda cfg: (_ for _ in ()).throw(ValueError("Invalid refresh token")))
    res = pn.run_check()
    assert res["new"] == 0
    assert "refresh token" in res["error"].lower()
    assert pn.load_items() == []
    assert pn.STATE["pending_toast"] == 0


def test_invalid_refresh_token_logs_steps(store, monkeypatch):
    # the hint must fire on a dead token, not just a missing one
    from workers.pixiv import PixivAppAPI
    lines = []
    monkeypatch.setattr(pn, "_log_fn", lines.append)
    monkeypatch.setattr(pn, "_hint_logged", False)

    class _Resp:
        status_code = 400
        text = '{"has_error":true,"errors":{"system":{"code":1508}}}'

    class _Session:
        headers = {}

        def post(self, *a, **k):
            return _Resp()

    api = PixivAppAPI(_Session(), lambda *a, **k: None, "dead-token")
    with pytest.raises(ValueError, match="Invalid refresh token"):
        api.login()
    text = "\n".join(lines)
    assert "Get login URL" in text and "callback?state=" in text
    # once per app run — a second failed login must not repeat the steps
    lines.clear()
    with pytest.raises(ValueError):
        api.login()
    assert lines == []


def test_missing_token_reported_not_raised(store, monkeypatch):
    monkeypatch.setattr(pn, "_get_config_fn", dict)
    res = pn.run_check()
    assert res["new"] == 0 and "refresh token" in res["error"].lower()
    assert pn.load_items() == []
    # a failing check still stamps the clock so it cannot hot-loop
    assert pn.last_check_ts() > 0


def test_missing_token_logs_steps_once(store, monkeypatch):
    lines = []
    monkeypatch.setattr(pn, "_get_config_fn", dict)
    monkeypatch.setattr(pn, "_log_fn", lines.append)
    monkeypatch.setattr(pn, "_hint_logged", False)
    res = pn.run_check()
    assert res["new"] == 0
    text = "\n".join(lines)
    assert "Settings" in text and "Get login URL" in text
    assert "app-api.pixiv.net/web/v1/login" in text
    assert "callback?state=" in text
    # once per app run — later scans must not spam the console
    lines.clear()
    pn.run_check()
    assert lines == []


def test_interval_is_30_minutes(store):
    assert pn.interval_minutes() == 30


def test_timer_counts_while_closed(store):
    # never checked -> due immediately (scan once the app is open)
    assert pn.seconds_until_due() == 0
    # checked 10 min ago -> 20 min of wall-clock left
    pn._stamp_check(time.time() - 10 * 60)
    due = pn.seconds_until_due()
    assert 19 * 60 <= due <= 20 * 60
    # checked 3 h ago (PC was off) -> overdue, scan at once
    pn._stamp_check(time.time() - 180 * 60)
    assert pn.seconds_until_due() == 0


def test_official_pixiv_account_not_notified(store):
    fresh = pn.ingest([_work(1, name="pixiv事務局"), _work(2, name="Rem"),
                       _work(3, name="Pixiv")])
    assert [e["work_id"] for e in fresh] == ["2"]
    # skipped works stay unknown-but-unrecorded: no notification on rescans either
    assert pn.ingest([_work(1, name="pixiv事務局")]) == []


def test_navigation_payload_artist_id(store):
    (e,) = pn.ingest([_work(12345678, user=12345678, name="Rem")])
    # this is the value the ⚡ button fills into the Pixiv downloader
    assert e["artist_id"] == "12345678"
    assert e["thumb"].startswith("https://i.pximg.net/")
    assert e["read"] is False


def test_clear_does_not_renotify(store):
    pn.ingest([_work(1), _work(2)])
    pn.clear_items()
    assert pn.load_items() == []
    # cleared ids are remembered: next scan must not re-notify them
    assert pn.ingest([_work(1), _work(2)]) == []
    fresh = pn.ingest([_work(3)])
    assert [e["work_id"] for e in fresh] == ["3"]


def test_api_endpoints(store):
    client = Rems_Dl.app.test_client()
    client.environ_base["HTTP_USER_AGENT"] = "RemsDlDesktopApp test"
    data = client.get("/api/pixiv/notifications").get_json()
    assert data["items"] == [] and data["unread"] == 0
    assert data["interval_minutes"] == 30

    pn.ingest([_work(1), _work(2)])
    assert client.get("/api/pixiv/notifications").get_json()["unread"] == 2
    assert client.post("/api/pixiv/notifications/read", json={}).get_json()["unread"] == 0
    assert client.get("/api/pixiv/notifications").get_json()["unread"] == 0

    pn.ingest([_work(3)])
    r = client.post("/api/pixiv/notifications/clear")
    assert r.status_code == 200 and r.get_json()["unread"] == 0
    assert client.get("/api/pixiv/notifications").get_json()["items"] == []


def test_general_notifications_endpoint_mixes_sources(store):
    client = Rems_Dl.app.test_client()
    client.environ_base["HTTP_USER_AGENT"] = "RemsDlDesktopApp test"
    pn.ingest([_work(1)])
    notifications.ingest("gelbooru", [{"external_id": "g1", "title": "rem"}])
    data = client.get("/api/notifications?source=all").get_json()
    assert {i["source"] for i in data["items"]} == {"pixiv", "gelbooru"}
    assert data["unread"] == 2
    # the startup dot fetch returns counts only
    assert client.get("/api/notifications").get_json()["items"] == []
    assert client.post("/api/notifications/read", json={"source": "all"}).get_json()["unread"] == 0
    assert client.post("/api/notifications/clear", json={"source": "all"}).status_code == 200
    assert client.get("/api/notifications?source=all").get_json()["items"] == []


def test_thumb_rejects_foreign_hosts(store):
    client = Rems_Dl.app.test_client()
    client.environ_base["HTTP_USER_AGENT"] = "RemsDlDesktopApp test"
    assert client.get("/api/pixiv/notif_thumb?url=https://evil.example/x.jpg").status_code == 400
    assert client.get("/api/pixiv/notif_thumb?url=notaurl").status_code == 400


def test_oauth_code_exchange(store, monkeypatch):
    monkeypatch.setattr(Rems_Dl, "_PIXIV_OAUTH", {"verifier": ""})
    client = Rems_Dl.app.test_client()
    client.environ_base["HTTP_USER_AGENT"] = "RemsDlDesktopApp test"

    # code pasted before "Get login URL" -> clear guidance, no network
    r = client.post("/api/pixiv/exchange-cookie", json={"cookie": "AbCdEf123"})
    assert r.status_code == 400 and "Get login URL" in r.get_json()["error"]

    # start mirrors gallery-dl's oauth:pixiv URL and keeps the verifier
    r = client.post("/api/pixiv/oauth/start").get_json()
    assert r["success"]
    assert r["url"].startswith("https://app-api.pixiv.net/web/v1/login?client=pixiv-android")
    assert "code_challenge=" in r["url"] and "code_challenge_method=S256" in r["url"]
    assert Rems_Dl._PIXIV_OAUTH["verifier"]

    # gallery-dl's step-by-step text pasted instead of a code -> explicit error
    r = client.post("/api/pixiv/exchange-cookie",
                    json={"cookie": "1) Open your browser's Developer Tools (F12)"})
    assert r.status_code == 400 and "code" in r.get_json()["error"].lower()

    # full callback URL -> code extracted and exchanged with the stored verifier
    class _Resp:
        def json(self):
            return {"refresh_token": "NEW_TOK"}

    class _Session:
        def post(self, url, **kw):
            assert url == "https://oauth.secure.pixiv.net/auth/token"
            assert kw["data"]["code"] == "THECODE"
            assert kw["data"]["code_verifier"] == Rems_Dl._PIXIV_OAUTH["verifier"]
            return _Resp()

    monkeypatch.setattr(Rems_Dl, "_pixiv_session", lambda cookie=None: _Session())
    saved = {}
    monkeypatch.setattr(Rems_Dl.settings, "save_api_settings", lambda d: saved.update(d))
    monkeypatch.setattr(Rems_Dl.settings, "load_api_settings", lambda: {"pixiv_cookie": "old"})
    r = client.post("/api/pixiv/exchange-cookie", json={
        "cookie": "https://app-api.pixiv.net/web/v1/users/auth/pixiv/callback?state=x&code=THECODE"})
    body = r.get_json()
    assert body["success"] and body["refresh_token"] == Rems_Dl._SETTINGS_MASK
    assert body["refresh_token"] != "NEW_TOK"  # real token must not echo to the page
    assert saved["pixiv_refresh_token"] == "NEW_TOK"
    assert "pixiv_cookie" not in saved  # code path must not touch the cookie


def test_pixiv_session_proxy_respects_use_proxy(monkeypatch):
    # proxy off (default) -> direct connection; on -> configured proxy
    monkeypatch.setattr(Rems_Dl.settings, "get",
                        lambda k, d=None: {"use_proxy": False, "proxy_url": "http://127.0.0.1:10808"}.get(k, d))
    assert Rems_Dl._pixiv_session().proxies == {}
    monkeypatch.setattr(Rems_Dl.settings, "get",
                        lambda k, d=None: {"use_proxy": True, "proxy_url": "http://127.0.0.1:10808"}.get(k, d))
    s = Rems_Dl._pixiv_session()
    assert s.proxies["https"] == "http://127.0.0.1:10808"


# --- cycle 47: malformed API payloads / clock skew / close failures ---

def test_ingest_skips_malformed_works(store):
    fresh = pn.ingest([None, "x", 42, {"id": True}, {"id": 5, "user": "nope",
                       "image_urls": [], "title": 9}, _work(6)])
    assert [e["work_id"] for e in fresh] == ["5", "6"]
    e5 = fresh[0]
    assert e5["artist_name"] == "" and e5["thumb"] == "" and e5["title"] == ""
    assert pn.ingest(None) == []


def test_seconds_until_due_clamps_future_stamp(store):
    pn._stamp_check(time.time() + 10 * 3600)  # clock moved backwards
    assert pn.seconds_until_due() <= pn.interval_minutes() * 60


def test_fetch_works_tolerates_malformed_pages(store):
    class _API:
        def __init__(self, pages):
            self.pages = pages

        def _call(self, *_a):
            return self.pages.pop(0)

    assert pn._fetch_works(_API([None]), set()) == []
    assert pn._fetch_works(_API([{"illusts": "nope"}]), set()) == []
    works = pn._fetch_works(
        _API([{"illusts": [_work(1), None, "x"], "next_url": 42}]), set())
    assert [w["id"] for w in works] == [1]


def test_session_close_failure_does_not_mask_ingest(store, monkeypatch):
    monkeypatch.setattr(pn, "_get_config_fn", lambda: {"refresh_token": "tok"})

    class _Sess:
        def close(self):
            raise OSError("close boom")

    class _API:
        session = _Sess()

    monkeypatch.setattr(pn, "_build_api", lambda cfg: _API())
    monkeypatch.setattr(pn, "_fetch_works", lambda api, known: [_work(1)])
    res = pn.run_check()
    assert res == {"new": 1, "error": ""}
    assert pn.take_pending_toast() == 1



def test_stamp_failure_keeps_toast_and_never_raises(store, monkeypatch):
    monkeypatch.setattr(pn, "_get_config_fn", lambda: {"refresh_token": "tok"})
    monkeypatch.setattr(pn, "_build_api", lambda cfg: object())
    monkeypatch.setattr(pn, "_fetch_works", lambda api, known: [_work(7)])

    def boom(source, ts):
        raise OSError("disk full")

    monkeypatch.setattr(pn.notifications, "stamp_check", boom)
    res = pn.run_check()
    assert res == {"new": 1, "error": ""}
    assert pn.take_pending_toast() == 1
    # error path: stamp failure must not escape run_check either
    monkeypatch.setattr(pn, "_build_api",
                        lambda cfg: (_ for _ in ()).throw(RuntimeError("net")))
    res = pn.run_check()
    assert res["new"] == 0 and "net" in res["error"]


def test_start_watcher_thread_failure_unwedges(monkeypatch):
    monkeypatch.setitem(pn.STATE, "watching", False)

    class BadThread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("no threads")

    monkeypatch.setattr(pn.threading, "Thread", BadThread)
    with pytest.raises(RuntimeError):
        pn.start_watcher(dict, lambda msg: None)
    assert pn.STATE["watching"] is False


def test_notify_keeps_pending_toast_when_no_clients(store, monkeypatch):
    # socket emit never raises with zero clients; clearing the pending
    # toast on "no exception" lost it before any page could show it
    pn.STATE["pending_toast"] = 2
    monkeypatch.setattr(pn, "_emit_fn", lambda payload: False)
    pn._notify(2)
    assert pn.STATE["pending_toast"] == 2
    monkeypatch.setattr(pn, "_emit_fn", lambda payload: True)
    pn._notify(2)
    assert pn.STATE["pending_toast"] == 0


def test_notify_reports_whole_pending_total(store, monkeypatch):
    # earlier batch (3) never reached a client; this batch adds 2.
    # The toast must report all 5, not just the latest 2, and the
    # pending count must not silently drop the earlier 3.
    pn.STATE["pending_toast"] = 5
    seen = []
    monkeypatch.setattr(pn, "_emit_fn",
                        lambda payload: seen.append(payload) or True)
    pn._notify(2)
    assert seen[0]["new"] == 5
    assert pn.STATE["pending_toast"] == 0


def test_notify_undelivered_keeps_pending(store, monkeypatch):
    pn.STATE["pending_toast"] = 5
    monkeypatch.setattr(pn, "_emit_fn", lambda payload: False)
    pn._notify(2)
    assert pn.STATE["pending_toast"] == 5
