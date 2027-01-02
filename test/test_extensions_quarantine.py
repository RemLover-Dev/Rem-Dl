"""Cycle 16: extension quarantine / fingerprint / TLS / catalog binding.

- A manually copied folder with no integrity sidecar must not
  auto-execute; explicit enable is the recorded opt-in.
- A tampered install (sidecar mismatch, incl. non-.py files) is
  refused even on explicit enable.
- Extension code downloads never honor verify_tls=False.
- Catalog IDs are bound to their catalog repositories.
"""
import json

import pytest

from core.extensions import ExtensionManager, extension_fingerprint


@pytest.fixture
def ext_env(tmp_path, monkeypatch):
    ext_dir = tmp_path / "extensions"
    ext_dir.mkdir()
    monkeypatch.setattr("core.extensions.EXTENSIONS_DIR", str(ext_dir))
    monkeypatch.setattr("core.extensions.EXTENSIONS_CONFIG_FILE",
                        str(tmp_path / "extensions.json"))
    monkeypatch.setattr("core.extension_downloader.EXTENSIONS_DIR", str(ext_dir))
    monkeypatch.delenv("REM_DL_ALLOW_UNVERIFIED_EXTENSIONS", raising=False)
    manager = ExtensionManager()
    monkeypatch.setattr("core.extensions._extension_manager", manager)
    return ext_dir, manager


def _drop_extension(ext_dir, ext_id="manual-addon", entry="plugin.py", extra=None):
    folder = ext_dir / ext_id
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps(
        {"id": ext_id, "name": ext_id, "version": "1.0.0",
         "entry_point": entry}), encoding="utf-8")
    (folder / entry).write_text(
        "def setup(app, socketio, context):\n    return object()\n",
        encoding="utf-8")
    for name, data in (extra or {}).items():
        (folder / name).write_bytes(data)
    return folder


def _write_sidecar(folder):
    (folder / ".rems-integrity.json").write_text(
        json.dumps(extension_fingerprint(str(folder))), encoding="utf-8")


def test_sidecarless_extension_quarantined(ext_env):
    ext_dir, manager = ext_env
    _drop_extension(ext_dir)
    found = manager.discover_installed()[0]
    assert found["integrity"] == "missing"
    assert found["quarantined"] is True
    assert found["enabled"] is False
    assert manager.load_all_enabled() == {"manual-addon": False}
    assert manager.load_extension("manual-addon") is False
    assert "manual-addon" not in manager.active_plugins


def test_explicit_enable_is_recorded_opt_in(ext_env):
    ext_dir, manager = ext_env
    _drop_extension(ext_dir)
    assert manager.enable_extension("manual-addon") is True
    assert "manual-addon" in manager.active_plugins
    # Opt-in persists: a fresh manager may auto-load it now.
    manager.unload_extension("manual-addon")
    assert ExtensionManager().load_extension("manual-addon") is True


def test_env_opt_in_allows_unverified(ext_env, monkeypatch):
    ext_dir, manager = ext_env
    _drop_extension(ext_dir)
    monkeypatch.setenv("REM_DL_ALLOW_UNVERIFIED_EXTENSIONS", "1")
    assert manager.load_extension("manual-addon") is True


def test_tampered_non_py_file_refused_even_on_enable(ext_env):
    ext_dir, manager = ext_env
    folder = _drop_extension(ext_dir, extra={"helper.so": b"native-v1"})
    _write_sidecar(folder)
    assert manager.load_extension("manual-addon") is True
    manager.unload_extension("manual-addon")
    (folder / "helper.so").write_bytes(b"native-v2-tampered")
    assert manager.discover_installed()[0]["integrity"] == "mismatch"
    assert manager.enable_extension("manual-addon") is False
    assert "manual-addon" not in manager.active_plugins


def test_deleted_sidecar_after_install_quarantines(ext_env):
    ext_dir, manager = ext_env
    folder = _drop_extension(ext_dir)
    _write_sidecar(folder)
    (folder / ".rems-integrity.json").unlink()
    assert manager.load_extension("manual-addon") is False


def test_non_py_entry_point_refused(ext_env):
    ext_dir, manager = ext_env
    folder = _drop_extension(ext_dir, entry="plugin.pyc")
    _write_sidecar(folder)
    assert manager.load_extension("manual-addon") is False


def test_github_download_never_honors_insecure_tls(monkeypatch):
    import core.extension_downloader as dl

    seen = {}

    class Resp:
        status_code = 200
        headers = {}

    def fake_get(url, **kwargs):
        seen.update(kwargs)
        return Resp()

    monkeypatch.setattr(dl.requests, "get", fake_get)
    dl._github_get("https://api.github.com/repos/a/b/releases/latest",
                   verify=False)
    assert seen["verify"] is True


