import hashlib
import importlib.machinery
import importlib.util
import json
import logging
import math
import os
import re
import shutil
import stat
import sys
import threading
from contextlib import contextmanager
from typing import Any

from werkzeug.security import safe_join

from core.database import DATABASE_DIR, DatabaseManager, _app_base_dir, parse_bool

logger = logging.getLogger("RemsDl.Extensions")

def _log_safe(value):
    # collapse control chars so user text cannot forge log lines
    return " ".join(str(value).replace("\r", " ").replace("\n", " ").split()) or "''"

EXTENSIONS_DIR = os.path.join(_app_base_dir(), "extensions")
EXTENSIONS_CONFIG_FILE = os.path.join(DATABASE_DIR, "extensions.json")
INTEGRITY_FILE = ".rems-integrity.json"
# Manifests are small JSON; anything bigger is corrupt or hostile and
# must not be slurped on every discovery scan. The sidecar gets a
# larger cap: 10,000 fingerprinted files legitimately exceed 1 MiB.
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_SIDECAR_BYTES = 16 * 1024 * 1024


def _as_bool(value, default):
    """Strict bool coercion for config values.

    The config file is hand-editable JSON: the string "false" is truthy
    in Python, so a plain bool() would turn `allow_unverified: "false"`
    into a quarantine lift and `enabled: "false"` into enabled.
    Numeric 0/1 count too (parse_bool alone would use the default)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value) if math.isfinite(value) else default
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("disabled", "disable", "inactive"):
            return False
        if lowered in ("enabled", "enable", "active"):
            return True
    return parse_bool(value, default)


def _str_or(value, default):
    """Manifest/API fields are untrusted JSON: strings pass, rest default."""
    return value if isinstance(value, str) else default


_EXT_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,100}")


def _is_link(path):
    """Symlink or Windows junction (islink is False for junctions,
    yet they redirect outside the extension folder just the same).
    Paths outside the extensions root, home, and temp dir are
    treated as links (refused) without touching the filesystem."""
    import tempfile
    # Canonicalize the parent only (Windows 8.3 short names in temp
    # paths otherwise defeat root matching); realpath on the full
    # path would resolve the very symlink/junction being detected.
    _abs = os.path.abspath(path)
    norm = os.path.join(os.path.realpath(os.path.dirname(_abs)),
                        os.path.basename(_abs))
    roots = (os.path.realpath(EXTENSIONS_DIR),
             os.path.realpath(os.path.expanduser("~")),
             os.path.realpath(tempfile.gettempdir()))
    # safe_join is the containment sanitizer CodeQL recognises:
    # rebuild the path from the matched root + relative part and
    # require it to round-trip to the same lexical path.
    joined = None
    for root in roots:
        if os.path.normcase(norm) == os.path.normcase(root) or \
                os.path.normcase(norm).startswith(
                    os.path.normcase(root) + os.sep):
            rel = os.path.relpath(norm, root)
            candidate = safe_join(root, *rel.split(os.sep))
            if candidate is not None:
                joined = candidate
                break
    if joined is None:
        logger.debug("_is_link: %s outside allowed roots",
                     _log_safe(norm).replace("\r", "_").replace("\n", "_"))
        return True
    if os.path.islink(joined):
        return True
    isjunction = getattr(os.path, "isjunction", None)
    return bool(isjunction and isjunction(joined))


def remove_tree(folder):
    """rmtree that never follows symlinks/junctions into their targets:
    link entries are unlinked first, then the real tree is removed.
    Only ever called on trees inside the extensions root; enforce it
    here so a tainted folder can never rmtree outside it."""
    root = os.path.realpath(EXTENSIONS_DIR)
    folder = os.path.realpath(folder)
    if not folder.startswith(root + os.sep):
        raise ValueError("remove_tree target escapes extensions directory")
    for parent, dirs, _files in os.walk(folder):
        for d in list(dirs):
            full = os.path.join(parent, d)
            if _is_link(full):
                dirs.remove(d)
                try:
                    os.rmdir(full)  # junction
                except OSError:
                    os.unlink(full)  # symlink
    def _on_rm_error(func, path, _exc_info):
        os.chmod(path, stat.S_IRWXU)
        func(path)
    shutil.rmtree(folder, onerror=_on_rm_error)


class _SourceOnlyLoader(importlib.machinery.SourceFileLoader):
    """Compile the entry point from source, never from __pycache__.

    The fingerprint deliberately excludes __pycache__ (Python rewrites
    it on import), so a planted .pyc whose header mtime/size match
    plugin.py would otherwise execute unverified bytecode while the
    integrity status still reads 'ok'."""

    def get_code(self, fullname):
        source = self.get_data(self.path)
        return compile(source, self.path, "exec", dont_inherit=True)


def extension_fingerprint(folder):
    """{relpath: sha256} over every file in the extension except the
    integrity sidecar itself and __pycache__.

    Recorded at install time; verified before exec so a tampered install
    cannot silently become different code on the next start. Covering all
    files (not just .py) means .pyc/.so/.pyd/JS/data tampering is caught
    too — a native module beside plugin.py is just as executable."""
    # bare startswith+sep is CodeQL's containment barrier: refuse to walk
    # anything outside the extensions dir before any path is built from it
    folder = os.path.realpath(folder)
    if not folder.startswith(os.path.realpath(EXTENSIONS_DIR) + os.sep):
        return {}
    out = {}
    for parent, dirs, files in os.walk(folder):
        kept = []
        for d in dirs:
            if _is_link(os.path.join(parent, d)):
                # A symlinked dir added after install must change the
                # fingerprint, not silently extend the extension.
                out[os.path.relpath(os.path.join(parent, d), folder)] = "symlink"
                continue
            if d == "__pycache__":
                continue
            kept.append(d)
        dirs[:] = kept
        for name in files:
            full = os.path.join(parent, name)
            rel = os.path.relpath(full, folder)
            if rel == INTEGRITY_FILE:
                continue
            try:
                mode = os.lstat(full).st_mode
            except OSError:
                out[rel] = "unreadable"
                continue
            if stat.S_ISLNK(mode):
                out[rel] = "symlink"
                continue
            if not stat.S_ISREG(mode):
                # FIFO/device/socket: opening it could block forever,
                # and it is never part of a legitimate install.
                out[rel] = "not-regular"
                continue
            h = hashlib.sha256()
            try:
                with open(full, "rb") as stream:
                    # pylint: disable-next=cell-var-from-loop  # lambda consumed by iter() in this same with-block
                    for chunk in iter(lambda: stream.read(1 << 20), b""):
                        h.update(chunk)
            except OSError:
                # An unreadable file must not silently drop out of the
                # fingerprint: record a sentinel so verification fails
                # closed instead of matching a fingerprint without it.
                out[rel] = "unreadable"
                continue
            out[rel] = h.hexdigest()
    return out

# Official catalog of discoverable extensions
OFFICIAL_CATALOG = [
    {
        "id": "rems-watcher",
        "name": "Rems Watcher",
        "author": "RemLover-Dev",
        "repository": "RemLover-Dev/Re-Watch",
        "description": "24/7 background tag monitoring, Pixiv follow tracking, unread counters, and instant notifications.",
        "icon": "bell",
        "homepage": "https://github.com/RemLover-Dev/Re-Watch",
        "recommended": True
    }
]


class ExtensionManager:
    """Manages discovery, lifecycle, loading, and persistence of Rems Dl extensions."""

    def __init__(self, app=None, socketio=None):
        self.app = app
        self.socketio = socketio
        self.active_plugins: dict[str, Any] = {}
        self.plugin_modules: dict[str, Any] = {}
        # Manifest snapshot taken at load time: UI contributions are
        # served from this, not re-read from disk, so tampering with
        # manifest.json after load cannot inject panel HTML/nav tabs
        # into the UI without a reload (which integrity would refuse).
        self._loaded_manifests: dict[str, dict[str, Any]] = {}
        # Serializes load/unload/enable/disable/uninstall so concurrent
        # lifecycle calls cannot double-run setup() or race teardown.
        self._lock = threading.RLock()
        # folder -> (stat signature, integrity status) for catalog
        # display; load/enable always re-verify with a full fingerprint
        self._integrity_cache: dict[str, tuple] = {}
        # ext_id -> uninstall count. An install that started before
        # an uninstall must not resurrect (and auto-enable) the
        # extension when its staging finishes afterwards: the
        # installer snapshots this at entry and aborts the swap if
        # it moved. A reinstall started after the uninstall sees
        # the new count and proceeds.
        self._uninstall_rev: dict[str, int] = {}
        os.makedirs(EXTENSIONS_DIR, exist_ok=True)

    def uninstall_rev(self, ext_id: str) -> int:
        with self._lock:
            return self._uninstall_rev.get(
                self._canonical_id(ext_id), 0)

    @staticmethod
    def _canonical_id(ext_id):
        """Resolve a case-variant id to the installed folder's exact
        name, so "REMS-WATCHER" cannot split identity from
        "rems-watcher" on case-insensitive filesystems."""
        if not isinstance(ext_id, str) or not _EXT_ID_RE.fullmatch(ext_id):
            return ext_id
        try:
            entries = os.listdir(EXTENSIONS_DIR)
        except OSError:
            return ext_id
        if ext_id in entries:
            return ext_id
        for entry in entries:
            if entry.casefold() == ext_id.casefold() and _EXT_ID_RE.fullmatch(entry):
                return entry
        return ext_id

    @contextmanager
    def locked(self):
        """Hold the lifecycle lock across a multi-step operation
        (the installer's folder swap) so uninstall/enable cannot
        interleave with it."""
        with self._lock:
            yield

    def _load_config(self) -> dict[str, Any]:
        data = DatabaseManager.load_json(EXTENSIONS_CONFIG_FILE)
        if not isinstance(data, dict):
            data = {}
        if not isinstance(data.get("extensions"), dict):
            data["extensions"] = {}
        return data

    def _save_config(self, data: dict[str, Any]) -> None:
        DatabaseManager.save_json(EXTENSIONS_CONFIG_FILE, data)

    def _config_entry(self, ext_id: str) -> dict[str, Any]:
        cfg = self._load_config()
        entry = cfg.get("extensions", {}).get(ext_id, {})
        return entry if isinstance(entry, dict) else {}

    def is_enabled(self, ext_id: str) -> bool:
        # Default True only for verified installs; discover_installed()
        # ANDs this with integrity status, so a sidecar-less (manually
        # copied / unverified) folder is quarantined disabled by default.
        return _as_bool(self._config_entry(ext_id).get("enabled", True), True)

    def _allow_unverified(self, ext_id: str) -> bool:
        """Explicit opt-in to run an extension with no integrity sidecar.

        Set when the user explicitly enables such an extension, or via
        REM_DL_ALLOW_UNVERIFIED_EXTENSIONS=1 for local development.
        Never overrides an integrity *mismatch* (tampered install)."""
        if parse_bool(os.environ.get("REM_DL_ALLOW_UNVERIFIED_EXTENSIONS"), False):
            return True
        return _as_bool(self._config_entry(ext_id).get("allow_unverified"), False)

    @staticmethod
    def _integrity_status(folder: str) -> str:
        """'ok' | 'missing' | 'mismatch' for an installed extension folder."""
        sidecar = os.path.join(folder, INTEGRITY_FILE)
        if not os.path.isfile(sidecar):
            return "missing"
        try:
            if os.path.getsize(sidecar) > MAX_SIDECAR_BYTES:
                return "mismatch"
            with open(sidecar, encoding="utf-8") as stream:
                recorded = json.load(stream)
        except Exception:
            return "mismatch"
        # An empty record verifies nothing: a real install always
        # fingerprints at least manifest.json + the entry point, and
        # extension_fingerprint() returns {} for folders outside the
        # extensions dir, so {} == {} must fail closed, not pass.
        if not isinstance(recorded, dict) or not recorded or \
                recorded != extension_fingerprint(folder):
            return "mismatch"
        return "ok"

    @staticmethod
    def _stat_signature(folder: str):
        """(relpath, size, mtime_ns, kind) for every entry, no content
        reads — cheap change detector for the display cache below."""
        sig = []
        for parent, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in dirs + files:
                full = os.path.join(parent, name)
                try:
                    st = os.lstat(full)
                except OSError:
                    sig.append((os.path.relpath(full, folder), -1, -1, "?"))
                    continue
                kind = "l" if stat.S_ISLNK(st.st_mode) else \
                    "d" if stat.S_ISDIR(st.st_mode) else "f"
                sig.append((os.path.relpath(full, folder),
                            st.st_size, st.st_mtime_ns, kind))
        return tuple(sorted(sig))

    def _integrity_status_cached(self, folder: str) -> str:
        """Catalog-display integrity: hashing every file of every
        extension on each GET /api/extensions was the cost; reuse the
        verdict while no file's size/mtime changed. This never gates
        execution — load_extension re-verifies with a full fingerprint,
        so a same-size/same-mtime tamper is still refused there."""
        folder = os.path.realpath(folder)
        try:
            sig = self._stat_signature(folder)
        except OSError:
            return self._integrity_status(folder)
        hit = self._integrity_cache.get(folder)
        if hit is not None and hit[0] == sig:
            return hit[1]
        status = self._integrity_status(folder)
        self._integrity_cache[folder] = (sig, status)
        return status

    @staticmethod
    def _entry_for_write(cfg: dict[str, Any], ext_id: str) -> dict[str, Any]:
        entry = cfg["extensions"].get(ext_id)
        if not isinstance(entry, dict):
            entry = {}
            cfg["extensions"][ext_id] = entry
        return entry

    def set_enabled(self, ext_id: str, enabled: bool) -> None:
        cfg = self._load_config()
        self._entry_for_write(cfg, ext_id)["enabled"] = bool(enabled)
        self._save_config(cfg)

    def clear_allow_unverified(self, ext_id: str) -> None:
        """Drop a stale quarantine opt-in (e.g. after a verified
        reinstall, the old manual-copy opt-in must not linger)."""
        cfg = self._load_config()
        entry = cfg["extensions"].get(ext_id)
        if isinstance(entry, dict) and "allow_unverified" in entry:
            del entry["allow_unverified"]
            self._save_config(cfg)

    def discover_installed(self) -> list[dict[str, Any]]:
        """Scan extensions directory and load manifest.json from each subfolder."""
        installed = []
        if not os.path.exists(EXTENSIONS_DIR):
            return installed

        # One config read for the whole scan (was two per extension).
        cfg_entries = self._load_config()["extensions"]
        env_opt_in = parse_bool(
            os.environ.get("REM_DL_ALLOW_UNVERIFIED_EXTENSIONS"), False)

        for entry in sorted(os.listdir(EXTENSIONS_DIR)):
            entry_path = os.path.join(EXTENSIONS_DIR, entry)
            if not _EXT_ID_RE.fullmatch(entry) or _is_link(entry_path) or not os.path.isdir(entry_path):
                continue

            manifest_path = os.path.join(entry_path, "manifest.json")
            if not os.path.isfile(manifest_path) or _is_link(manifest_path):
                continue

            try:
                if os.path.getsize(manifest_path) > MAX_MANIFEST_BYTES:
                    logger.error(f"Extension manifest too large: {_log_safe(manifest_path)}")
                    continue
                with open(manifest_path, "r", encoding="utf-8") as f:
                    manifest = json.load(f)
                if not isinstance(manifest, dict) or "id" not in manifest:
                    continue

                ext_id = manifest["id"]
                if ext_id != entry:
                    continue
                cfg_entry = cfg_entries.get(ext_id)
                if not isinstance(cfg_entry, dict):
                    cfg_entry = {}
                manifest["installed"] = True
                integrity = self._integrity_status_cached(entry_path)
                manifest["integrity"] = integrity
                manifest["verified"] = integrity == "ok"
                # Quarantine: unverified (sidecar-less) extensions are
                # disabled unless explicitly opted in; a mismatched
                # (tampered) install is never enabled.
                allow_unverified = env_opt_in or _as_bool(
                    cfg_entry.get("allow_unverified"), False)
                manifest["quarantined"] = integrity == "mismatch" or (
                    integrity == "missing" and not allow_unverified)
                manifest["enabled"] = _as_bool(
                    cfg_entry.get("enabled", True), True) and not manifest["quarantined"]
                manifest["is_active"] = ext_id in self.active_plugins
                manifest["folder"] = entry_path
                installed.append(manifest)
            except Exception as e:
                logger.error(f"Error reading extension manifest at {_log_safe(manifest_path)}: {_log_safe(e)}")

        return installed

    def get_catalog(self) -> list[dict[str, Any]]:
        """Combine official catalog with local installation status."""
        installed_map = {item["id"]: item for item in self.discover_installed()}
        catalog = []

        for item in OFFICIAL_CATALOG:
            cat_item = dict(item)
            ext_id = cat_item["id"]
            if ext_id in installed_map:
                inst = installed_map[ext_id]
                cat_item["installed"] = True
                cat_item["version"] = _str_or(inst.get("version"), "1.0.0")
                cat_item["enabled"] = inst.get("enabled", True)
                cat_item["is_active"] = inst.get("is_active", False)
                cat_item["manifest"] = inst
            else:
                cat_item["installed"] = False
                cat_item["version"] = None
                cat_item["enabled"] = False
                cat_item["is_active"] = False
            catalog.append(cat_item)

        # Also add any installed extension that is not in the official catalog
        for ext_id, inst in installed_map.items():
            if not any(c["id"] == ext_id for c in catalog):
                catalog.append({
                    "id": ext_id,
                    "name": _str_or(inst.get("name"), ext_id),
                    "author": _str_or(inst.get("author"), "Local"),
                    "repository": _str_or(inst.get("repository"), ""),
                    "description": _str_or(inst.get("description"), ""),
                    "icon": _str_or(inst.get("icon"), "puzzle"),
                    "homepage": _str_or(inst.get("homepage"), ""),
                    "installed": True,
                    "version": _str_or(inst.get("version"), "1.0.0"),
                    "enabled": inst.get("enabled", True),
                    "is_active": inst.get("is_active", False),
                    "manifest": inst
                })

        return catalog

    @staticmethod
    def _teardown_objects(*objects) -> None:
        """Best-effort teardown/cleanup, once per distinct object.

        When setup() returns None the module itself is the active
        plugin, so instance and module are the same object and its
        teardown must not run twice."""
        seen = set()
        for obj in objects:
            if obj is None or id(obj) in seen:
                continue
            seen.add(id(obj))
            for hook in ("teardown", "cleanup"):
                try:
                    fn = getattr(obj, hook, None)
                except Exception:
                    logger.exception("Extension teardown hook failed")
                    break
                if callable(fn):
                    try:
                        fn()
                    except Exception:
                        logger.exception("Extension teardown hook failed")
                    break

    def load_extension(self, ext_id: str) -> bool:
        """Dynamically load and initialize an extension by ID."""
        with self._lock:
            return self._load_extension_locked(ext_id)

    def _load_extension_locked(self, ext_id: str) -> bool:
        ext_id = self._canonical_id(ext_id)
        if ext_id in self.active_plugins:
            return True

        installed = {item["id"]: item for item in self.discover_installed()}
        if ext_id not in installed:
            logger.warning(f"Extension '{_log_safe(ext_id)}' not found in installed extensions.")
            return False

        manifest = installed[ext_id]
        entry_point = manifest.get("entry_point", "plugin.py")
        if not isinstance(entry_point, str) or not entry_point.lower().endswith(".py"):
            # Only plain Python entry points: a .pyc/.so/.pyd entry would
            # execute code the fingerprint/review never saw as source.
            logger.error(f"Extension '{_log_safe(ext_id)}' entry point must be a .py file")
            return False
        folder = os.path.realpath(manifest["folder"])
        plugin_file = os.path.realpath(os.path.join(folder, entry_point))
        if not plugin_file.startswith(folder + os.sep):
            logger.error("Extension entry point escapes its directory")
            return False

        if "__pycache__" in os.path.relpath(plugin_file, folder).split(os.sep):
            # Excluded from the fingerprint and purged below: an entry
            # point there could never be verified.
            logger.error("Extension entry point must not live in __pycache__")
            return False
        if not os.path.exists(plugin_file):
            logger.error(f"Extension '{_log_safe(ext_id)}' entry point missing: {_log_safe(plugin_file)}")
            return False

        integrity = self._integrity_status(folder)
        if integrity == "mismatch":
            logger.error(f"Extension '{_log_safe(ext_id)}' failed integrity verification — refusing to load")
            return False
        if integrity == "missing" and not self._allow_unverified(ext_id):
            # Quarantine: a manually copied folder with no install-time
            # fingerprint must not auto-execute. Explicit enable (or the
            # dev env opt-in) is required first.
            logger.error(f"Extension '{_log_safe(ext_id)}' has no integrity record — quarantined, refusing to load")
            return False

        # Drop planted bytecode caches: the fingerprint excludes
        # __pycache__, so nothing in there is verified. The entry
        # point additionally compiles from source (see
        # _SourceOnlyLoader); this purge covers sibling modules the
        # plugin imports during setup.
        for parent, dirs, _files in os.walk(folder):
            if "__pycache__" in dirs:
                dirs.remove("__pycache__")
                cache_dir = os.path.join(parent, "__pycache__")
                try:
                    if _is_link(cache_dir):
                        try:
                            os.rmdir(cache_dir)
                        except OSError:
                            os.unlink(cache_dir)
                    else:
                        remove_tree(cache_dir)
                except OSError:
                    pass
                if os.path.lexists(cache_dir):
                    # Unverified bytecode we cannot remove (read-only
                    # .pyc, locked files) must not get a chance to run.
                    logger.error(
                        f"Extension '{_log_safe(ext_id)}' __pycache__ "
                        "could not be purged — refusing to load")
                    return False

        module_name = None
        try:
            # Unique per extension id ("a-b" vs "a_b" must not share a
            # sys.modules slot); registered before exec so dataclasses
            # and typing.get_type_hints inside the plugin work.
            suffix = hashlib.sha256(ext_id.encode("utf-8")).hexdigest()[:8]
            module_name = f"rems_ext_{re.sub(r'[^0-9A-Za-z_]', '_', ext_id)}_{suffix}"
            loader = _SourceOnlyLoader(module_name, plugin_file)
            spec = importlib.util.spec_from_loader(module_name, loader,
                                                   origin=plugin_file)

            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            sys.modules[f"rems_ext_{ext_id.replace('-', '_')}"] = module
            spec.loader.exec_module(module)

            context = {
                "extension_id": ext_id,
                "manifest": manifest,
                "extension_dir": manifest["folder"],
                "database_dir": DATABASE_DIR,
                "logger": logging.getLogger(f"RemsDl.Ext.{ext_id}"),
            }

            plugin_instance = None
            try:
                if hasattr(module, "setup"):
                    plugin_instance = module.setup(self.app, self.socketio, context)
                elif hasattr(module, "Plugin"):
                    plugin_instance = module.Plugin(self.app, self.socketio, context)
                    if hasattr(plugin_instance, "setup"):
                        plugin_instance.setup()
            except Exception:
                # Partial setup must not leak: best-effort teardown of
                # whatever was constructed before re-raising.
                self._teardown_objects(plugin_instance, module)
                raise

            self.plugin_modules[ext_id] = module
            self.active_plugins[ext_id] = plugin_instance or module
            snapshot = dict(manifest)
            if isinstance(snapshot.get("nav_tab"), dict):
                snapshot["nav_tab"] = dict(snapshot["nav_tab"])
            self._loaded_manifests[ext_id] = snapshot
            logger.info(f"Extension '{_log_safe(ext_id)}' loaded successfully.")
            return True
        except Exception:
            if module_name is not None:
                module = sys.modules.pop(module_name, None)
                alias = f"rems_ext_{ext_id.replace('-', '_')}"
                if sys.modules.get(alias) is module:
                    sys.modules.pop(alias, None)
            logger.exception(f"Failed to load extension '{_log_safe(ext_id)}'")
            return False

    def unload_extension(self, ext_id: str) -> bool:
        """Call teardown on plugin instance and remove from active plugins."""
        with self._lock:
            return self._unload_extension_locked(ext_id)

    def _unload_extension_locked(self, ext_id: str) -> bool:
        ext_id = self._canonical_id(ext_id)
        if ext_id not in self.active_plugins:
            return True

        plugin = self.active_plugins[ext_id]
        self._teardown_objects(plugin, self.plugin_modules.get(ext_id))

        self.active_plugins.pop(ext_id, None)
        self._loaded_manifests.pop(ext_id, None)
        module = self.plugin_modules.pop(ext_id, None)
        if module is not None:
            sys.modules.pop(module.__name__, None)
            alias = f"rems_ext_{ext_id.replace('-', '_')}"
            if sys.modules.get(alias) is module:
                sys.modules.pop(alias, None)
        logger.info(f"Extension '{_log_safe(ext_id)}' unloaded.")
        return True

    def load_all_enabled(self) -> dict[str, bool]:
        """Load all enabled extensions."""
        results = {}
        for ext in self.discover_installed():
            ext_id = ext["id"]
            if ext.get("enabled", True):
                results[ext_id] = self.load_extension(ext_id)
            else:
                results[ext_id] = False
        return results

    def enable_extension(self, ext_id: str) -> bool:
        """Explicit user enable. For a sidecar-less extension this is the
        opt-in that lifts quarantine (recorded as allow_unverified);
        a mismatched/tampered install is refused regardless. The
        enabled flag is persisted only after setup succeeds."""
        with self._lock:
            ext_id = self._canonical_id(ext_id)
            installed = {item["id"]: item for item in self.discover_installed()}
            if ext_id not in installed:
                return False
            # full fingerprint, not the cached display verdict: an
            # already-active extension's load_extension() returns early,
            # so this is the only re-verification on the enable path
            integrity = self._integrity_status(installed[ext_id]["folder"])
            if integrity == "mismatch":
                # Tampered while running: enabling must not bless it,
                # and the already-loaded copy comes down too.
                self.set_enabled(ext_id, False)
                self.unload_extension(ext_id)
                return False
            opted_in = False
            if integrity == "missing":
                cfg = self._load_config()
                entry = self._entry_for_write(cfg, ext_id)
                if not _as_bool(entry.get("allow_unverified"), False):
                    entry["allow_unverified"] = True
                    self._save_config(cfg)
                    opted_in = True
            if not self.load_extension(ext_id):
                if opted_in:
                    # Setup never succeeded, so the quarantine opt-in
                    # must not persist for a later auto-load.
                    cfg = self._load_config()
                    self._entry_for_write(cfg, ext_id).pop(
                        "allow_unverified", None)
                    self._save_config(cfg)
                self.set_enabled(ext_id, False)
                return False
            self.set_enabled(ext_id, True)
            return True

    def disable_extension(self, ext_id: str) -> bool:
        with self._lock:
            ext_id = self._canonical_id(ext_id)
            # Folder presence, not a full discovery scan (which
            # fingerprints every installed extension).
            folder = os.path.realpath(os.path.join(
                os.path.realpath(EXTENSIONS_DIR), ext_id)) \
                if isinstance(ext_id, str) else ""
            folder_exists = bool(_EXT_ID_RE.fullmatch(ext_id or "")) \
                and folder.startswith(
                    os.path.realpath(EXTENSIONS_DIR) + os.sep) \
                and os.path.isdir(folder)
            has_config = ext_id in self._load_config()["extensions"]
            if not folder_exists and not has_config \
                    and ext_id not in self.active_plugins:
                return False
            self.set_enabled(ext_id, False)
            return self.unload_extension(ext_id)

    def uninstall_extension(self, ext_id: str) -> bool:
        with self._lock:
            return self._uninstall_extension_locked(ext_id)

    def _uninstall_extension_locked(self, ext_id: str) -> bool:
        # ext_id arrives from the API: it must be a plain folder name
        # before it is ever joined into a path we rmtree.
        if not isinstance(ext_id, str) or not _EXT_ID_RE.fullmatch(ext_id):
            return False
        ext_id = self._canonical_id(ext_id)
        # Tombstone first: an install already staging this id aborts
        # its swap instead of resurrecting what is being removed,
        # even if the folder removal below fails.
        self._uninstall_rev[ext_id] = \
            self._uninstall_rev.get(ext_id, 0) + 1
        self.unload_extension(ext_id)

        # The folder is removed whether or not its manifest is still
        # readable; otherwise "uninstalled" code lingers on disk and
        # a repaired manifest would resurrect it enabled.
        root = os.path.realpath(EXTENSIONS_DIR)
        folder = os.path.realpath(os.path.join(root, ext_id))
        if not folder.startswith(root + os.sep) or _is_link(
                os.path.join(root, ext_id)):
            # Refuse to delete through a link, but still disarm the
            # config so a same-id copy cannot resurrect opted-in.
            self.set_enabled(ext_id, False)
            self.clear_allow_unverified(ext_id)
            return False
        if os.path.isdir(folder):
            try:
                remove_tree(folder)
            except Exception:
                logger.error(f"Failed to remove extension '{_log_safe(ext_id)}' folder")
                self.set_enabled(ext_id, False)
                self.clear_allow_unverified(ext_id)
                return False
            logger.info(f"Extension '{_log_safe(ext_id)}' folder removed: {_log_safe(folder)}")
        elif os.path.isfile(folder):
            try:
                os.remove(folder)
            except OSError:
                self.set_enabled(ext_id, False)
                self.clear_allow_unverified(ext_id)
                return False
        # Purge the config entry too: a lingering allow_unverified
        # opt-in would lift quarantine for a future same-id copy.
        cfg = self._load_config()
        if ext_id in cfg["extensions"]:
            del cfg["extensions"][ext_id]
            self._save_config(cfg)
        return True

    def get_ui_contributions(self) -> dict[str, Any]:
        """Collect dynamic navigation tabs, header badges, and UI fragments from active extensions."""
        nav_tabs = []
        panels = []
        # Snapshot from load time only (see _loaded_manifests), copied
        # under the lock so a concurrent toggle cannot mutate the
        # dict mid-iteration.
        with self._lock:
            loaded = list(self._loaded_manifests.items())
        for ext_id, manifest in loaded:
            nav_tab = manifest.get("nav_tab")
            if isinstance(nav_tab, dict) and isinstance(nav_tab.get("id"), str):
                nav_tabs.append({
                    "extension_id": ext_id,
                    "id": nav_tab["id"],
                    "label": _str_or(nav_tab.get("label"), ext_id),
                    "icon_svg": _str_or(nav_tab.get("icon_svg"), ""),
                    "panel_id": _str_or(nav_tab.get("panel_id"),
                                        f"{nav_tab['id']}-panel")
                })

            panel_html = manifest.get("panel_html")
            if isinstance(panel_html, str) and panel_html:
                panels.append({"extension_id": ext_id, "html": panel_html})

        return {"nav_tabs": nav_tabs, "panels": panels}


# Singleton manager instance
_extension_manager: ExtensionManager | None = None
_extension_manager_lock = threading.Lock()


def get_extension_manager(app=None, socketio=None) -> ExtensionManager:
    # Locked: two first callers used to build two managers, splitting
    # active_plugins and the lifecycle lock between them.
    global _extension_manager
    with _extension_manager_lock:
        if _extension_manager is None:
            _extension_manager = ExtensionManager(app=app, socketio=socketio)
        else:
            if app and not _extension_manager.app:
                _extension_manager.app = app
            if socketio and not _extension_manager.socketio:
                _extension_manager.socketio = socketio
        return _extension_manager
