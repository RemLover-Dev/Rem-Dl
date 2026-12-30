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
        zf.writestr("good.txt", "ok")
        zf.writestr("../../evil.txt", "malicious payload")

    with pytest.raises(SecurityError, match="Unsafe archive path"):
        _safe_extract_zip(str(evil_zip), str(extract_target))
    # Validation happens before extraction: nothing was written at all.
    assert not (tmp_path / "evil.txt").exists()
    assert not (extract_target / "good.txt").exists()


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
    assert installed[0]["integrity"] == "ok"
    assert installed[0]["verified"] is True
    assert manager.active_plugins["mock-addon"].active is True

    # Verify UI contributions
    contrib = manager.get_ui_contributions()
    assert len(contrib["nav_tabs"]) == 1
    assert contrib["nav_tabs"][0]["id"] == "mock_tab"

    # Test disable
    plugin = manager.active_plugins["mock-addon"]
    assert manager.disable_extension("mock-addon") is True
    assert manager.is_enabled("mock-addon") is False
    assert "mock-addon" not in manager.active_plugins
    assert plugin.active is False
    assert manager.get_ui_contributions() == {"nav_tabs": [], "panels": []}

    # Test re-enable
    assert manager.enable_extension("mock-addon") is True
    assert manager.is_enabled("mock-addon") is True
    assert "mock-addon" in manager.active_plugins

    # Test uninstall
    assert manager.uninstall_extension("mock-addon") is True
    assert len(manager.discover_installed()) == 0
    assert not (_ext_dir / "mock-addon").exists()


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


def test_zip_dot_slash_prefix_and_reserved_and_conflicts(tmp_path):
    ok_zip = tmp_path / "ok.zip"
    with zipfile.ZipFile(str(ok_zip), "w") as zf:
        zf.writestr("./manifest.json", "{}")
        zf.writestr("./plugin.py", "x = 1\n")
    target = tmp_path / "ok-target"
    assert _safe_extract_zip(str(ok_zip), str(target)) is True
    assert (target / "plugin.py").exists()

    for name, entries in (
        ("reserved", ["CON.txt"]),
        ("conflict", ["a", "a/b.txt"]),
        ("nfc-dup", ["café.txt", "café.txt"]),
    ):
        bad = tmp_path / f"{name}.zip"
        with zipfile.ZipFile(str(bad), "w") as zf:
            for entry in entries:
                zf.writestr(entry, "x")
        with pytest.raises(SecurityError):
            _safe_extract_zip(str(bad), str(tmp_path / f"{name}-target"))


class _FakeResp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.content = json.dumps(payload).encode() if not isinstance(payload, Exception) else b"{}"

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def test_fetch_release_info_shapes(monkeypatch):
    import core.extension_downloader as dl

    def serve(payload, status_code=200):
        monkeypatch.setattr(
            dl, "_github_get",
            lambda *a, **k: _FakeResp(payload, status_code))

    serve({"tag_name": "v1.2.3", "zipball_url": "https://api.github.com/z",
           "assets": [{"name": "notes.txt", "browser_download_url": "https://x/n"},
                      {"name": "ext.ZIP", "browser_download_url": "https://x/e.zip"}]})
    info = dl.fetch_release_info("owner/repo")
    assert info["version"] == "1.2.3"
    assert info["download_url"] == "https://x/e.zip"

    serve({"tag_name": "version9", "zipball_url": "https://api.github.com/z",
           "assets": "not-a-list"})
    assert dl.fetch_release_info("owner/repo")["version"] == "version9"

    for payload in (["not-a-dict"], {"tag_name": 5}, {"assets": [42]},
                    ValueError("bad json")):
        serve(payload)
        with pytest.raises(RuntimeError):
            dl.fetch_release_info("owner/repo")
    serve({}, status_code=404)
    with pytest.raises(RuntimeError):
        dl.fetch_release_info("owner/repo")
    with pytest.raises(SecurityError):
        dl.fetch_release_info("../etc")


def test_catalog_binding_case_variants_and_default_id(monkeypatch):
    import core.extension_downloader as dl

    dl._check_catalog_binding("remlover-dev/re-watch", "rems-watcher")
    with pytest.raises(SecurityError):
        dl._check_catalog_binding("evil/repo", "Rems-Watcher")

    def stop(_repo):
        raise SecurityError("stop-after-binding")

    monkeypatch.setattr(dl, "fetch_release_info", stop)
    # No explicit id: the catalog repo must derive "rems-watcher"
    # (binding passes, fetch is reached), not "re-watch".
    ok, msg = dl.install_from_github("RemLover-Dev/Re-Watch")
    # Non-allowlisted SecurityError text never reaches the response.
    assert (ok, msg) == (False, "Extension installation from GitHub rejected.")


