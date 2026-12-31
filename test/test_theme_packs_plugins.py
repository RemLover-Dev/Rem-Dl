"""T2: theme packs (data-only JSON, derived states) + plugin protocol
(trust-by-hash, disabled by default, out-of-process, localhost token)."""
import json
import os

import pytest

from core.plugins import PluginManager, validate_manifest
from core.theme_packs import (BUILTIN_BY_ID, derive_css_vars, parse_color,
                              resolve_assignment, validate_theme)
from core.ui_config import validate_ui_config_changes
from core.web_security import AccessGuard

GOOD = {"name": "Mine", "author": "me", "version": "1.2.0",
        "variant": "dark",
        "colors": {"accent": "#ff5fa2", "background": "#120a12",
                   "surface": "#1c111c", "text": "#fff5f9"}}


# -- theme validation / derivation ---------------------------------------
def test_valid_theme_normalizes_and_derives_optional_bases():
    theme, errors, warnings = validate_theme(GOOD)
    assert errors == [] and theme["id"] == "mine-dark"
    assert set(theme["colors"]) == {"accent", "accent2", "background",
                                     "surface", "text", "muted", "border"}


@pytest.mark.parametrize("evil", [
    "url(https://evil.example/x)", "expression(alert(1))",
    "var(--x)", "#fff; background:red", "red", "hsl(0,100%,50%)",
    "color-mix(in srgb, red 50%, blue)", "javascript:alert(1)",
    "#12345", "rgb(999,0,0)", "rgba(1,2,3,2)", "rgb(1,2,3,0.5)",
])
def test_css_injection_colors_rejected(evil):
    bad = json.loads(json.dumps(GOOD))
    bad["colors"]["accent"] = evil
    theme, errors, _ = validate_theme(bad)
    assert theme is None and any("colors.accent" in e for e in errors)
    assert parse_color(evil) is None


def test_unknown_keys_and_missing_required_are_errors():
    bad = json.loads(json.dumps(GOOD))
    bad["script"] = "alert(1)"
    bad["colors"]["glow"] = "#ffffff"
    del bad["colors"]["text"]
    theme, errors, _ = validate_theme(bad)
    assert theme is None
    assert any("unknown key: script" in e for e in errors)
    assert any("unknown color key: colors.glow" in e for e in errors)
    assert any("missing required color: colors.text" in e for e in errors)


def test_low_contrast_warns_but_imports():
    bad = json.loads(json.dumps(GOOD))
    bad["colors"]["text"] = "#1c111c"
    theme, errors, warnings = validate_theme(bad)
    assert theme is not None and errors == []
    assert any("low contrast" in w for w in warnings)


def test_derived_states_come_from_accent():
    theme, _, _ = validate_theme(GOOD)
    vars_ = derive_css_vars(theme)
    assert vars_["--title-color"] == "#ff5fa2"
    assert vars_["--focus-ring"] == "#ff5fa2"
    assert vars_["--accent-soft"] == "rgba(255, 95, 162, 0.14)"
    assert vars_["--accent-glow"] == "rgba(255, 95, 162, 0.35)"
    assert vars_["--accent-hover"] != vars_["--accent-active"]
    # Gallery/letterbox are never themed.
    assert not any("gallery" in k or "letterbox" in k for k in vars_)


def test_default_packs_preserve_shipped_palette():
    dark = BUILTIN_BY_ID["rem-default-dark"]["colors"]
    assert dark["accent"] == "#00d2d3" and dark["accent2"] == "#ff9ff3"
    assert dark["background"] == "#0b0e14" and dark["surface"] == "#11151f"
    light = BUILTIN_BY_ID["rem-default-light"]["colors"]
    assert light["accent"] == "#004d4d" and light["accent2"] == "#a0008a"
    pink = BUILTIN_BY_ID["rem-pink-dark"]["colors"]
    assert pink["accent"] == "#ff5fa2"


def test_assignment_resolves_per_variant_and_falls_back():
    resolved, custom = resolve_assignment({
        "theme_packs": [GOOD],
        "theme_assignment": {"dark": "mine-dark", "light": "mine-dark"}})
    assert resolved["dark"]["id"] == "mine-dark"
    # Any pack may fill either slot (user picks D/L, Hanekawa).
    assert resolved["light"]["id"] == "mine-dark"
    resolved, _ = resolve_assignment({"theme_assignment": {"dark": "nope"}})
    assert resolved["dark"]["id"] == "rem-default-dark"


