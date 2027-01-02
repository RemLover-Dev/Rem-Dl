"""Misc-lane race fixes: plugins, watchers, socket revocation, JXL,
extensions, settings, frontend load sequencing, rescan hook, heal guard.

Each test pins the interleaving the fix closes, deterministically
(events / monkeypatched seams), not by hoping threads collide.
"""
import hashlib
import json
import os
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _src(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


# ---------- plugins ----------

@pytest.fixture
def mgr(tmp_path):
    from core.plugins import PluginManager
    return PluginManager(plugins_dir=str(tmp_path / "plugins"),
                         state_file=str(tmp_path / "plugins.json"))


def _drop_tool(mgr, caps=("read-state", "run-commands")):
    folder = os.path.join(mgr.plugins_dir, "tool")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "plugin.json"), "w", encoding="utf-8") as fh:
        json.dump({"id": "tool", "name": "Tool", "version": "1.0.0",
                   "type": "external-tool", "capabilities": list(caps)}, fh)
    plugin = mgr.discover()[0]
    result, error = mgr.approve("tool", plugin["hash"])
    assert error is None
    ok, error = mgr.set_enabled("tool", True)
    assert ok, error
    return result["token"]


def test_plugin_manager_singleton_under_concurrency(monkeypatch):
    import core.plugins as plugins
    built = []
    barrier = threading.Barrier(8)

    class SlowManager:
        def __init__(self):
            time.sleep(0.05)
            built.append(self)

    monkeypatch.setattr(plugins, "PluginManager", SlowManager)
    monkeypatch.setattr(plugins, "_manager", None)
    results = []

    def grab():
        barrier.wait(timeout=5)
        results.append(plugins.get_plugin_manager())

    threads = [threading.Thread(target=grab) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert len(built) == 1
    assert len({id(r) for r in results}) == 1


def test_plugin_auth_cache_not_resurrected_after_revoke(mgr, monkeypatch):
    token = _drop_tool(mgr)
    plugin = mgr.discover()[0]
    real_find = mgr._find

    def find_then_revoke(pid):
        # Revoke lands after the token matched, while authenticate
        # is hashing/verifying the plugin folder.
        mgr.revoke(pid)
        return plugin

    monkeypatch.setattr(mgr, "_find", find_then_revoke)
    assert mgr.authenticate_external(token, "127.0.0.1") is None
    assert mgr._auth_cache == {}
    monkeypatch.setattr(mgr, "_find", real_find)
    assert mgr.authenticate_external(token, "127.0.0.1") is None


def test_plugin_queue_host_command_revoke_wins(mgr, monkeypatch):
    _drop_tool(mgr)
    plugin = mgr.discover()[0]
    entered = threading.Event()
    release = threading.Event()

    def slow_trusted(_plugin):
        entered.set()
        release.wait(timeout=5)
        return True

    monkeypatch.setattr(mgr, "_still_trusted", slow_trusted)
    queued = threading.Thread(
        target=lambda: mgr.queue_host_command(plugin, "viewer.next"))
    queued.start()
    assert entered.wait(timeout=5)
    revoked = threading.Thread(target=lambda: mgr.revoke("tool"))
    revoked.start()
    time.sleep(0.2)  # revoke either purges first or blocks on the lock
    release.set()
    queued.join(timeout=5)
    revoked.join(timeout=5)
    # Either ordering must end with no command for the revoked plugin.
    assert mgr.drain_host_commands() == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_plugin_grandchild_holding_pipes_fails_run(mgr):
    folder = os.path.join(mgr.plugins_dir, "cmd")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "plugin.json"), "w", encoding="utf-8") as fh:
        json.dump({"id": "cmd", "name": "Cmd", "version": "1.0.0",
                   "type": "command", "entry": "run.py",
                   "capabilities": ["command"]}, fh)
    with open(os.path.join(folder, "run.py"), "w", encoding="utf-8") as fh:
        fh.write(
            "import json, subprocess, sys\n"
            "subprocess.Popen([sys.executable, '-c',"
            " 'import time; time.sleep(30)'])\n"
            "print(json.dumps({'ok': True}))\n")
    plugin = mgr.discover()[0]
    _result, error = mgr.approve("cmd", plugin["hash"])
    assert error is None
    mgr.set_enabled("cmd", True)
    started = time.monotonic()
    result, error = mgr.run_command_plugin("cmd", {})
    # The grandchild inherits stdout/stderr: partial output must not
    # be handed back as whole, and the group is killed, not waited out.
    assert result is None and "pipes did not close" in error
    assert time.monotonic() - started < 15


# ---------- watchers ----------