def test_check_for_updates_zero_padded_versions(temp_ext_dir, monkeypatch):
    import core.extension_downloader as dl

    ext_dir, _manager = temp_ext_dir
    folder = ext_dir / "mock-addon"
    folder.mkdir()
    (folder / "manifest.json").write_text(json.dumps(
        {"id": "mock-addon", "version": "1.0", "entry_point": "plugin.py"}),
        encoding="utf-8")
    (folder / "plugin.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(dl, "fetch_release_info",
                        lambda repo: {"version": "1.0.0", "body": ""})
    assert dl.check_for_updates("mock-addon", "o/r")["has_update"] is False
    monkeypatch.setattr(dl, "fetch_release_info",
                        lambda repo: {"version": "1.0.1", "body": ""})
    assert dl.check_for_updates("mock-addon", "o/r")["has_update"] is True


def test_local_directory_install_size_cap(temp_ext_dir, tmp_path, monkeypatch):
    import core.extension_downloader as dl

    src = tmp_path / "big-addon"
    src.mkdir()
    (src / "manifest.json").write_text(json.dumps(
        {"id": "big-addon", "entry_point": "plugin.py"}), encoding="utf-8")
    (src / "plugin.py").write_text("x = 1\n" * 100, encoding="utf-8")
    monkeypatch.setattr(dl, "MAX_EXTRACTED", 10)
    ok, msg = dl.install_from_local_path(str(src), "big-addon")
    assert ok is False
    assert "limits" in msg


def _write_addon_src(tmp_path, name, version, code):
    src = tmp_path / name
    src.mkdir()
    (src / "manifest.json").write_text(json.dumps(
        {"id": "mock-addon", "version": version,
         "entry_point": "plugin.py"}), encoding="utf-8")
    (src / "plugin.py").write_text(code, encoding="utf-8")
    return src


def test_update_of_disabled_extension_stays_disabled(temp_ext_dir, tmp_path):
    _ext_dir, manager = temp_ext_dir
    ok, _ = install_from_local_path(
        str(_write_addon_src(tmp_path, "v1", "1.0",
                             "def setup(a, s, c):\n    return object()\n")),
        "mock-addon")
    assert ok is True
    assert manager.disable_extension("mock-addon") is True
    ok, _ = install_from_local_path(
        str(_write_addon_src(tmp_path, "v2", "2.0",
                             "def setup(a, s, c):\n    return object()\n")),
        "mock-addon")
    assert ok is True
    assert manager.is_enabled("mock-addon") is False
    assert "mock-addon" not in manager.active_plugins
    assert manager.discover_installed()[0]["version"] == "2.0"


def test_failed_update_rolls_back_to_previous(temp_ext_dir, tmp_path):
    _ext_dir, manager = temp_ext_dir
    ok, _ = install_from_local_path(
        str(_write_addon_src(tmp_path, "v1", "1.0",
                             "def setup(a, s, c):\n    return object()\n")),
        "mock-addon")
    assert ok is True
    ok, _msg = install_from_local_path(
        str(_write_addon_src(
            tmp_path, "v2", "2.0",
            "def setup(a, s, c):\n    raise RuntimeError('boom')\n")),
        "mock-addon")
    assert ok is False
    found = manager.discover_installed()
    assert found[0]["version"] == "1.0"
    assert found[0]["integrity"] == "ok"
    assert "mock-addon" in manager.active_plugins  # previous reloaded


def test_check_for_updates_prerelease_and_huge_digits(temp_ext_dir, monkeypatch):
    import core.extension_downloader as dl

    ext_dir, _manager = temp_ext_dir
    folder = ext_dir / "mock-addon"
    folder.mkdir()
    (folder / "manifest.json").write_text(json.dumps(
        {"id": "mock-addon", "version": "2.0", "entry_point": "plugin.py"}),
        encoding="utf-8")
    (folder / "plugin.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(dl, "fetch_release_info",
                        lambda repo: {"version": "2.0rc1", "body": ""})
    assert dl.check_for_updates("mock-addon", "o/r")["has_update"] is False
    monkeypatch.setattr(
        dl, "fetch_release_info",
        lambda repo: {"version": "9" * 5000 + ".0", "body": ""})
    assert dl.check_for_updates("mock-addon", "o/r")["has_update"] is True


def test_fetch_release_info_streams_with_size_cap(monkeypatch):
    import core.extension_downloader as dl

    class _StreamResp:
        status_code = 200

        def __init__(self, chunks):
            self._chunks = chunks
            self.yielded = 0

        def iter_content(self, chunk_size=65536):
            for chunk in self._chunks:
                self.yielded += 1
                yield chunk

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    big = _StreamResp([b"x" * 600_000, b"y" * 600_000, b"z" * 600_000])
    monkeypatch.setattr(dl, "_github_get", lambda *a, **k: big)
    with pytest.raises(RuntimeError, match="too large"):
        dl.fetch_release_info("owner/repo")
    assert big.yielded == 2  # stopped at the cap, body never fully read