def test_ui_config_gate_rejects_injected_pack():
    bad = json.loads(json.dumps(GOOD))
    bad["colors"]["accent"] = "url(evil)"
    assert validate_ui_config_changes({"theme_packs": [bad]}) is not None
    assert validate_ui_config_changes({"theme_packs": [GOOD]}) is None
    assert validate_ui_config_changes(
        {"theme_assignment": {"dark": "../etc"}}) is not None


def test_theme_import_export_roundtrip_shape():
    theme, _, _ = validate_theme(GOOD)
    exported = {k: theme[k] for k in ("format", "name", "author",
                                      "version", "variant", "description",
                                      "colors")}
    again, errors, _ = validate_theme(json.loads(json.dumps(exported)))
    assert errors == [] and again["colors"] == theme["colors"]


# -- plugin trust state machine -------------------------------------------
@pytest.fixture
def mgr(tmp_path):
    return PluginManager(plugins_dir=str(tmp_path / "plugins"),
                         state_file=str(tmp_path / "plugins.json"))


def _drop(mgr, pid="tool", ptype="external-tool", entry=None, caps=None,
          formats=None, code="print('hi')\n", priority=0):
    folder = os.path.join(mgr.plugins_dir, pid)
    os.makedirs(folder, exist_ok=True)
    manifest = {"id": pid, "name": pid.title(), "version": "1.0.0",
                "type": ptype, "capabilities": caps or [],
                "priority": priority}
    if entry:
        manifest["entry"] = entry
        with open(os.path.join(folder, entry), "w", encoding="utf-8") as fh:
            fh.write(code)
    if formats:
        manifest["formats"] = formats
    with open(os.path.join(folder, "plugin.json"), "w",
              encoding="utf-8") as fh:
        json.dump(manifest, fh)
    return folder


def _approve_enable(mgr, pid):
    plugin = mgr.discover()[0]
    result, error = mgr.approve(pid, plugin["hash"])
    assert error is None
    ok, error = mgr.set_enabled(pid, True)
    assert ok, error
    return result


def test_plugin_disabled_and_untrusted_by_default(mgr):
    _drop(mgr)
    plugin = mgr.discover()[0]
    assert plugin["trust"] == "untrusted" and plugin["enabled"] is False
    ok, _ = mgr.set_enabled("tool", True)
    assert ok is False


def test_approve_requires_echoing_current_hash(mgr):
    _drop(mgr)
    result, error = mgr.approve("tool", "0" * 64)
    assert result is None and "hash mismatch" in error
    assert mgr.discover()[0]["trust"] == "untrusted"


def test_changed_file_auto_disables_until_reapproved(mgr):
    folder = _drop(mgr, ptype="command", entry="run.py",
                   caps=["command"])
    _approve_enable(mgr, "tool")
    assert mgr.discover()[0]["enabled"] is True
    with open(os.path.join(folder, "run.py"), "a", encoding="utf-8") as fh:
        fh.write("# tampered\n")
    plugin = mgr.discover()[0]
    assert plugin["trust"] == "changed" and plugin["enabled"] is False
    ok, _ = mgr.set_enabled("tool", True)
    assert ok is False
    result, error = mgr.run_command_plugin("tool", {})
    assert result is None and error
    # Re-approval of the new hash restores it (still enabled flag kept).
    _result, error = mgr.approve("tool", plugin["hash"])
    assert error is None
    assert mgr.discover()[0]["trust"] == "trusted"


def test_revoke_clears_trust_and_token(mgr):
    _drop(mgr, caps=["read-state"])
    result = _approve_enable(mgr, "tool")
    token = result["token"]
    assert token and mgr.authenticate_external(token, "127.0.0.1")
    assert mgr.revoke("tool") is True
    plugin = mgr.discover()[0]
    assert plugin["trust"] == "untrusted" and plugin["has_token"] is False
    assert mgr.authenticate_external(token, "127.0.0.1") is None