def test_catalog_binding():
    from core.extension_downloader import SecurityError, _check_catalog_binding

    _check_catalog_binding("RemLover-Dev/Re-Watch", "rems-watcher")  # ok
    _check_catalog_binding("someone/other", "other")  # non-catalog ok
    with pytest.raises(SecurityError):
        _check_catalog_binding("evil/repo", "rems-watcher")
    with pytest.raises(SecurityError):
        _check_catalog_binding("RemLover-Dev/Re-Watch", "not-watcher")


def _drop_custom(ext_dir, code, ext_id="manual-addon", manifest_extra=None):
    folder = ext_dir / ext_id
    folder.mkdir(parents=True)
    manifest = {"id": ext_id, "name": ext_id, "version": "1.0.0",
                "entry_point": "plugin.py"}
    manifest.update(manifest_extra or {})
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "plugin.py").write_text(code, encoding="utf-8")
    return folder


_MARKER_CODE = (
    "import os\n"
    "def setup(app, socketio, context):\n"
    "    open(os.path.join(context['extension_dir'], 'ran.txt'), 'w').write('ran')\n"
    "    return object()\n")


def test_quarantined_and_tampered_code_never_executes(ext_env):
    ext_dir, manager = ext_env
    folder = _drop_custom(ext_dir, _MARKER_CODE)
    assert manager.load_extension("manual-addon") is False
    assert not (folder / "ran.txt").exists()
    _write_sidecar(folder)
    (folder / "plugin.py").write_text(_MARKER_CODE + "# tampered\n", encoding="utf-8")
    assert manager.enable_extension("manual-addon") is False
    assert not (folder / "ran.txt").exists()


def test_env_opt_in_false_values_and_mismatch_override(ext_env, monkeypatch):
    ext_dir, manager = ext_env
    folder = _drop_extension(ext_dir)
    for value in ("0", "false", "no", "off", ""):
        monkeypatch.setenv("REM_DL_ALLOW_UNVERIFIED_EXTENSIONS", value)
        assert manager.load_extension("manual-addon") is False, value
    # Env opt-in never overrides a tampered (mismatch) install.
    _write_sidecar(folder)
    (folder / "plugin.py").write_text("# tampered\n", encoding="utf-8")
    monkeypatch.setenv("REM_DL_ALLOW_UNVERIFIED_EXTENSIONS", "1")
    assert manager.load_extension("manual-addon") is False


def test_planted_pycache_bytecode_not_executed(ext_env, tmp_path):
    import importlib.util
    import py_compile
    import struct

    ext_dir, manager = ext_env
    folder = _drop_custom(
        ext_dir,
        "MARKER = 'source'\ndef setup(a, s, c):\n    return MARKER\n")
    evil = tmp_path / "evil.py"
    evil.write_text("MARKER = 'pwned'\ndef setup(a, s, c):\n    return MARKER\n",
                    encoding="utf-8")
    cache = importlib.util.cache_from_source(str(folder / "plugin.py"))
    (folder / "__pycache__").mkdir()
    py_compile.compile(str(evil), cfile=cache, dfile=str(folder / "plugin.py"))
    st = (folder / "plugin.py").stat()
    data = bytearray(open(cache, "rb").read())
    data[8:12] = struct.pack("<I", int(st.st_mtime))
    data[12:16] = struct.pack("<I", st.st_size)
    open(cache, "wb").write(bytes(data))
    _write_sidecar(folder)
    assert manager.discover_installed()[0]["integrity"] == "ok"
    assert manager.load_extension("manual-addon") is True
    assert manager.active_plugins["manual-addon"] == "source"


def test_teardown_runs_once_and_dataclass_plugin_loads(ext_env):
    ext_dir, manager = ext_env
    folder = _drop_custom(ext_dir, (
        "from dataclasses import dataclass\n"
        "calls = []\n"
        "@dataclass\n"
        "class Cfg:\n"
        "    x: int = 1\n"
        "def setup(a, s, c):\n"
        "    assert Cfg().x == 1\n"
        "    return None\n"
        "def teardown():\n"
        "    calls.append(1)\n"))
    _write_sidecar(folder)
    assert manager.load_extension("manual-addon") is True
    module = manager.plugin_modules["manual-addon"]
    assert manager.unload_extension("manual-addon") is True
    assert module.calls == [1]


