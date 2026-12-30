"""Cycle 18: encoding, queue_bump/disconnect, api-settings wipe guard,
clipboard desktop gate, gallery-route dedup, tag-suggest dedup.

Tag-suggest and gallery cases are characterization: they pin the
pre-dedup behaviour of each handler/route so the shared helpers cannot
silently change a site's normalization or a route's status codes.
"""
import os
import pathlib

import pytest

# bypass_access_guard is requested only where a route/socket is actually
# exercised (the client fixture below and the disconnect test), not
# module-wide: pure queue/resolver/encoding tests run with the real
# AccessGuard in place (cycle-38 queue #2).

_ENV_KEYS = ["API_TIMEOUT", "RETRY_WAIT", "ANTI_BAN_PAUSE",
             "DOWNLOAD_RETRIES", "USE_PROXY", "PROXY_URL", "VERIFY_TLS"]
_env_before = {k: os.environ.get(k) for k in _ENV_KEYS}

import Rems_Dl  # noqa: E402

for _k, _v in _env_before.items():
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v

H = {"User-Agent": "RemsDlDesktopApp/1.0"}
ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture
def client(bypass_access_guard):
    old_testing = Rems_Dl.app.config.get("TESTING")
    Rems_Dl.app.config["TESTING"] = True
    try:
        with Rems_Dl.app.test_client() as c:
            yield c
    finally:
        # Restore, don't leak TESTING=True into later tests.
        if old_testing is None:
            Rems_Dl.app.config.pop("TESTING", None)
        else:
            Rems_Dl.app.config["TESTING"] = old_testing


# --- encoding -------------------------------------------------------------

def test_every_text_subprocess_decodes_utf8():
    src = (ROOT / "Rems_Dl.py").read_text(encoding="utf-8")
    # locale decoding (cp1252 on Windows) garbles/crashes on non-ASCII
    # picker paths; every text-mode subprocess pins utf-8 + replace
    assert src.count("text=True") == src.count(
        'text=True, encoding="utf-8", errors="replace"') > 0
    assert "[Console]::OutputEncoding = [Text.Encoding]::UTF8" in src


# --- clipboard gate ---------------------------------------------------------

def test_clipboard_refuses_remote_client(client, monkeypatch):
    monkeypatch.setattr(Rems_Dl, "_HEADLESS", False)
    r = client.post("/api/clipboard?uri=1", data=b"a/one.png", headers=H,
                    environ_base={"REMOTE_ADDR": "10.0.0.5"})
    assert r.status_code == 501


# --- api-settings wipe guard ------------------------------------------------

class _StubSettings:
    def __init__(self, data):
        self.data = dict(data)

    def load_api_settings(self):
        return dict(self.data)

    def save_api_settings(self, d):
        self.data.update(d)  # real save upserts only the fields present


def test_api_settings_partial_post_never_wipes(client, monkeypatch):
    stub = _StubSettings({"gelbooru_api_key": "keepme",
                          "x_username": "rem", "pixiv_cookie": "sess"})
    monkeypatch.setattr(Rems_Dl, "settings", stub)

    r = client.post("/api/api-settings", json={}, headers=H)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert stub.data["gelbooru_api_key"] == "keepme"

    # unknown keys and non-string values are dropped, stored values kept
    r = client.post("/api/api-settings",
                    json={"evil": "x", "gelbooru_api_key": 123}, headers=H)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert "evil" not in stub.data
    assert stub.data["gelbooru_api_key"] == "keepme"

    # an explicitly posted empty string still clears that one field
    r = client.post("/api/api-settings", json={"gelbooru_api_key": ""},
                    headers=H)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert stub.data["gelbooru_api_key"] == ""
    assert stub.data["pixiv_cookie"] == "sess"


# --- queue_bump ---------------------------------------------------------------

@pytest.fixture
def queue_state(monkeypatch):
    monkeypatch.setattr(Rems_Dl, "_emit_queue_state", lambda: None)
    with Rems_Dl.QUEUE_LOCK:
        Rems_Dl.ACTIVE_JOBS.clear()
        Rems_Dl.DOWNLOAD_QUEUES.clear()
    yield
    with Rems_Dl.QUEUE_LOCK:
        Rems_Dl.ACTIVE_JOBS.clear()
        Rems_Dl.DOWNLOAD_QUEUES.clear()


def _job(tag):
    return {"worker": "gelbooru", "tag": tag, "net_config": {}}