def test_manifest_validation_strict():
    _m, errors = validate_manifest(
        {"id": "x", "name": "X", "type": "codec", "entry": "a.py",
         "formats": ["xyz"], "capabilities": ["root"], "evil": 1}, "x")
    assert any("unknown key: evil" in e for e in errors)
    assert any("capabilities" in e for e in errors)
    _m, errors = validate_manifest(
        {"id": "other", "name": "X", "type": "command",
         "entry": "a.py"}, "x")
    assert any("folder name" in e for e in errors)


def test_codec_priority_and_per_format_optin(mgr):
    _drop(mgr, pid="low", ptype="codec", entry="d.py", formats=["xyz"],
          caps=["decode"], priority=1,
          code="import sys; open(sys.argv[3],'wb').write(b'low')\n")
    _drop(mgr, pid="high", ptype="codec", entry="d.py", formats=["xyz"],
          caps=["decode"], priority=9,
          code="import sys; open(sys.argv[3],'wb').write(b'high')\n")
    for pid in ("low", "high"):
        plugin = [p for p in mgr.discover() if p["id"] == pid][0]
        mgr.approve(pid, plugin["hash"])
        mgr.set_enabled(pid, True)
    # No opt-in yet: built-in wins (None), no restart needed later.
    assert mgr.codec_for_format("xyz") is None
    mgr.set_format_optin("low", "xyz", True)
    assert mgr.codec_for_format(".XYZ")["id"] == "low"
    mgr.set_format_optin("high", "xyz", True)
    assert mgr.codec_for_format("xyz")["id"] == "high"
    ok, error = mgr.set_format_optin("high", "png", True)
    assert ok is False and "not declared" in error


def test_codec_decode_out_of_process(mgr, tmp_path):
    _drop(mgr, pid="codec1", ptype="codec", entry="d.py", formats=["xyz"],
          caps=["decode"],
          code="import sys; data=open(sys.argv[2],'rb').read();"
               " open(sys.argv[3],'wb').write(data.upper())\n")
    plugin = mgr.discover()[0]
    mgr.approve("codec1", plugin["hash"])
    mgr.set_enabled("codec1", True)
    mgr.set_format_optin("codec1", "xyz", True)
    src, dst = tmp_path / "a.xyz", tmp_path / "a.png"
    src.write_bytes(b"abc")
    pid, error = mgr.decode_with_codec("xyz", str(src), str(dst))
    assert (pid, error) == ("codec1", None)
    assert dst.read_bytes() == b"ABC"


def test_command_plugin_json_and_output_cap(mgr):
    _drop(mgr, pid="cmd", ptype="command", entry="run.py", caps=["command"],
          code="import json,sys; req=json.load(sys.stdin);"
               " print(json.dumps({'echo': req.get('x')}))\n")
    plugin = mgr.discover()[0]
    mgr.approve("cmd", plugin["hash"])
    mgr.set_enabled("cmd", True)
    result, error = mgr.run_command_plugin("cmd", {"x": 7})
    assert error is None and result == {"echo": 7}


def test_external_token_localhost_and_capabilities(mgr):
    _drop(mgr, caps=["read-state", "run-commands"])
    result = _approve_enable(mgr, "tool")
    token = result["token"]
    assert mgr.authenticate_external(token, "127.0.0.1")["id"] == "tool"
    assert mgr.authenticate_external(token, "192.168.1.5") is None
    assert mgr.authenticate_external("wrong", "127.0.0.1") is None
    # Disabled plugin's token stops working.
    mgr.set_enabled("tool", False)
    assert mgr.authenticate_external(token, "127.0.0.1") is None


def test_host_command_allowlist(mgr):
    _drop(mgr, caps=["read-state"])
    _approve_enable(mgr, "tool")
    plugin = mgr.discover()[0]
    seq, error = mgr.queue_host_command(plugin, "viewer.next")
    assert seq is None and "run-commands" in error
    mgr2_plugin = dict(plugin)
    mgr2_plugin["manifest"] = dict(plugin["manifest"],
                                   capabilities=["run-commands"])
    seq, error = mgr.queue_host_command(mgr2_plugin, "os.system")
    assert seq is None and "allowlist" in error
    seq, error = mgr.queue_host_command(mgr2_plugin, "viewer.next")
    assert error is None and seq
    assert [c["command"] for c in mgr.drain_host_commands()] == ["viewer.next"]
    assert mgr.drain_host_commands() == []