def test_config_type_confusion(ext_env):
    ext_dir, manager = ext_env
    cfg = ext_dir.parent / "extensions.json"
    cfg.write_text(json.dumps({"extensions": {
        "manual-addon": {"enabled": "false", "allow_unverified": "false"}}}),
        encoding="utf-8")
    assert manager.is_enabled("manual-addon") is False
    assert manager._allow_unverified("manual-addon") is False
    cfg.write_text(json.dumps({"extensions": ["oops"]}), encoding="utf-8")
    manager.set_enabled("manual-addon", True)  # must not raise
    assert manager.is_enabled("manual-addon") is True
    cfg.write_text(json.dumps({"extensions": {"manual-addon": "oops"}}),
                   encoding="utf-8")
    manager.set_enabled("manual-addon", False)
    assert manager.is_enabled("manual-addon") is False


def test_failed_enable_reverts_opt_in_and_unknown_ids(ext_env):
    ext_dir, manager = ext_env
    _drop_custom(ext_dir, "def setup(a, s, c):\n    raise RuntimeError('boom')\n")
    assert manager.enable_extension("manual-addon") is False
    # The quarantine opt-in must not persist after failed setup.
    assert manager.load_extension("manual-addon") is False
    assert manager.enable_extension("nope-addon") is False
    assert manager.disable_extension("nope-addon") is False
    assert manager.uninstall_extension("nope-addon") is True  # nothing to remove
    cfg = json.loads((ext_dir.parent / "extensions.json").read_text(encoding="utf-8"))
    assert "nope-addon" not in cfg["extensions"]


def test_uninstall_broken_manifest_removes_folder_and_config(ext_env):
    ext_dir, manager = ext_env
    folder = _drop_extension(ext_dir)
    (folder / "manifest.json").write_text("{broken", encoding="utf-8")
    manager.set_enabled("manual-addon", True)
    assert manager.uninstall_extension("manual-addon") is True
    assert not folder.exists()
    cfg = json.loads((ext_dir.parent / "extensions.json").read_text(encoding="utf-8"))
    assert "manual-addon" not in cfg["extensions"]
    # Traversal ids are refused, never joined into a path.
    assert manager.uninstall_extension("../extensions") is False
    assert ext_dir.exists()


def test_empty_sidecar_is_mismatch(ext_env):
    ext_dir, manager = ext_env
    folder = _drop_extension(ext_dir)
    (folder / ".rems-integrity.json").write_text("{}", encoding="utf-8")
    assert manager.discover_installed()[0]["integrity"] == "mismatch"
    assert manager.load_extension("manual-addon") is False


def test_ui_contributions_come_from_load_snapshot(ext_env):
    ext_dir, manager = ext_env
    folder = _drop_custom(
        ext_dir, "def setup(a, s, c):\n    return object()\n",
        manifest_extra={"panel_html": "<p>original</p>",
                        "nav_tab": {"id": "tab1", "label": "Tab"}})
    _write_sidecar(folder)
    assert manager.load_extension("manual-addon") is True
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    manifest["panel_html"] = "<script>tampered</script>"
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    contrib = manager.get_ui_contributions()
    assert contrib["panels"] == [{"extension_id": "manual-addon",
                                   "html": "<p>original</p>"}]
    assert contrib["nav_tabs"][0]["panel_id"] == "tab1-panel"


def test_fingerprint_non_regular_and_symlink_sentinels(ext_env):
    import os

    ext_dir, _manager = ext_env
    folder = _drop_extension(ext_dir)
    if hasattr(os, "mkfifo"):
        os.mkfifo(folder / "pipe")
    (folder / "link.txt").symlink_to(folder / "plugin.py")
    fingerprint = extension_fingerprint(str(folder))
    if hasattr(os, "mkfifo"):
        assert fingerprint["pipe"] == "not-regular"
    assert fingerprint["link.txt"] == "symlink"


def test_symlinked_pycache_is_mismatch(ext_env, tmp_path):
    ext_dir, manager = ext_env
    folder = _drop_extension(ext_dir)
    _write_sidecar(folder)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (folder / "__pycache__").symlink_to(elsewhere, target_is_directory=True)
    assert manager.discover_installed()[0]["integrity"] == "mismatch"
    assert manager.load_extension("manual-addon") is False


def test_case_variant_id_resolves_to_installed(ext_env):
    ext_dir, manager = ext_env
    folder = _drop_extension(ext_dir)
    _write_sidecar(folder)
    assert manager.enable_extension("MANUAL-ADDON") is True
    assert "manual-addon" in manager.active_plugins
    assert manager.disable_extension("Manual-Addon") is True
    assert "manual-addon" not in manager.active_plugins
    assert manager.is_enabled("manual-addon") is False
    assert manager.uninstall_extension("MANUAL-ADDON") is True
    assert not folder.exists()