def _tags(site="gelbooru"):
    return [j["tag"] for j in Rems_Dl.DOWNLOAD_QUEUES.get(site, [])]


def test_queue_bump_held_job_itself_is_noop(queue_state):
    held, a = _job("held"), _job("a")
    Rems_Dl.ACTIVE_JOBS["gelbooru"] = held
    Rems_Dl.DOWNLOAD_QUEUES["gelbooru"] = [a, held]  # held queued by 1st bump
    Rems_Dl.handle_queue_bump({"site": "gelbooru", "index": 1})
    assert _tags() == ["a", "held"]  # not duplicated, not re-run


def test_queue_bump_twice_never_duplicates_held(queue_state):
    held, a, b = _job("held"), _job("a"), _job("b")
    Rems_Dl.ACTIVE_JOBS["gelbooru"] = held
    Rems_Dl.DOWNLOAD_QUEUES["gelbooru"] = [a, b]
    Rems_Dl.handle_queue_bump({"site": "gelbooru", "index": 1})
    assert _tags() == ["b", "held", "a"]
    Rems_Dl.handle_queue_bump({"site": "gelbooru", "index": 2})
    assert _tags() == ["a", "b", "held"]
    assert _tags().count("held") == 1


def test_queue_bump_finished_held_not_requeued(queue_state):
    held, a = _job("held"), _job("a")
    held["_finished"] = True  # dispatch done, teardown/handoff pending
    Rems_Dl.ACTIVE_JOBS["gelbooru"] = held
    Rems_Dl.DOWNLOAD_QUEUES["gelbooru"] = [a]
    Rems_Dl.handle_queue_bump({"site": "gelbooru", "index": 0})
    assert _tags() == ["a"]  # target front; finished job never re-runs


def test_queue_bump_duplicate_target_identity_runs_once(queue_state):
    held, a = _job("held"), _job("a")
    Rems_Dl.ACTIVE_JOBS["gelbooru"] = held
    Rems_Dl.DOWNLOAD_QUEUES["gelbooru"] = [a, a]
    Rems_Dl.handle_queue_bump({"site": "gelbooru", "index": 0})
    assert _tags() == ["a", "held"]


# --- disconnect refcount ------------------------------------------------------

@pytest.mark.usefixtures("bypass_access_guard")
def test_one_tab_disconnect_does_not_kill_app(monkeypatch):
    timers = []

    class FakeTimer:
        def __init__(self, delay, fn):
            self.delay, self.fn = delay, fn
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            pass

    monkeypatch.setattr(Rems_Dl.threading, "Timer", FakeTimer)
    monkeypatch.setattr(Rems_Dl, "is_headless_mode", lambda: False)
    monkeypatch.setattr(Rems_Dl, "_BROWSER_FALLBACK", False)
    monkeypatch.setattr(Rems_Dl, "shutdown_timer", None)
    with Rems_Dl._CONNECTED_LOCK:
        Rems_Dl._CONNECTED_SIDS.clear()
    c1 = Rems_Dl.socketio.test_client(Rems_Dl.app)
    c2 = Rems_Dl.socketio.test_client(Rems_Dl.app)
    try:
        c1.disconnect()
        assert timers == []  # second tab still open
        c2.disconnect()
        assert len(timers) == 1  # last tab: shutdown armed as before
    finally:
        with Rems_Dl._CONNECTED_LOCK:
            Rems_Dl._CONNECTED_SIDS.clear()
        Rems_Dl.shutdown_timer = None


# --- gallery dedup characterization -------------------------------------------

@pytest.fixture
def lib(tmp_path, monkeypatch):
    from PIL import Image
    (tmp_path / "a").mkdir()
    Image.new("RGB", (8, 8)).save(tmp_path / "a" / "one.png")
    (tmp_path / "a" / "evil.html").write_text("<script>alert(1)</script>")
    (tmp_path / "a" / "gone.jxl").write_bytes(b"\xff\x0a")
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(tmp_path))
    return tmp_path


def test_gallery_resolver_statuses(lib):
    full, err = Rems_Dl._resolve_gallery_media("a/one.png")
    assert err is None and full.endswith("one.png")
    full, err = Rems_Dl._resolve_gallery_media("a/missing.png")
    assert err == 404 and full.endswith("missing.png")  # thumb stale path
    full, err = Rems_Dl._resolve_gallery_media("../etc/passwd")
    assert (full, err) == (None, 403)
    # converted sibling: stale .png link resolves to the .jxl on disk
    full, err = Rems_Dl._resolve_gallery_media("a/gone.png", jxl_sibling=True)
    assert err is None and full.endswith("gone.jxl")
    full, err = Rems_Dl._resolve_gallery_media("a/gone.png")
    assert err == 404