def test_publish_state_and_navigation_events(mgr):
    mgr.publish_state({"id": 1, "filename": "a.jpg"}, [{"id": 1}], [1])
    mgr.publish_state({"id": 2, "filename": "b.jpg"}, [{"id": 2}], [])
    state = mgr.external_state()
    assert state["current"]["id"] == 2 and state["seq"] == 2
    events = mgr.external_events(0)
    assert [e["current_id"] for e in events] == [1, 2]
    assert mgr.external_events(2) == []


# -- access guard: plugin token scope --------------------------------------
def _guard_app(environ, start_response):
    start_response("200 OK", [("Content-Type", "text/plain")])
    return [b"ok"]


def _call(guard, path, remote="127.0.0.1", token=None):
    seen = {}
    environ = {"REQUEST_METHOD": "GET", "PATH_INFO": path,
               "HTTP_HOST": "127.0.0.1", "REMOTE_ADDR": remote,
               "wsgi.input": __import__("io").BytesIO(b""),
               "CONTENT_LENGTH": "0"}
    if token:
        environ["HTTP_X_REMS_PLUGIN_TOKEN"] = token
    body = b"".join(guard(environ, lambda s, h, exc=None: seen.update(status=s)))
    return seen["status"], body


def test_guard_plugin_token_only_external_loopback():
    guard = AccessGuard(_guard_app, token="t" * 40,
                        external_auth=lambda tok, ip: tok == "plug")
    assert _call(guard, "/api/plugins/external/state",
                 token="plug")[0].startswith("200")
    # Same token elsewhere, or from non-loopback: unauthorized.
    assert _call(guard, "/api/plugins", token="plug")[0].startswith("401")
    assert _call(guard, "/api/ui_config", token="plug")[0].startswith("401")
    assert _call(guard, "/api/plugins/external/state",
                 remote="192.168.1.5", token="plug")[0].startswith("401")
    assert _call(guard, "/api/plugins/external/state")[0].startswith("401")


# -- frontend pins ----------------------------------------------------------
def test_frontend_theme_plugin_wiring():
    root = os.path.join(os.path.dirname(__file__), "..")
    index = open(os.path.join(root, "web/index.html"),
                 encoding="utf-8").read()
    assert 'id="themePackList"' in index and 'id="pluginList"' in index
    assert "css/themes.css" in index and "js/themes.js" in index
    themes_js = open(os.path.join(root, "web/js/themes.js"),
                     encoding="utf-8").read()
    assert "applyThemePack" in themes_js
    assert "X-Rems-Plugin-Token" not in themes_js  # token never in UI code
    css = open(os.path.join(root, "web/css/themes.css"),
               encoding="utf-8").read()
    assert "#galleryGrid, .gallery-viewer { background: #000; }" in css
    assert "forced-colors" in css and "prefers-reduced-transparency" in css
    ux = open(os.path.join(root, "web/js/ux.js"), encoding="utf-8").read()
    for action in ("theme-assign", "plugin-approve", "plugin-format"):
        assert action in ux


# -- audit fixes (2026-12-31) ----------------------------------------------
def test_plugin_hash_framing_no_stream_ambiguity(mgr):
    from core.plugins import plugin_hash
    # v1 hashed relpath\0content\0 as a bare stream: these two trees
    # produced the same stream. Length framing must separate them.
    a = os.path.join(mgr.plugins_dir, "aaa")
    b = os.path.join(mgr.plugins_dir, "bbb")
    os.makedirs(a); os.makedirs(b)
    with open(os.path.join(a, "x"), "wb") as fh:
        fh.write(b"y\0z")
    with open(os.path.join(b, "x"), "wb") as fh:
        fh.write(b"y")
    with open(os.path.join(b, "z"), "wb") as fh:
        fh.write(b"")
    assert plugin_hash(a, mgr.plugins_dir) != plugin_hash(b, mgr.plugins_dir)
    # Empty directories are part of the pinned tree too.
    os.makedirs(os.path.join(a, "empty"))
    before = plugin_hash(a, mgr.plugins_dir)
    os.makedirs(os.path.join(a, "empty2"))
    assert plugin_hash(a, mgr.plugins_dir) != before


