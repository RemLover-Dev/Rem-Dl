import hashlib
import importlib.util
import json
import logging
import os
import re
import shutil
from typing import Any

from core.database import DATABASE_DIR, DatabaseManager, _app_base_dir

logger = logging.getLogger("RemsDl.Extensions")

def _log_safe(value):
    # collapse control chars so user text cannot forge log lines
    return " ".join(str(value).replace("\r", " ").replace("\n", " ").split()) or "''"

EXTENSIONS_DIR = os.path.join(_app_base_dir(), "extensions")
EXTENSIONS_CONFIG_FILE = os.path.join(DATABASE_DIR, "extensions.json")
INTEGRITY_FILE = ".rems-integrity.json"


def extension_fingerprint(folder):
    """{relpath: sha256} over the extension's code files (.py + manifest).
    Recorded at install time; verified before exec so a tampered install
    cannot silently become different code on the next start."""
    # bare startswith+sep is CodeQL's containment barrier: refuse to walk
    # anything outside the extensions dir before any path is built from it
    folder = os.path.realpath(folder)
    if not folder.startswith(os.path.realpath(EXTENSIONS_DIR) + os.sep):
        return {}
    out = {}
    for parent, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d != "__pycache__" and not os.path.islink(os.path.join(parent, d))]
        for name in files:
            if not (name.endswith(".py") or name == "manifest.json"):
                continue
            full = os.path.join(parent, name)
            rel = os.path.relpath(full, folder)
            h = hashlib.sha256()
            try:
                with open(full, "rb") as stream:
                    # pylint: disable-next=cell-var-from-loop  # lambda consumed by iter() in this same with-block
                    for chunk in iter(lambda: stream.read(1 << 20), b""):
                        h.update(chunk)
            except OSError:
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
        os.makedirs(EXTENSIONS_DIR, exist_ok=True)

    def _load_config(self) -> dict[str, Any]:
        data = DatabaseManager.load_json(EXTENSIONS_CONFIG_FILE)
        if not isinstance(data, dict):
            data = {}
        data.setdefault("extensions", {})
        return data

    def _save_config(self, data: dict[str, Any]) -> None:
        DatabaseManager.save_json(EXTENSIONS_CONFIG_FILE, data)

    def is_enabled(self, ext_id: str) -> bool:
        cfg = self._load_config()
        ext_cfg = cfg.get("extensions", {}).get(ext_id, {})
        # default to True if installed and not explicitly disabled
        return ext_cfg.get("enabled", True)

    def set_enabled(self, ext_id: str, enabled: bool) -> None:
        cfg = self._load_config()
        ext_cfg = cfg.setdefault("extensions", {}).setdefault(ext_id, {})
        ext_cfg["enabled"] = bool(enabled)
        self._save_config(cfg)

    def discover_installed(self) -> list[dict[str, Any]]:
        """Scan extensions directory and load manifest.json from each subfolder."""
        installed = []
        if not os.path.exists(EXTENSIONS_DIR):
            return installed

        for entry in os.listdir(EXTENSIONS_DIR):
            entry_path = os.path.join(EXTENSIONS_DIR, entry)
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", entry) or os.path.islink(entry_path) or not os.path.isdir(entry_path):
                continue

            manifest_path = os.path.join(entry_path, "manifest.json")
            if not os.path.exists(manifest_path):
                continue

            try:
                with open(manifest_path, "r", encoding="utf-8") as f:
                    manifest = json.load(f)
                if not isinstance(manifest, dict) or "id" not in manifest:
                    continue

                ext_id = manifest["id"]
                if ext_id != entry or os.path.islink(manifest_path):
                    continue
                manifest["installed"] = True
                manifest["enabled"] = self.is_enabled(ext_id)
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
                cat_item["version"] = inst.get("version", "1.0.0")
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
                    "name": inst.get("name", ext_id),
                    "author": inst.get("author", "Local"),
                    "repository": inst.get("repository", ""),
                    "description": inst.get("description", ""),
                    "icon": inst.get("icon", "puzzle"),
                    "homepage": inst.get("homepage", ""),
                    "installed": True,
                    "version": inst.get("version", "1.0.0"),
                    "enabled": inst.get("enabled", True),
                    "is_active": inst.get("is_active", False),
                    "manifest": inst
                })

        return catalog

    def load_extension(self, ext_id: str) -> bool:
        """Dynamically load and initialize an extension by ID."""
        if ext_id in self.active_plugins:
            return True

        installed = {item["id"]: item for item in self.discover_installed()}
        if ext_id not in installed:
            logger.warning(f"Extension '{_log_safe(ext_id)}' not found in installed extensions.")
            return False

        manifest = installed[ext_id]
        entry_point = manifest.get("entry_point", "plugin.py")
        if not isinstance(entry_point, str):
            return False
        folder = os.path.realpath(manifest["folder"])
        plugin_file = os.path.realpath(os.path.join(folder, entry_point))
        if not plugin_file.startswith(folder + os.sep):
            logger.error("Extension entry point escapes its directory")
            return False

        if not os.path.exists(plugin_file):
            logger.error(f"Extension '{_log_safe(ext_id)}' entry point missing: {_log_safe(plugin_file)}")
            return False

        sidecar = os.path.join(folder, INTEGRITY_FILE)
        if os.path.isfile(sidecar):
            try:
                with open(sidecar, encoding="utf-8") as stream:
                    recorded = json.load(stream)
            except Exception:
                recorded = None
            if not isinstance(recorded, dict) or recorded != extension_fingerprint(folder):
                logger.error(f"Extension '{_log_safe(ext_id)}' failed integrity verification — refusing to load")
                return False

        try:
            module_name = f"rems_ext_{ext_id.replace('-', '_')}"
            spec = importlib.util.spec_from_file_location(module_name, plugin_file)
            if spec is None or spec.loader is None:
                logger.error(f"Cannot create spec for extension '{_log_safe(ext_id)}' from {_log_safe(plugin_file)}")
                return False

            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

            context = {
                "extension_id": ext_id,
                "manifest": manifest,
                "extension_dir": manifest["folder"],
                "database_dir": DATABASE_DIR,
                "logger": logging.getLogger(f"RemsDl.Ext.{ext_id}"),
            }

            plugin_instance = None
            if hasattr(module, "setup"):
                plugin_instance = module.setup(self.app, self.socketio, context)
            elif hasattr(module, "Plugin"):
                plugin_instance = module.Plugin(self.app, self.socketio, context)
                if hasattr(plugin_instance, "setup"):
                    plugin_instance.setup()

            self.plugin_modules[ext_id] = module
            self.active_plugins[ext_id] = plugin_instance or module
            logger.info(f"Extension '{_log_safe(ext_id)}' loaded successfully.")
            return True
        except Exception:
            logger.exception(f"Failed to load extension '{_log_safe(ext_id)}'")
            return False

    def unload_extension(self, ext_id: str) -> bool:
        """Call teardown on plugin instance and remove from active plugins."""
        if ext_id not in self.active_plugins:
            return True

        plugin = self.active_plugins[ext_id]
        try:
            if hasattr(plugin, "teardown"):
                plugin.teardown()
            elif hasattr(plugin, "cleanup"):
                plugin.cleanup()
            module = self.plugin_modules.get(ext_id)
            if module and hasattr(module, "teardown"):
                module.teardown()
        except Exception:
            logger.error(f"Error during extension '{_log_safe(ext_id)}' teardown")

        self.active_plugins.pop(ext_id, None)
        self.plugin_modules.pop(ext_id, None)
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
        self.set_enabled(ext_id, True)
        return self.load_extension(ext_id)

    def disable_extension(self, ext_id: str) -> bool:
        self.set_enabled(ext_id, False)
        return self.unload_extension(ext_id)

    def uninstall_extension(self, ext_id: str) -> bool:
        self.unload_extension(ext_id)
        self.set_enabled(ext_id, False)

        installed = {item["id"]: item for item in self.discover_installed()}
        if ext_id in installed:
            folder = installed[ext_id]["folder"]
            try:
                shutil.rmtree(folder)
                logger.info(f"Extension '{_log_safe(ext_id)}' folder removed: {_log_safe(folder)}")
                return True
            except Exception:
                logger.error(f"Failed to remove extension '{_log_safe(ext_id)}' folder")
                return False
        return True

    def get_ui_contributions(self) -> dict[str, Any]:
        """Collect dynamic navigation tabs, header badges, and UI fragments from active extensions."""
        nav_tabs = []
        panels = []
        for ext_id, manifest in {item["id"]: item for item in self.discover_installed()}.items():
            if ext_id not in self.active_plugins:
                continue

            nav_tab = manifest.get("nav_tab")
            if nav_tab and isinstance(nav_tab, dict):
                nav_tabs.append({
                    "extension_id": ext_id,
                    "id": nav_tab.get("id"),
                    "label": nav_tab.get("label", ext_id),
                    "icon_svg": nav_tab.get("icon_svg", ""),
                    "panel_id": nav_tab.get("panel_id", f"{nav_tab.get('id')}-panel")
                })

            panel_html = manifest.get("panel_html")
            if panel_html:
                panels.append({"extension_id": ext_id, "html": panel_html})

        return {"nav_tabs": nav_tabs, "panels": panels}


# Singleton manager instance
_extension_manager: ExtensionManager | None = None


def get_extension_manager(app=None, socketio=None) -> ExtensionManager:
    global _extension_manager
    if _extension_manager is None:
        _extension_manager = ExtensionManager(app=app, socketio=socketio)
    else:
        if app and not _extension_manager.app:
            _extension_manager.app = app
        if socketio and not _extension_manager.socketio:
            _extension_manager.socketio = socketio
    return _extension_manager