def test_gallery_routes_keep_statuses(client, lib):
    assert client.get("/api/gallery/file/a/one.png", headers=H).status_code == 200
    assert client.get("/api/gallery/file/a/evil.html", headers=H).status_code == 403
    assert client.get("/api/gallery/file/a/missing.png", headers=H).status_code == 404
    assert client.get("/api/gallery/file/%2e%2e/etc/passwd", headers=H).status_code == 403
    assert client.get("/api/gallery/preview/a/one.png", headers=H).status_code == 403
    assert client.get("/api/gallery/preview/a/missing.mp4", headers=H).status_code == 404
    assert client.get("/api/gallery/display/a/missing.png", headers=H).status_code == 404
    assert client.get("/api/gallery/display/a/evil.html", headers=H).status_code == 403
    assert client.get("/api/gallery/thumb/a/evil.html", headers=H).status_code == 403


# --- tag-suggest dedup characterization ---------------------------------------

class _Resp:
    def __init__(self, payload, text=None):
        import json as _json
        self._payload = payload
        self.text = _json.dumps(payload) if text is None else text
        self.status_code = 200

    def json(self):
        return self._payload


class _Session:
    def __init__(self, payload):
        self.payload, self.headers, self.calls = payload, {}, []

    def get(self, url, params=None, timeout=None, **kw):
        self.calls.append((url, params))
        return _Resp(self.payload)


@pytest.fixture
def suggest(client, monkeypatch):
    monkeypatch.setattr(
        Rems_Dl.DatabaseManager, "get_learned_suggestions",
        lambda site, q, limit=50: [])
    state = {}

    def install(payload):
        sess = _Session(payload)
        state["sess"] = sess
        monkeypatch.setattr(Rems_Dl, "get_session",
                            lambda site, net: (state.update(net=net), sess)[1])
        return sess

    return client, install, state


def test_suggest_zerochan_pipe_and_dict(suggest):
    client, install, _ = suggest
    install([{"value": "rem|extra"}, "rem", {"name": "ram"}])
    r = client.post("/api/tags/zerochan", json={"query": "re"}, headers=H)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json() == ["rem", "ram"]


def test_suggest_rule34_and_dan_values(suggest):
    client, install, _ = suggest
    install([{"value": "rem"}, {"value": "rem"}, {"other": 1}])
    r = client.post("/api/tags/rule34", json={"query": "re"}, headers=H)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json() == ["rem"]
    install([{"value": "a&amp;b"}, "bare"])
    r = client.post("/api/tags/dan", json={"query": "a"}, headers=H)
    assert r.status_code == 200, r.get_data(as_text=True)
    # dan needs >=2 chars: short query short-circuits to learned-only
    assert r.get_json() == []
    r = client.post("/api/tags/dan", json={"query": "ab"}, headers=H)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json() == ["a&b", "bare"]


def test_suggest_yande_sankaku_gsbooru_names(suggest):
    client, install, _ = suggest
    install([{"name": "rem"}, {"name": "ram"}, {"name": "zzz"}])
    r = client.post("/api/tags/yande", json={"query": "re"}, headers=H)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json() == ["rem"]
    install([{"tagName": "rem"}, {"name": "junk,"}, {"tagName": "rem"}])
    r = client.post("/api/tags/sankaku", json={"query": "re"}, headers=H)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json() == ["rem"]
    install({"tags": [{"name": "rem"}, {"name": "ram"}]})
    r = client.post("/api/tags/gsbooru", json={"query": "re"}, headers=H)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json() == ["rem", "ram"]


def test_suggest_malformed_query_and_net_config(suggest):
    client, install, state = suggest
    install([{"value": "rem"}])
    # int query / list net_config used to 500; now empty query, {} net
    r = client.post("/api/tags/dan", json={"query": 42, "net_config": []},
                    headers=H)
    assert r.status_code == 200 and r.get_json() == []
    r = client.post("/api/tags/rule34",
                    json={"query": "re", "net_config": "junk"}, headers=H)
    assert r.status_code == 200 and r.get_json() == ["rem"]
    assert state["net"] == {}