def test_pycache_is_hashed_and_never_read(mgr):
    folder = _drop(mgr, pid="cmd", ptype="command", entry="run.py",
                   caps=["command"],
                   code="import helper, json; print(json.dumps("
                        "{'v': helper.VALUE}))\n")
    with open(os.path.join(folder, "helper.py"), "w") as fh:
        fh.write("VALUE = 'source'\n")
    plugin = mgr.discover()[0]
    mgr.approve("cmd", plugin["hash"])
    mgr.set_enabled("cmd", True)
    # Planting bytecode after approval changes the hash: auto-disable.
    cache = os.path.join(folder, "__pycache__")
    os.makedirs(cache)
    with open(os.path.join(cache, "helper.cpython-312.pyc"), "wb") as fh:
        fh.write(b"planted")
    plugin = mgr.discover()[0]
    assert plugin["trust"] == "changed" and plugin["enabled"] is False
    # Even if that exact tree is re-approved, execution redirects the
    # bytecode cache to a fresh temp dir, so the planted .pyc (which
    # is not even valid bytecode) is never read.
    mgr.approve("cmd", plugin["hash"])
    mgr.set_enabled("cmd", True)
    result, error = mgr.run_command_plugin("cmd", {})
    assert error is None and result == {"v": "source"}


def test_unauthenticated_external_never_hashes(mgr, monkeypatch):
    _drop(mgr, caps=["read-state"])
    result = _approve_enable(mgr, "tool")
    calls = []
    import core.plugins as plugins_mod
    real_hash = plugins_mod.plugin_hash
    monkeypatch.setattr(plugins_mod, "plugin_hash",
                        lambda *a, **k: calls.append(a) or real_hash(*a, **k))
    assert mgr.authenticate_external("bogus", "127.0.0.1") is None
    assert calls == []  # token checked before any hashing
    # Matched token hashes only its own plugin, then caches briefly:
    # guard + route authenticating the same request hash once total.
    assert mgr.authenticate_external(result["token"], "127.0.0.1")
    assert len(calls) == 1
    assert mgr.authenticate_external(result["token"], "127.0.0.1")
    assert len(calls) == 1
    # Revoke clears the cache immediately.
    mgr.revoke("tool")
    assert mgr.authenticate_external(result["token"], "127.0.0.1") is None


def test_revoke_and_disable_kill_inflight_and_drop_queue(mgr):
    import threading
    _drop(mgr, pid="cmd", ptype="command", entry="run.py",
          caps=["command", "run-commands"],
          code="import time; time.sleep(30)\n")
    plugin = mgr.discover()[0]
    mgr.approve("cmd", plugin["hash"])
    mgr.set_enabled("cmd", True)
    plugin = mgr.discover()[0]
    seq, error = mgr.queue_host_command(plugin, "viewer.next")
    assert error is None and seq
    outcome = {}
    runner = threading.Thread(
        target=lambda: outcome.update(
            zip(("result", "error"), mgr.run_command_plugin("cmd", {}))),
        daemon=True)
    runner.start()
    # Wait until the process is actually running, then revoke.
    for _ in range(200):
        if mgr._running.get("cmd"):
            break
        threading.Event().wait(0.05)
    assert mgr._running.get("cmd")
    assert mgr.revoke("cmd") is True
    runner.join(timeout=10)
    assert not runner.is_alive()  # killed, did not sleep 30s
    assert outcome["result"] is None and outcome["error"]
    assert mgr.drain_host_commands() == []  # queued command dropped
    # Queueing under the stale snapshot is refused too.
    seq, error = mgr.queue_host_command(plugin, "viewer.next")
    assert seq is None and error


def test_plugin_output_cap_kills_while_running(mgr):
    _drop(mgr, pid="cmd", ptype="command", entry="run.py",
          caps=["command"],
          code="import sys\n"
               "while True:\n"
               "    sys.stdout.write('x' * 65536); sys.stdout.flush()\n")
    plugin = mgr.discover()[0]
    mgr.approve("cmd", plugin["hash"])
    mgr.set_enabled("cmd", True)
    result, error = mgr.run_command_plugin("cmd", {})
    assert result is None and "size cap" in error


