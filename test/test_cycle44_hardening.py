"""Cycle 44: atomic_io no-clobber fallback, runtime_paths env,
appearance/viewer/selection/date-picker JS pins.
(jobs/tag_excludes findings handed to Lord side — theirs to land.)"""
import errno
import os
import stat
import sys
from pathlib import Path

import pytest

from core import atomic_io, runtime_paths

WEB = Path(__file__).resolve().parent.parent / "web" / "js"


def _js(name):
    return (WEB / name).read_text(encoding="utf-8")


# --- atomic_io ---
def test_install_no_clobber_without_hardlinks(tmp_path, monkeypatch):
    staged = tmp_path / "staged.jxl"
    staged.write_bytes(b"NEW")
    out = tmp_path / "out"
    out.mkdir()
    (out / "pic.jxl").write_bytes(b"OLD")

    def no_link(src, dst):
        raise PermissionError(errno.EPERM, "no hard links")

    monkeypatch.setattr(os, "link", no_link)
    target = atomic_io.install_no_clobber(staged, out, "pic.jxl")
    assert (out / "pic.jxl").read_bytes() == b"OLD"  # never clobbered
    assert target.name == "pic (1).jxl"
    assert target.read_bytes() == b"NEW"


def test_install_no_clobber_rejects_traversal(tmp_path):
    staged = tmp_path / "s.jxl"
    staged.write_bytes(b"x")
    for name in ("../escape.jxl", "a/b.jxl", "a\\b.jxl", "", ".."):
        with pytest.raises(ValueError):
            atomic_io.install_no_clobber(staged, tmp_path, name)


def test_install_no_clobber_missing_staged_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        atomic_io.install_no_clobber(tmp_path / "nope", tmp_path, "o.jxl")


def test_write_lines_generator_survives_tmp_race(tmp_path, monkeypatch):
    target = str(tmp_path / "w.txt")
    real_replace = os.replace
    calls = {"n": 0}

    def flaky(src, dst, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            os.unlink(src, dir_fd=kwargs.get("src_dir_fd"))
            raise FileNotFoundError(errno.ENOENT, "tmp vanished")
        return real_replace(src, dst, **kwargs)

    monkeypatch.setattr(os, "replace", flaky)
    atomic_io.write_lines(target, (x for x in ["a\n", "b\n"]))
    assert Path(target).read_text() == "a\nb\n"


def test_bak_symlink_not_written_through_and_mode_tight(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    store = tmp_path / "store.json"
    os.symlink(victim, str(store) + ".bak")
    atomic_io.write_json(str(store), {"x": 1})
    assert victim.read_text() == "keep me"
    assert not os.path.islink(str(store) + ".bak")
    main_mode = stat.S_IMODE(os.stat(store).st_mode)
    bak_mode = stat.S_IMODE(os.stat(str(store) + ".bak").st_mode)
    assert bak_mode & ~main_mode == 0


def test_env_uppercase_gets_no_bak_and_600(tmp_path):
    env = tmp_path / ".ENV"
    env.write_text("A=1\n")  # default mode; write must tighten to 600
    atomic_io.write_lines(str(env), ["A=2\n"])
    assert not (tmp_path / ".ENV.bak").exists()
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(env).st_mode) == 0o600


# --- runtime_paths ---
def test_webview_gui_strips_env(monkeypatch):
    monkeypatch.setenv("REMS_WEBVIEW_GUI", " gtk ")
    monkeypatch.delenv("PYWEBVIEW_GUI", raising=False)
    assert runtime_paths.webview_gui() == "gtk"


def test_resource_root_empty_meipass(monkeypatch):
    monkeypatch.setattr(sys, "_MEIPASS", "", raising=False)
    assert runtime_paths.resource_root() == runtime_paths.source_root()


def test_app_base_dir_expands_vars(monkeypatch, tmp_path):
    monkeypatch.setenv("REMS_TEST_BASE", str(tmp_path))
    monkeypatch.setenv("REMS_DATA_DIR", "$REMS_TEST_BASE/data")
    runtime_paths.app_base_dir.cache_clear()
    try:
        assert runtime_paths.app_base_dir() == str(tmp_path / "data")
    finally:
        runtime_paths.app_base_dir.cache_clear()


# --- JS pins ---
def test_appearance_rgba_and_popover():
    js = _js("appearance.js")
    assert "rgba?" in js and "alpha<1" in js          # alpha preserved
    assert "oldPop._btn===btn" in js                   # toggle-close
    assert "pop._closePop" in js and "aria-expanded" in js
    assert "Math.max(8,Math.min(r.left" in js          # on-screen clamp
    assert "_escAnyOpen('confirm'" in js              # Esc yields to confirm (cycle69)
    # wallpaper applied before the colors guard
    assert js.index("updateBackground(activeTabBtn") < js.index("if (!colors) return;")


def test_viewer_sniff_and_cache_protect():
    js = _js("viewer.js")
    assert "urlPath" in js                             # filename can't shadow URL ext
    assert "content-length') !== null" in js           # missing header != 0
    assert "disp !== protectUrl" in js and "key !== protectUrl" in js
    assert "clearViewerFitRaster(true)" in js          # prepare keeps key
    assert "width * height > 32 * 1024 * 1024" in js  # output cap


def test_date_picker_guards_and_roving():
    script = _js("script.js")
    assert script.count("_escAnyOpen(") >= 4  # cycle69 layer map guards
    assert "rovingDay" in script
    assert 'tabindex="${cur ? 0 : -1}"' in script
    ux = _js("ux.js")
    assert "event.key === 'Home'" in ux
    assert "c.tabIndex = c === next ? 0 : -1" in ux
    assert "_escAnyOpen('confirm', 'ctx'" in ux  # '/' guard (cycle71)


def test_selection_edge_tick_disconnect():
    js = _js("selection.js")
    assert "!_band.box.isConnected" in js
    assert "b.box.isConnected) _bandApply()" in js


def test_env_variants_are_secret_files(tmp_path):
    # .env.* carry secrets too: 0o600 and no .bak second copy
    for name in (".env", ".env.local", ".env.production", ".ENV.local"):
        path = tmp_path / name
        atomic_io.write_json(str(path), {"k": "v"})
        assert not (tmp_path / (name + ".bak")).exists(), name
        if os.name != "nt":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600, name
    # .envrc is a different file: normal backup behaviour stays
    atomic_io.write_json(str(tmp_path / ".envrc"), {"k": "v"})
    assert (tmp_path / ".envrc.bak").exists()


def test_install_no_clobber_fsyncs_directory(tmp_path, monkeypatch):
    staged = tmp_path / "staged.jxl"
    staged.write_bytes(b"NEW")
    out = tmp_path / "out"
    synced = []
    real_fsync = os.fsync

    def spy(fd):
        synced.append(os.fstat(fd).st_mode)
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", spy)
    target = atomic_io.install_no_clobber(staged, out, "pic.jxl")
    assert target.read_bytes() == b"NEW"
    if os.name != "nt":
        # the directory entry itself was fsynced, not just the file
        assert any(stat.S_ISDIR(m) for m in synced)