@pytest.fixture
def watcher_store(tmp_path, monkeypatch):
    from core import notifications, watchers
    monkeypatch.setattr(notifications, "NOTIF_FILE",
                        str(tmp_path / "notifications.json"))
    monkeypatch.setattr(notifications, "LEGACY_PIXIV_FILE",
                        str(tmp_path / "legacy.json"))
    monkeypatch.setattr(notifications, "_migration_done", True)
    monkeypatch.setattr(watchers, "WATCHERS_FILE",
                        str(tmp_path / "watchers.json"))
    monkeypatch.setattr(watchers, "ANTI_BAN_PAUSE", 0.0)
    return watchers, notifications


def _gel_watcher(watchers):
    w, err = watchers.create({"source": "gelbooru", "tags": ["1girl"],
                              "ratings": [], "interval_minutes": 5})
    assert err is None
    watchers._set_runtime(w["watcher_id"], {
        "initialized": True, "last_seen_post_id": "1"})
    return watchers.list_watchers()[0]


def _post(i):
    return {"id": i, "rating": "g",
            "preview_url": f"https://img.example/{i}.jpg",
            "file_url": f"https://img.example/{i}.jpg"}


def test_watcher_disable_mid_check_suppresses_and_keeps_checkpoint(
        watcher_store, monkeypatch):
    watchers, notifications = watcher_store
    w = _gel_watcher(watchers)

    def fetch_disabling(api_tag, pid):
        watchers.update(w["watcher_id"], {"enabled": False})
        return [_post(2), _post(1)]

    monkeypatch.setattr(watchers.gelbooru, "fetch", fetch_disabling)
    res = watchers.check_watcher(w)
    assert res == {"new": 0, "error": ""}
    stored = watchers.list_watchers()[0]
    assert stored["last_seen_post_id"] == "1"  # not skipped on re-enable
    assert notifications.summary()[1] == 0

    watchers.update(w["watcher_id"], {"enabled": True})
    monkeypatch.setattr(watchers.gelbooru, "fetch",
                        lambda api_tag, pid: [_post(2), _post(1)])
    res = watchers.check_watcher(watchers.list_watchers()[0])
    assert res["new"] == 1
    assert notifications.summary()[1] == 1


def test_watcher_snapshot_disabled_before_check_never_fetches(
        watcher_store, monkeypatch):
    watchers, _notifications = watcher_store
    w = _gel_watcher(watchers)
    watchers.update(w["watcher_id"], {"enabled": False})
    calls = []
    monkeypatch.setattr(watchers.gelbooru, "fetch",
                        lambda api_tag, pid: calls.append(pid) or [])
    assert watchers.check_watcher(w) == {"new": 0, "error": ""}
    assert calls == []


def test_sankaku_force_reauth_shared_for_same_stale_token(monkeypatch):
    from core.watchers import sankaku
    calls = []

    class Resp:
        ok = True
        content = b'{"token": "fresh", "expires_in": 3600}'

        def json(self):
            return {"token": "fresh", "expires_in": 3600}

    def fake_post(url, json=None):
        calls.append(url)
        return Resp()

    monkeypatch.setattr(sankaku, "post", fake_post)
    monkeypatch.setitem(sankaku._token_cache, "key", ("u", "p"))
    monkeypatch.setitem(sankaku._token_cache, "token", "stale")
    monkeypatch.setitem(sankaku._token_cache, "until", time.time() + 600)
    # First watcher re-auths; the rest naming the same dead token
    # reuse the result instead of each POSTing a login.
    assert sankaku._login_token("u", "p", force=True, stale="stale") == "fresh"
    assert sankaku._login_token("u", "p", force=True, stale="stale") == "fresh"
    assert sankaku._login_token("u", "p", force=True, stale="stale") == "fresh"
    assert len(calls) == 1