def test_theme_slug_collisions_disambiguated():
    mine_bang = dict(GOOD, name="Mine!")
    mine_q = dict(GOOD, name="Mine?",
                  colors=dict(GOOD["colors"], accent="#00ff00"))
    builtin_shadow = dict(GOOD, name="Rem Pink")
    resolved, custom = resolve_assignment(
        {"theme_packs": [mine_bang, mine_q, builtin_shadow]})
    assert set(custom) == {"mine-dark", "mine-dark-2", "rem-pink-dark-2"}
    assert custom["mine-dark"]["name"] == "Mine!"
    assert custom["mine-dark-2"]["name"] == "Mine?"
    # Built-in keeps its id and stays reachable.
    assert BUILTIN_BY_ID["rem-pink-dark"]["builtin"] is True


def test_theme_pack_byte_cap_in_ui_config_gate():
    from core.theme_packs import MAX_THEME_BYTES
    big = dict(GOOD, description="x" * 240,
               colors=dict(GOOD["colors"]))
    # Pad past the cap with an (invalid anyway) huge unknown field:
    # the gate must reject on size, and a valid-but-huge pack too.
    big["padding"] = "y" * (MAX_THEME_BYTES + 1)
    assert validate_ui_config_changes({"theme_packs": [big]}) is not None
    from core.theme_packs import validate_theme_config
    assert "too large" in validate_theme_config({"theme_packs": [big]})


def test_version_and_id_validation_bounds():
    # Long digit runs are rejected by the length cap, not by
    # backtracking through a nested-quantifier regex.
    for version in ("9" * 5000, "1." + "9" * 5000, "1.2.3.4.5",
                    "1..2", "v1.2", "1.2-", "1.2-rc_1"):
        bad = json.loads(json.dumps(GOOD))
        bad["version"] = version
        theme, errors, _ = validate_theme(bad)
        assert theme is None and any("version" in e for e in errors), version
    for version in ("1", "1.2", "1.2.3.4", "1.2.3-rc.1", "1.2+build-3"):
        ok = json.loads(json.dumps(GOOD))
        ok["version"] = version
        theme, errors, _ = validate_theme(ok)
        assert errors == [] and theme["version"] == version
    # Explicit id must end in the pack's own variant (precompiled
    # per-variant suffix patterns, never built from user input).
    bad = json.loads(json.dumps(GOOD))
    bad["id"] = "mine-light"
    theme, errors, _ = validate_theme(bad)
    assert theme is None and any("id must be" in e for e in errors)
    ok = json.loads(json.dumps(GOOD))
    ok["id"] = "mine-dark-2"
    theme, errors, _ = validate_theme(ok)
    assert errors == [] and theme["id"] == "mine-dark-2"
    # Plugin manifests share the same bounded version grammar.
    manifest, errors = validate_manifest(
        {"id": "tool", "name": "Tool", "version": "9" * 5000,
         "type": "external-tool"}, "tool")
    assert manifest is None and any("version" in e for e in errors)


def test_removed_builtins_and_cross_slot_assignment():
    from core.theme_packs import (removed_theme_ids, resolve_assignment,
                                  validate_theme_config, visible_builtins)
    config = {"theme_packs_removed": ["forest-dark", "bogus id!"],
              "theme_assignment": {"light": "midnight-blue-dark",
                                   "dark": "forest-dark"}}
    assert removed_theme_ids(config) == ["forest-dark"]
    assert all(t["id"] != "forest-dark"
               for t in visible_builtins(config))
    resolved, _custom = resolve_assignment(config)
    # Dark pack serving the light slot is the user's D/L choice.
    assert resolved["light"]["id"] == "midnight-blue-dark"
    # Removed in-use pack falls back to the slot default.
    assert resolved["dark"]["id"] == "rem-default-dark"
    assert validate_theme_config(
        {"theme_packs_removed": ["forest-dark"]}) is None
    assert validate_theme_config(
        {"theme_packs_removed": "forest-dark"}) is not None
