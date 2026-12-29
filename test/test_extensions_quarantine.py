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
