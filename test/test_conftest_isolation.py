"""Pins for conftest's data-file isolation net (cycle 33).

The helpers are pure, so they are loaded straight from test/conftest.py
without relying on pytest's conftest import machinery.
"""
import importlib.util
import os
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "rems_conftest", Path(__file__).with_name("conftest.py"))
_CONFTEST = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_CONFTEST)

_is_data_path = _CONFTEST._is_data_path
_redirect_target = _CONFTEST._redirect_target


@pytest.mark.parametrize("name,value", [
    ("HISTORY_FILE", "/app/database/history.json"),
    ("CACHE_DIR", "/app/database/cache"),
    ("STORE_PATH", "database/store.json"),
    ("INDEX_DB", r"C:\app\database\index.db"),
    ("TOKEN_FILE", Path("/app/database/token")),
    ("DATA_DIR", "/app/database"),
])
def test_data_paths_recognised(name, value):
    assert _is_data_path(name, value)


@pytest.mark.parametrize("name,value", [
    ("HISTORY_FILE", "/app/my_database_backup/history.json"),
    ("HISTORY", "/app/database/history.json"),
    ("HISTORY_FILE", 123),
    ("HISTORY_FILE", None),
    ("OTHER_PATH", "/app/static/logo.png"),
])
def test_non_data_paths_untouched(name, value):
    assert not _is_data_path(name, value)


def test_same_basename_different_roots_do_not_collide(tmp_path):
    a = _redirect_target(str(tmp_path), "core.alpha", "STATE_FILE",
                         "/app/database/state.json")
    b = _redirect_target(str(tmp_path), "core.beta", "STATE_FILE",
                         "/other/database/state.json")
    assert a != b
    # the same original path is the same temp file in any module, and
    # a file inside a redirected dir still joins equal to that dir
    c = _redirect_target(str(tmp_path), "core.beta", "STATE_FILE",
                         "/app/database/state.json")
    assert a == c
    d = _redirect_target(str(tmp_path), "core.alpha", "DATA_DIR",
                         "/app/database")
    assert a == os.path.join(d, "state.json")


def test_redirect_preserves_type_and_creates_dirs(tmp_path):
    as_str = _redirect_target(str(tmp_path), "core.alpha", "CACHE_DIR",
                              "/app/database/cache")
    assert isinstance(as_str, str) and os.path.isdir(as_str)
    as_path = _redirect_target(str(tmp_path), "core.alpha", "TOKEN_FILE",
                               Path("/app/database/token"))
    assert isinstance(as_path, Path) and as_path.parent.is_dir()


def test_env_snapshot_applied_on_setup(monkeypatch):
    monkeypatch.setenv("REMS_CYCLE33_SPILL", "1")
    _CONFTEST._apply_env_snapshot()
    assert "REMS_CYCLE33_SPILL" not in os.environ
