"""Cycle22 part C: CodeQL path/command-line injection barriers in Rems_Dl.py.

Pins: literal subprocess scripts with user paths passed via the environment
(never interpolated into -Command/-e), bare startswith containment before
file sinks, safe_join for static/wallpaper serving, and the picker allowlist
reading the server-recorded key instead of the request string.
"""
import inspect
import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

pytestmark = pytest.mark.usefixtures("bypass_access_guard")

import Rems_Dl

H = {"User-Agent": "RemsDlDesktopApp/1.0"}


@pytest.fixture
def client():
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


@pytest.fixture
def lib(tmp_path, monkeypatch):
    (tmp_path / "two.png").write_bytes(b"y")
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(tmp_path))
    return tmp_path


def test_clipboard_windows_paths_via_env_not_script(client, lib):
    evil = lib / "a'; Set-Clipboard evil.png"
    evil.write_bytes(b"z")
    mock_run = MagicMock()
    mock_run.return_value.returncode = 0
    with patch("sys.platform", "win32"), patch("subprocess.run", mock_run):
        r = client.post("/api/clipboard?uri=1", data=evil.name, headers=H)
    assert r.status_code == 200
    argv = mock_run.call_args[0][0]
    assert "Set-Clipboard" in argv[4]
    assert "evil" not in argv[4]  # filename never enters the script text
    env = mock_run.call_args[1]["env"]
    assert json.loads(env["REMS_CLIP_PATHS"]) == [os.path.realpath(str(evil))]


def test_clipboard_darwin_paths_via_env_not_script(client, lib):
    mock_run = MagicMock()
    mock_run.return_value.returncode = 0
    with patch("sys.platform", "darwin"), patch("subprocess.run", mock_run):
        r = client.post("/api/clipboard?uri=1", data="two.png", headers=H)
    assert r.status_code == 200
    script = mock_run.call_args[0][0][2]
    assert "two.png" not in script
    env = mock_run.call_args[1]["env"]
    assert env["REMS_CLIP_COUNT"] == "1"
    assert env["REMS_CLIP_PATH_0"] == os.path.realpath(str(lib / "two.png"))


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_pick_folder_start_via_env_not_script(platform, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setitem(sys.modules, "webview", MagicMock(windows=[]))
    seen = {}

    def fake_run(argv, **kw):
        seen["argv"], seen["env"] = argv, kw.get("env") or {}
        return MagicMock(returncode=0, stdout=str(tmp_path) + "\n")

    monkeypatch.setattr(Rems_Dl.subprocess, "run", fake_run)
    assert Rems_Dl._pick_folder_desktop(str(tmp_path)) == str(tmp_path)
    script = seen["argv"][-1]
    assert str(tmp_path) not in script
    assert seen["env"]["REMS_PICK_START"] == os.path.realpath(str(tmp_path))


def test_thumb_by_name_traversal_and_missing(client, lib):
    r = client.get("/api/thumb_by_name/..%2f..%2fRems_Dl.py", headers=H)
    assert r.status_code in (403, 404)
    assert client.get("/api/thumb_by_name/nope.png", headers=H).status_code == 404


def test_static_and_wallpaper_traversal_404(client, tmp_path, monkeypatch):
    monkeypatch.setattr(Rems_Dl, "BASE_DIR", str(tmp_path))
    assert client.get("/user_wallpapers/..%2f..%2fRems_Dl.py",
                      headers=H).status_code == 404
    assert client.get("/%2e%2e%2fRems_Dl.py", headers=H).status_code == 404
    assert client.get("/css/style.css", headers=H).status_code == 200


def test_no_interpolated_subprocess_scripts_or_mklink():
    src = inspect.getsource(Rems_Dl)
    for gone in ('"mklink"', "ps_start", "osa_items",
                 "return send_from_directory"):
        assert gone not in src, gone
    # picker allowlist: both path-mode readers use the recorded key
    assert src.count("next((k for k in _wp_recent_picks") == 2


def test_delete_bare_containment_before_file_sinks():
    src = inspect.getsource(Rems_Dl._delete_gallery_item)
    barrier = src.index("full_path.startswith(root + os.sep)")
    assert barrier < src.index("os.path.exists(full_path)")
    assert barrier < src.index("os.remove(full_path)")


def test_thumb_by_name_bare_containment():
    src = inspect.getsource(Rems_Dl.thumb_by_name)
    assert src.count("full.startswith(root + os.sep)") == 2
    assert "_allowed_image_dir" not in src