def test_x_watcher_walks_serialize_on_pool_lock(monkeypatch):
    from core.watchers import x_twitter
    active = []
    peak = []

    async def fake_walk(q, handle, since, cap):
        active.append(1)
        peak.append(len(active))
        time.sleep(0.1)  # hold the walk; a second walk must wait
        active.pop()
        return []

    monkeypatch.setattr(x_twitter, "_walk", fake_walk)
    w = {"tags": ["@artist"], "initialized": True,
         "last_seen_post_id": None, "baseline_at": time.time()}
    threads = [threading.Thread(
        target=lambda: x_twitter.fetch_pages("from:artist", dict(w)))
        for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert peak and max(peak) == 1
    # The download worker shares the same lock object.
    from workers.x_twitter import TWSCRAPE_DB_LOCK
    assert x_twitter.TWSCRAPE_DB_LOCK is TWSCRAPE_DB_LOCK


# ---------- socket connect vs revocation / Pixiv save / heal guard ----------

def test_socket_connect_validates_inside_connected_lock():
    src = _src("Rems_Dl.py")
    handler = src.split("def handle_connect():", 1)[1].split(
        "@socketio.on(\"disconnect\")", 1)[0]
    assert handler.index("with _CONNECTED_LOCK:") < \
        handler.index("access_guard.session_valid")
    assert handler.index("access_guard.session_valid") < \
        handler.index("_CONNECTED_SIDS.add")


def test_pixiv_token_save_holds_api_settings_lock():
    src = _src("Rems_Dl.py")
    tail = src.split('data = {"pixiv_refresh_token": refresh_token}', 1)[1]
    assert tail.index("with _API_SETTINGS_LOCK:") < \
        tail.index("settings.save_api_settings(data)")


def test_md5_heal_single_runner_with_pending_rerun(monkeypatch):
    import Rems_Dl
    runs = []
    entered = threading.Event()
    release = threading.Event()

    def fake_once():
        runs.append(1)
        if len(runs) == 1:
            entered.set()
            release.wait(timeout=5)

    monkeypatch.setattr(Rems_Dl, "_heal_bare_gallery_tags_once", fake_once)
    monkeypatch.setitem(Rems_Dl._heal_state, "running", False)
    monkeypatch.setitem(Rems_Dl._heal_state, "pending", False)
    Rems_Dl._heal_bare_gallery_tags()
    assert entered.wait(timeout=5)
    # Calls during the heal coalesce into exactly one rerun.
    Rems_Dl._heal_bare_gallery_tags()
    Rems_Dl._heal_bare_gallery_tags()
    release.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and (
            len(runs) < 2 or Rems_Dl._heal_state["running"]):
        time.sleep(0.02)
    assert len(runs) == 2
    assert Rems_Dl._heal_state == {"running": False, "pending": False}


# ---------- settings ----------

def test_settings_snapshot_never_torn(tmp_path):
    from core.database import SettingsManager
    settings = SettingsManager(str(tmp_path))
    settings.update({"use_proxy": True, "proxy_url": "http://a:1"})
    snap = settings.snapshot()
    snap["proxy_url"] = "mutated"
    assert settings.get("proxy_url") == "http://a:1"

    stop = threading.Event()
    torn = []

    def writer():
        flip = False
        while not stop.is_set():
            flip = not flip
            settings.update({"use_proxy": flip,
                             "proxy_url": "http://on:1" if flip else "http://off:1"})

    def reader():
        while not stop.is_set():
            s = settings.snapshot()
            if s["use_proxy"] != (s["proxy_url"] == "http://on:1"):
                torn.append(s)
                return

    threads = [threading.Thread(target=writer),
               threading.Thread(target=reader)]
    for t in threads:
        t.start()
    time.sleep(0.5)
    stop.set()
    for t in threads:
        t.join(timeout=5)
    assert torn == []


def test_api_settings_save_load_one_generation(tmp_path, monkeypatch):
    from core.database import SettingsManager
    settings = SettingsManager(str(tmp_path))
    monkeypatch.setenv("RULE34_API_KEY", "old")
    entered = threading.Event()
    release = threading.Event()

    def slow_upsert(env_keys):
        entered.set()
        release.wait(timeout=5)

    monkeypatch.setattr(settings, "_upsert_env_keys", slow_upsert)
    saver = threading.Thread(
        target=lambda: settings.save_api_settings(
            {"rule34_api_key": "new"}))
    saver.start()
    assert entered.wait(timeout=5)
    loaded = []
    loader = threading.Thread(
        target=lambda: loaded.append(settings.load_api_settings()))
    loader.start()
    time.sleep(0.2)
    assert loaded == []  # cannot merge new file with old env mid-save
    release.set()
    saver.join(timeout=5)
    loader.join(timeout=5)
    assert loaded[0]["rule34_api_key"] == "new"


# ---------- extensions ----------

def test_extension_install_does_not_resurrect_after_uninstall(
        tmp_path, monkeypatch):
    import core.extension_downloader as dl
    from core.extensions import ExtensionManager
    ext_dir = tmp_path / "extensions"
    ext_dir.mkdir()
    monkeypatch.setattr("core.extensions.EXTENSIONS_DIR", str(ext_dir))
    monkeypatch.setattr("core.extensions.EXTENSIONS_CONFIG_FILE",
                        str(tmp_path / "extensions.json"))
    monkeypatch.setattr("core.extension_downloader.EXTENSIONS_DIR",
                        str(ext_dir))
    manager = ExtensionManager()
    monkeypatch.setattr("core.extensions._extension_manager", manager)

    source = tmp_path / "src-addon"
    source.mkdir()
    (source / "manifest.json").write_text(json.dumps(
        {"id": "src-addon", "name": "Src", "version": "1.0.0",
         "entry_point": "plugin.py"}), encoding="utf-8")
    (source / "plugin.py").write_text(
        "def setup(app, socketio, context):\n    return object()\n",
        encoding="utf-8")

    real_copytree = dl.shutil.copytree

    def copytree_then_uninstall(src, dst, *args, **kwargs):
        result = real_copytree(src, dst, *args, **kwargs)
        # The user uninstalls while the install is staging.
        manager.uninstall_extension("src-addon")
        return result

    monkeypatch.setattr(dl.shutil, "copytree", copytree_then_uninstall)
    ok, _msg = dl.install_from_local_path(str(source), "src-addon")
    assert ok is False
    assert not (ext_dir / "src-addon").exists()
    assert "src-addon" not in manager.active_plugins


# ---------- JXL ----------

def test_jxl_commit_replacement_serializes_per_file(tmp_path):
    from core.jxl.service import commit_replacement
    source = tmp_path / "a.jpg"
    original = b"\xff\xd8\xff\xd9"
    source.write_bytes(original)
    digest = hashlib.sha256(original).hexdigest()
    staged1 = tmp_path / "s1.jxl"
    staged1.write_bytes(b"staged-one")
    staged2 = tmp_path / "s2.jxl"
    staged2.write_bytes(b"staged-two")
    entered = threading.Event()
    release = threading.Event()

    def slow_relocate(_source, _target):
        entered.set()
        release.wait(timeout=5)
        return None

    outcomes = {}

    def commit(name, staged, relocate=None):
        try:
            outcomes[name] = commit_replacement(
                source, staged, "a.jxl", digest, str(tmp_path),
                relocate=relocate)[0]
        except Exception as exc:  # loser re-checks and keeps winner
            outcomes[name] = exc

    first = threading.Thread(
        target=lambda: commit("first", staged1, slow_relocate))
    first.start()
    assert entered.wait(timeout=5)
    second = threading.Thread(target=lambda: commit("second", staged2))
    second.start()
    time.sleep(0.2)
    assert "second" not in outcomes  # blocked on the per-file lock
    release.set()
    first.join(timeout=5)
    second.join(timeout=5)
    assert outcomes["first"] == tmp_path / "a.jxl"
    assert isinstance(outcomes["second"], Exception)
    assert (tmp_path / "a.jxl").read_bytes() == b"staged-one"
    assert not source.exists()


def test_jxl_compare_prune_skips_leased_file(tmp_path):
    from core.jxl import routes
    cache = tmp_path / "cache"
    cache.mkdir()
    files = []
    for i in range(14):
        p = cache / f"{i:02d}.png"
        p.write_bytes(b"x" * 10)
        os.utime(p, (1000 + i, 1000 + i))
        files.append(p)
    leased = files[0]  # oldest: first prune candidate
    routes._png_leases[str(leased)] = 1
    try:
        routes._prune_browser_png_cache(cache, files[-1])
        assert leased.exists()
        assert not files[1].exists()
    finally:
        routes._release_png_lease(leased)
    routes._prune_browser_png_cache(cache, files[-1])
    assert not leased.exists()


def test_auto_jxl_timeout_kills_process_group():
    src = _src("Rems_Dl.py")
    body = src.split("def _auto_jxl_convert_one", 1)[1].split(
        "def _auto_jxl_loop", 1)[0]
    assert "os.killpg(process.pid" in body
    assert "taskkill" in body


# ---------- rescan thumb hook ----------

def test_rescan_thumb_hook_is_explicit_not_global(tmp_path):
    from PIL import Image
    from core import dedup_store
    assert not hasattr(dedup_store, "set_rescan_thumb_hook")
    img = tmp_path / "a.png"
    Image.new("RGB", (16, 16), (200, 30, 30)).save(img)
    seen = []
    rows = list(dedup_store.iter_signatures(
        [str(img)], workers=1,
        thumb_hook=lambda path, image: seen.append(path)))
    assert rows[0][1] is not None and seen == [str(img)]
    seen.clear()
    list(dedup_store.iter_signatures([str(img)], workers=1))
    assert seen == []


# ---------- frontend sequencing (source pins, matching cycle tests) ----------

def test_frontend_loads_are_sequenced():
    script = _src("web/js/script.js")
    assert "const seq = ++_gelWatchersSeq;" in script
    assert "const seq = ++_notifSeq;" in script
    assert "if (seq !== _notifSeq) return;" in script
    assert "_watcherSaving" in script
    assert "_watcherBusy" in script
    themes = _src("web/js/themes.js")
    assert "const seq = ++_themesSeq;" in themes
    assert "const seq = ++_pluginsSeq;" in themes
    assert "_externalBusy" in themes
    # publish marked only after a successful POST
    assert themes.index("if (pr.ok) lastPublished = payload;") > \
        themes.index("await fetch('/api/plugins/state'")
    assert "gen !== _externalGen" in themes
