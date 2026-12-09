import json
import zipfile

import pytest

pytestmark = pytest.mark.usefixtures("bypass_access_guard")

from core.extension_downloader import (
    SecurityError,
    _safe_extract_zip,
    install_from_local_path,
)
from core.extensions import ExtensionManager
from Rems_Dl import app


@pytest.fixture
def temp_ext_dir(tmp_path, monkeypatch):
    """Fixture to isolate extension directory during tests."""
    ext_dir = tmp_path / "extensions"
    cfg_file = tmp_path / "extensions.json"
    ext_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("core.extensions.EXTENSIONS_DIR", str(ext_dir))
    monkeypatch.setattr("core.extensions.EXTENSIONS_CONFIG_FILE", str(cfg_file))
    monkeypatch.setattr("core.extension_downloader.EXTENSIONS_DIR", str(ext_dir))

    manager = ExtensionManager()
    monkeypatch.setattr("core.extensions._extension_manager", manager)
    return ext_dir, manager


def test_extension_manager_catalog(temp_ext_dir):
    _, manager = temp_ext_dir
    catalog = manager.get_catalog()
    assert isinstance(catalog, list)
    assert len(catalog) >= 1

    watcher_entry = next((c for c in catalog if c["id"] == "rems-watcher"), None)
    assert watcher_entry is not None
    assert watcher_entry["name"] == "Rems Watcher"
    assert watcher_entry["installed"] is False


def test_zip_slip_security_prevention(tmp_path):
    """Verify that malicious archives attempting directory traversal are blocked."""
    evil_zip = tmp_path / "evil.zip"
    extract_target = tmp_path / "target"
    extract_target.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(str(evil_zip), "w") as zf:
        zf.writestr("../../evil.txt", "malicious payload")

    with pytest.raises(SecurityError, match="Unsafe archive path"):
        _safe_extract_zip(str(evil_zip), str(extract_target))


def test_clean_ext_id_rejects_traversal_and_reserved_names():
    from core.extension_downloader import _clean_ext_id
    for bad in ("../../downloads", "..", "a/b", "a\\b", "", "x" * 101, "CON", "lpt9"):
        assert _clean_ext_id(bad) is None, bad
    assert _clean_ext_id("mock-addon") == "mock-addon"


def test_zip_rejects_symlink_entries(tmp_path):
    evil = tmp_path / "link.zip"
    with zipfile.ZipFile(str(evil), "w") as zf:
        info = zipfile.ZipInfo("link")
        info.external_attr = 0o120777 << 16
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(SecurityError, match="Unsafe archive path"):
        _safe_extract_zip(str(evil), str(tmp_path / "t1"))


def test_zip_rejects_duplicate_paths_casefolded(tmp_path):
    dup = tmp_path / "dup.zip"
    with zipfile.ZipFile(str(dup), "w") as zf:
        zf.writestr("a.txt", "1")
        zf.writestr("A.txt", "2")
    with pytest.raises(SecurityError, match="Duplicate archive path"):
        _safe_extract_zip(str(dup), str(tmp_path / "t2"))


def test_github_redirect_must_stay_on_github(monkeypatch):
    import core.extension_downloader as dl

    class Redirect:
        status_code = 302
        headers = {"Location": "https://evil.example/x.zip"}

        def close(self):
            pass

    monkeypatch.setattr(dl.requests, "get", lambda *a, **k: Redirect())
    with pytest.raises(SecurityError, match="Invalid GitHub download URL"):
        dl._github_get("https://api.github.com/repos/a/b/releases/latest")


def test_install_from_local_archive_and_lifecycle(temp_ext_dir, tmp_path):
    _ext_dir, manager = temp_ext_dir

    # Create a valid test extension archive
    ext_src = tmp_path / "mock_ext"
    ext_src.mkdir(parents=True, exist_ok=True)

    manifest_data = {
        "id": "mock-addon",
        "name": "Mock Addon",
        "version": "1.2.0",
        "author": "Tester",
        "entry_point": "plugin.py",
        "nav_tab": {
            "id": "mock_tab",
            "label": "Mock Tab"
        }
    }

    with open(ext_src / "manifest.json", "w", encoding="utf-8") as f:
        json.dump(manifest_data, f)

    plugin_code = """
class MockPlugin:
    def __init__(self, app, socketio, context):
        self.context = context
        self.active = False
    def setup(self):
        self.active = True
    def teardown(self):
        self.active = False

def setup(app, socketio, context):
    p = MockPlugin(app, socketio, context)
    p.setup()
    return p
"""
    with open(ext_src / "plugin.py", "w", encoding="utf-8") as f:
        f.write(plugin_code)

    mock_zip = tmp_path / "mock-addon-1.2.0.zip"
    with zipfile.ZipFile(str(mock_zip), "w") as zf:
        zf.writestr("mock-addon-1.2.0/manifest.json", json.dumps(manifest_data))
        zf.writestr("mock-addon-1.2.0/plugin.py", plugin_code)

    # Install the extension
    ok, _msg = install_from_local_path(str(mock_zip), "mock-addon")
    assert ok is True

    # Verify discovery
    installed = manager.discover_installed()
    assert len(installed) == 1
    assert installed[0]["id"] == "mock-addon"
    assert installed[0]["version"] == "1.2.0"
    assert installed[0]["enabled"] is True

    # Verify UI contributions
    contrib = manager.get_ui_contributions()
    assert len(contrib["nav_tabs"]) == 1
    assert contrib["nav_tabs"][0]["id"] == "mock_tab"

    # Test disable
    assert manager.disable_extension("mock-addon") is True
    assert manager.is_enabled("mock-addon") is False
    assert "mock-addon" not in manager.active_plugins

    # Test re-enable
    assert manager.enable_extension("mock-addon") is True
    assert manager.is_enabled("mock-addon") is True
    assert "mock-addon" in manager.active_plugins

    # Test uninstall
    assert manager.uninstall_extension("mock-addon") is True
    assert len(manager.discover_installed()) == 0


def test_api_extensions_endpoints():
    client = app.test_client()

    headers = {"User-Agent": "RemsDlDesktopApp/1.0"}
    resp = client.get("/api/extensions", headers=headers)
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["success"] is True
    assert "extensions" in data
    assert "contributions" in data


def test_install_failed_messages_contract(monkeypatch, tmp_path):
    # SecurityError = curated validation message, passed through verbatim;
    # any other failure must come back generic — never raw exception text.
    import core.extension_downloader as dl

    def raiser(kind, text):
        def boom(*_a, **_k):
            raise kind(text)
        return boom

    monkeypatch.setattr(dl, "_install_source",
                        raiser(dl.SecurityError, "Manifest ID must match the extension ID"))
    ok, msg = dl.install_from_local_path(str(tmp_path), "x")
    assert (ok, msg) == (False, "Manifest ID must match the extension ID")

    monkeypatch.setattr(dl, "_install_source",
                        raiser(RuntimeError, "boom reads /etc/passwd"))
    ok, msg = dl.install_from_local_path(str(tmp_path), "x")
    assert (ok, msg) == (False, "Extension installation failed.")

    monkeypatch.setattr(dl, "fetch_release_info",
                        raiser(dl.SecurityError, "Use a GitHub owner/repository name"))
    ok, msg = dl.install_from_github("some/repo")
    assert (ok, msg) == (False, "Use a GitHub owner/repository name")

    monkeypatch.setattr(dl, "fetch_release_info",
                        raiser(RuntimeError, "boom http://secret/token"))
    ok, msg = dl.install_from_github("some/repo")
    assert (ok, msg) == (False, "Extension installation from GitHub failed.")
