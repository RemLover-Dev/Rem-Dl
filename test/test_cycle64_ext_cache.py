"""Cycle 64: catalog integrity display is cached on a stat signature;
the load path still full-fingerprints, so same-size/same-mtime tamper
is refused at load even if the cached display verdict is stale."""
import json
import os

import pytest

from core import extensions as ext_mod
from core.extensions import ExtensionManager, extension_fingerprint


@pytest.fixture()
def ext_dir(tmp_path, monkeypatch):
    root = tmp_path / "extensions"
    folder = root / "demo-ext"
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps(
        {"id": "demo-ext", "name": "Demo", "entry_point": "plugin.py"}))
    (folder / "plugin.py").write_text("VALUE = 1\n")
    monkeypatch.setattr(ext_mod, "EXTENSIONS_DIR", str(root))
    sidecar = folder / ext_mod.INTEGRITY_FILE
    sidecar.write_text(json.dumps(extension_fingerprint(str(folder))))
    return folder


def test_discover_caches_integrity_hash(ext_dir, monkeypatch):
    calls = []
    real = ext_mod.extension_fingerprint
    monkeypatch.setattr(ext_mod, "extension_fingerprint",
                        lambda f: calls.append(f) or real(f))
    mgr = ExtensionManager()
    first = mgr.discover_installed()
    second = mgr.discover_installed()
    assert first[0]["integrity"] == second[0]["integrity"] == "ok"
    assert len(calls) == 1  # second scan served from the stat cache


def test_tamper_changes_signature_and_status(ext_dir):
    mgr = ExtensionManager()
    assert mgr.discover_installed()[0]["integrity"] == "ok"
    (ext_dir / "plugin.py").write_text("VALUE = 2  # longer\n")
    found = mgr.discover_installed()[0]
    assert found["integrity"] == "mismatch"
    assert found["quarantined"] is True


def test_same_size_mtime_tamper_still_refused_at_load(ext_dir):
    mgr = ExtensionManager()
    assert mgr.discover_installed()[0]["integrity"] == "ok"
    plugin = ext_dir / "plugin.py"
    st = plugin.stat()
    plugin.write_text("VALUE = 9\n")  # same size
    os.utime(plugin, ns=(st.st_atime_ns, st.st_mtime_ns))
    # display cache may be stale by design...
    assert mgr.discover_installed()[0]["integrity"] == "ok"
    # ...but the full fingerprint used before exec catches it
    assert ExtensionManager._integrity_status(str(ext_dir)) == "mismatch"
    assert mgr.load_extension("demo-ext") is False


def test_enable_reverifies_full_fingerprint(ext_dir):
    mgr = ExtensionManager()
    assert mgr.enable_extension("demo-ext") is True
    plugin = ext_dir / "plugin.py"
    st = plugin.stat()
    plugin.write_text("VALUE = 9\n")
    os.utime(plugin, ns=(st.st_atime_ns, st.st_mtime_ns))
    # cached display still says ok, but enable must full-verify and
    # take the tampered already-active copy down
    assert mgr.enable_extension("demo-ext") is False
    assert "demo-ext" not in mgr.active_plugins
