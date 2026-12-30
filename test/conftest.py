import hashlib
import importlib
import os
import pkgutil
import re
import tempfile
from pathlib import Path

import pytest

import core.shared

# Snapshot the process env BEFORE any test module is imported (collection
# order makes some module import Rems_Dl, whose load_dotenv() spills .env
# values into os.environ and breaks test_settings' env-derived defaults).
# Every test starts and ends with this pristine env.
_ENV_SNAPSHOT = dict(os.environ)


def _apply_env_snapshot():
    # diff-restore: clear() would also drop pytest's own runtime env vars
    for k in [k for k in os.environ
              if k not in _ENV_SNAPSHOT and not k.startswith("PYTEST")]:
        os.environ.pop(k, None)
    os.environ.update(_ENV_SNAPSHOT)


@pytest.fixture(autouse=True)
def _restore_env():
    # Setup too: collection-time load_dotenv spill must not reach test #1.
    _apply_env_snapshot()
    yield
    _apply_env_snapshot()


_DATA_SUFFIXES = ("_FILE", "_DIR", "_PATH", "_DB")


def _is_data_path(name, value):
    """True for module/class constants pointing into the app database/ tree.

    Accepts str and Path, either separator (forward slashes survive on
    Windows), and *_FILE/*_DIR/*_PATH/*_DB names. The database segment must
    be a whole path component, so 'my_database_backup/x' is untouched.
    """
    if not name.endswith(_DATA_SUFFIXES):
        return False
    if not isinstance(value, (str, os.PathLike)):
        return False
    parts = [seg for seg in re.split(r"[/\\]+", os.fspath(value)) if seg]
    return "database" in parts


def _redirect_target(tmp, owner, name, value):
    """Session-temp target for a data constant, type preserved.

    Directories (and file parents) are created so writers that assume
    the dir exists keep working.
    """
    # Mirror the path from its database/ segment under a hash of the
    # prefix before it: relationships survive (a *_DB inside *_DIR
    # still joins equal), distinct data roots do not collide, and the
    # same original path in two modules is the same temp file.
    parts = [seg for seg in re.split(r"[/\\]+", os.fspath(value)) if seg]
    if "database" in parts:
        cut = parts.index("database")
        scope = hashlib.sha1("/".join(parts[:cut]).encode()).hexdigest()[:10]
        rel = parts[cut:]
    else:
        scope = owner.replace(".", "_")
        rel = [parts[-1] if parts else name.lower()]
    base = rel[-1]
    target = os.path.join(tmp, scope, *rel)
    if name.endswith("_DIR") or not os.path.splitext(base)[1]:
        os.makedirs(target, exist_ok=True)
    else:
        os.makedirs(os.path.dirname(target), exist_ok=True)
    return Path(target) if isinstance(value, os.PathLike) else target


_SHARED_STATE_DICTS = (
    "_PENDING_PUBLISH", "_PUBLISHING", "_BATCH_STATS",
    "_CONVERT_STATE", "_CONVERT_CURRENT", "_CONVERT_ETA",
)


@pytest.fixture(autouse=True)
def _reset_shared_state():
    """core.shared keeps process-wide mutable state (deferred publish specs,
    batch stats, conversion progress). A test that seeds a held spec and
    finishes before the publish reaper fires used to leak it into later
    tests, where the reaper could publish it mid-test — order-dependent
    flakes. Start and end every test with that state empty."""
    for name in _SHARED_STATE_DICTS:
        getattr(core.shared, name).clear()
    yield
    for name in _SHARED_STATE_DICTS:
        getattr(core.shared, name).clear()


@pytest.fixture(autouse=True)
def _reset_rate_pace():
    """Tests share core.shared's process-wide rate budget — start each one
    from a clean slot so pacing math never leaks between tests."""
    core.shared._pace_next = 0.0
    yield
    core.shared._pace_next = 0.0


@pytest.fixture(scope="session", autouse=True)
def _isolate_data_files():
    """Redirect every database/* file constant (core + workers) and
    SettingsManager's .env writer to a session temp dir.

    Several tests drive the real DatabaseManager/shared caches and Flask
    routes; unisolated they write junk rows into the app's live
    history/gallery — and the atexit flushes, which run AFTER per-test
    patches have been restored, dump their seeded caches over the real
    files at every pytest exit. Deliberately never un-patched: the pytest
    process dies right after teardown and the atexit handlers must still
    point at the temp dir."""
    import core
    import workers

    tmp = tempfile.mkdtemp(prefix="rems_dl_test_")
    for pkg in (core, workers):
        for info in pkgutil.walk_packages(pkg.__path__, prefix=f"{pkg.__name__}."):
            try:
                mod = importlib.import_module(info.name)
            except (ImportError, ModuleNotFoundError):
                continue
            for name, value in list(vars(mod).items()):
                if _is_data_path(name, value):
                    setattr(mod, name,
                            _redirect_target(tmp, info.name, name, value))
                elif (isinstance(value, type)
                        and getattr(value, "__module__", None) == info.name):
                    # Class-level path constants captured the real tree too.
                    for cname, cvalue in list(vars(value).items()):
                        if _is_data_path(cname, cvalue):
                            setattr(value, cname, _redirect_target(
                                tmp, f"{info.name}.{name}", cname, cvalue))

    from core import database
    database.SettingsManager._env_path = lambda self: os.path.join(tmp, ".env")

    # A store singleton built while collecting tests captured the REAL paths
    # in its constructor, so the redirect above never reached it and every
    # test that touched a store wrote into the app's live data. Drop it so
    # the first use rebuilds against the temp dir.
    from core import dedup_store, gallery_store
    for mod, attr in ((gallery_store, "_store"), (dedup_store, "_store_instance")):
        s = getattr(mod, attr, None)
        if s is not None:
            try:
                s.close()
            except Exception:
                pass
            setattr(mod, attr, None)
    yield tmp


@pytest.fixture
def bypass_access_guard(monkeypatch):
    """Opt-in bypass for legacy route tests that target Flask handlers.

    Security tests deliberately do not request this fixture, so the WSGI
    boundary remains covered by the real AccessGuard implementation.
    """
    from core.web_security import AccessGuard

    def _permissive(ga, environ, start_response):
        return ga.application(environ, start_response)

    monkeypatch.setattr(AccessGuard, "__call__", _permissive)
    yield
