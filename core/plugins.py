"""Plugin protocol: trust-by-hash, out-of-process, disabled by default.

Grows the extension quarantine (core/extensions.py) into the ImageGlass
codec-plugin model, clean-room: a plugin is a folder in plugins/ with a
plugin.json manifest. Discovery never executes anything. A plugin runs
only after an explicit trust action in the UI that pins the SHA-256 of
every file in its folder; if any file changes afterwards the plugin
auto-disables and stays unloaded until re-approved. Approval must echo
the current hash, so a changed file cannot be blessed blind.

Execution is always out-of-process with an argv list (never a shell
string), a scrubbed environment, a timeout, and capped output. Types:
codec (decode a format, per-format opt-in, priority over built-ins),
command (run with a JSON request on stdin), external-tool (holds a
localhost API token; see the external routes in Rems_Dl.py).

REMS_ALLOW_LOCAL_EXT still gates the legacy in-process extensions
(install/enable/update). For plugins, the hash-pinned trust action
supersedes it: it is the stronger, per-plugin, revocable decision, and
plugin code never runs inside this process.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import threading
import time

from core.database import DATABASE_DIR, DatabaseManager, _app_base_dir

PLUGINS_DIR = os.environ.get("REMS_PLUGINS_DIR") or os.path.join(
    _app_base_dir(), "plugins")
PLUGINS_STATE_FILE = os.path.join(DATABASE_DIR, "plugins.json")
MAX_MANIFEST_BYTES = 64 * 1024
MAX_PLUGIN_FILES = 512
MAX_PLUGIN_BYTES = 256 * 1024 * 1024
COMMAND_TIMEOUT = 10
CODEC_TIMEOUT = 30
MAX_OUTPUT_BYTES = 64 * 1024
MAX_CODEC_OUTPUT_BYTES = 256 * 1024 * 1024

PLUGIN_TYPES = ("codec", "external-tool", "command")
CAPABILITIES = ("read-state", "run-commands", "decode", "command")
MANIFEST_KEYS = {"id", "name", "version", "author", "description", "type",
                 "entry", "formats", "capabilities", "priority"}
_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_FORMAT_RE = re.compile(r"\.?[a-z0-9][a-z0-9_-]{0,15}\Z")
_VERSION_RE = re.compile(r"\d+(?:\.\d+){0,3}(?:[-+][0-9A-Za-z.-]+)?\Z")

# Host commands an external tool may ask the UI to run. Fixed allowlist,
# no arguments: a token holder can navigate, never inject arbitrary UI
# actions, paths, or script.
HOST_COMMANDS = (
    "viewer.next", "viewer.previous", "viewer.close",
    "viewer.toggle-favorite", "gallery.open", "customize.open",
    "settings.open",
)


def _is_link(path):
    if os.path.islink(path):
        return True
    isjunction = getattr(os, "isjunction", None)
    return bool(isjunction and isjunction(path))


def plugin_hash(folder, root=None):
    """SHA-256 over every file (relpath + bytes), or None if the folder
    contains anything unhashable (symlink, special file, oversize).
    __pycache__ is excluded: Python rewrites it, and entry points are
    never loaded from it."""
    folder = os.path.realpath(folder)
    root = os.path.realpath(root or PLUGINS_DIR)
    if not folder.startswith(root + os.sep):
        return None
    h = hashlib.sha256()
    count = total = 0
    for parent, dirs, files in os.walk(folder):
        kept = []
        for d in dirs:
            if _is_link(os.path.join(parent, d)):
                return None
            if d != "__pycache__":
                kept.append(d)
        dirs[:] = sorted(kept)
        for name in sorted(files):
            full = os.path.join(parent, name)
            try:
                mode = os.lstat(full).st_mode
                size = os.path.getsize(full)
            except OSError:
                return None
            if not stat.S_ISREG(mode) or _is_link(full):
                return None
            count += 1
            total += size
            if count > MAX_PLUGIN_FILES or total > MAX_PLUGIN_BYTES:
                return None
            rel = os.path.relpath(full, folder).replace(os.sep, "/")
            h.update(rel.encode("utf-8"))
            h.update(b"\0")
            try:
                with open(full, "rb") as stream:
                    for chunk in iter(lambda: stream.read(1 << 20), b""):
                        h.update(chunk)
            except OSError:
                return None
            h.update(b"\0")
    return h.hexdigest() if count else None


def validate_manifest(obj, folder_id):
    """(manifest | None, errors). Strict: unknown keys and undeclared
    capabilities/formats are errors, shown in the UI, never guessed."""
    errors = []
    if not isinstance(obj, dict):
        return None, ["plugin.json must be a JSON object"]
    for key in sorted(set(obj) - MANIFEST_KEYS):
        errors.append(f"unknown key: {key}")
    pid = obj.get("id")
    if not isinstance(pid, str) or not _ID_RE.match(pid):
        errors.append("id must be 1-64 chars of [A-Za-z0-9_-]")
    elif pid != folder_id:
        errors.append("id must match the plugin folder name")
    name = obj.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 80:
        errors.append("name must be a non-empty string (max 80 chars)")
    version = obj.get("version", "1.0.0")
    if not isinstance(version, str) or not _VERSION_RE.match(version):
        errors.append("version must look like 1.0.0")
    ptype = obj.get("type")
    if ptype not in PLUGIN_TYPES:
        errors.append(f"type must be one of {', '.join(PLUGIN_TYPES)}")
    entry = obj.get("entry", "")
    if ptype in ("codec", "command"):
        if not isinstance(entry, str) or not entry or len(entry) > 200:
            errors.append("entry is required for codec/command plugins")
    elif entry and not isinstance(entry, str):
        errors.append("entry must be a string")
    formats = obj.get("formats", [])
    if not isinstance(formats, list) or len(formats) > 32 or any(
            not isinstance(f, str) or not _FORMAT_RE.match(f.lower())
            for f in formats):
        errors.append("formats must be a list of extensions like 'jxl'")
        formats = []
    if ptype == "codec" and not formats:
        errors.append("codec plugins must declare formats")
    caps = obj.get("capabilities", [])
    if not isinstance(caps, list) or any(c not in CAPABILITIES for c in caps):
        errors.append(f"capabilities must be drawn from {', '.join(CAPABILITIES)}")
        caps = []
    priority = obj.get("priority", 0)
    if not isinstance(priority, int) or isinstance(priority, bool) \
            or not -100 <= priority <= 100:
        errors.append("priority must be an integer in [-100, 100]")
        priority = 0
    for field, cap in (("author", 80), ("description", 240)):
        if not isinstance(obj.get(field, ""), str) \
                or len(obj.get(field, "")) > cap:
            errors.append(f"{field} must be a string (max {cap} chars)")
    if errors:
        return None, errors
    return {
        "id": pid, "name": name.strip(), "version": version,
        "author": obj.get("author", "").strip(),
        "description": obj.get("description", "").strip(),
        "type": ptype, "entry": entry,
        "formats": sorted({f.lower().lstrip(".") for f in formats}),
        "capabilities": sorted(set(caps)), "priority": priority,
    }, []


class PluginManager:
    """Discovery + trust state + out-of-process execution + external API
    state (published photo/list/selection, navigation events, host
    command queue). State persists in database/plugins.json; tokens are
    stored only as SHA-256 hashes and shown once when issued."""

    def __init__(self, plugins_dir=None, state_file=None):
        self.plugins_dir = plugins_dir or PLUGINS_DIR
        self.state_file = state_file or PLUGINS_STATE_FILE
        self._lock = threading.RLock()
        self._published = {"current": None, "list": [], "selection": [],
                           "seq": 0, "updated_at": None}
        self._events = []
        self._commands = []
        self._command_seq = 0
        os.makedirs(self.plugins_dir, exist_ok=True)

    # -- persisted trust state -------------------------------------------
    def _load_state(self):
        data = DatabaseManager.load_json(self.state_file)
        if not isinstance(data, dict) or not isinstance(
                data.get("plugins"), dict):
            return {"plugins": {}}
        return data

    def _save_state(self, data):
        DatabaseManager.save_json(self.state_file, data)

    def _entry(self, state, pid):
        entry = state["plugins"].get(pid)
        return entry if isinstance(entry, dict) else {}

    # -- discovery --------------------------------------------------------
    def discover(self):
        """All plugins with manifest, current hash, and trust state.
        Never executes plugin code."""
        state = self._load_state()
        out = []
        try:
            names = sorted(os.listdir(self.plugins_dir))
        except OSError:
            return out
        for name in names:
            folder = os.path.join(self.plugins_dir, name)
            if not _ID_RE.match(name) or _is_link(folder) \
                    or not os.path.isdir(folder):
                continue
            manifest_path = os.path.join(folder, "plugin.json")
            errors, manifest = [], None
            if not os.path.isfile(manifest_path) or _is_link(manifest_path):
                errors = ["plugin.json missing"]
            elif os.path.getsize(manifest_path) > MAX_MANIFEST_BYTES:
                errors = ["plugin.json too large"]
            else:
                try:
                    with open(manifest_path, encoding="utf-8") as stream:
                        manifest, errors = validate_manifest(
                            json.load(stream), name)
                except Exception:
                    errors = ["plugin.json is not valid JSON"]
            entry = self._entry(state, name)
            current_hash = plugin_hash(folder, self.plugins_dir) if manifest else None
            approved_hash = entry.get("approved_hash")
            if manifest is None:
                trust = "invalid"
            elif current_hash is None:
                trust = "unhashable"
            elif not approved_hash:
                trust = "untrusted"
            elif approved_hash != current_hash:
                trust = "changed"
            else:
                trust = "trusted"
            enabled = bool(entry.get("enabled")) and trust == "trusted"
            out.append({
                "id": name,
                "manifest": manifest,
                "errors": errors,
                "hash": current_hash,
                "approved_hash": approved_hash,
                "trust": trust,
                "enabled": enabled,
                "formats_optin": [f for f in entry.get("formats_optin", [])
                                  if isinstance(f, str)],
                "has_token": bool(entry.get("token_hash")),
                "folder": folder,
            })
        return out

    def _find(self, pid):
        for plugin in self.discover():
            if plugin["id"] == pid:
                return plugin
        return None

    def public_list(self):
        return [{k: v for k, v in p.items() if k != "folder"}
                for p in self.discover()]

    # -- trust actions ----------------------------------------------------
    def approve(self, pid, expected_hash):
        """Pin the current hash. The caller must echo the hash the UI
        displayed; a mismatch means the files changed under the user."""
        with self._lock:
            plugin = self._find(pid)
            if plugin is None or plugin["manifest"] is None:
                return None, "plugin not found or manifest invalid"
            if not plugin["hash"] or expected_hash != plugin["hash"]:
                return None, "hash mismatch: files changed, review again"
            state = self._load_state()
            entry = state["plugins"].setdefault(pid, {})
            entry["approved_hash"] = plugin["hash"]
            entry.setdefault("enabled", False)
            token = None
            if plugin["manifest"]["type"] == "external-tool" \
                    and not entry.get("token_hash"):
                token = self._issue_token(entry)
            self._save_state(state)
            return {"plugin": self._find(pid), "token": token}, None

    @staticmethod
    def _issue_token(entry):
        token = secrets.token_urlsafe(32)
        entry["token_hash"] = hashlib.sha256(token.encode()).hexdigest()
        entry["token_created"] = int(time.time())
        return token

    def rotate_token(self, pid):
        with self._lock:
            plugin = self._find(pid)
            if plugin is None or plugin["trust"] != "trusted":
                return None, "only a trusted plugin can hold a token"
            state = self._load_state()
            entry = state["plugins"].setdefault(pid, {})
            token = self._issue_token(entry)
            self._save_state(state)
            return token, None

    def revoke(self, pid):
        with self._lock:
            state = self._load_state()
            if pid not in state["plugins"]:
                return False
            del state["plugins"][pid]
            self._save_state(state)
            return True

    def set_enabled(self, pid, enabled):
        with self._lock:
            plugin = self._find(pid)
            if plugin is None:
                return False, "plugin not found"
            if enabled and plugin["trust"] != "trusted":
                return False, f"cannot enable: plugin is {plugin['trust']}"
            state = self._load_state()
            state["plugins"].setdefault(pid, {})["enabled"] = bool(enabled)
            self._save_state(state)
            return True, None

    def set_format_optin(self, pid, fmt, optin):
        fmt = str(fmt or "").lower().lstrip(".")
        with self._lock:
            plugin = self._find(pid)
            if plugin is None or plugin["manifest"] is None:
                return False, "plugin not found"
            if fmt not in plugin["manifest"]["formats"]:
                return False, "format not declared by this plugin"
            state = self._load_state()
            entry = state["plugins"].setdefault(pid, {})
            current = {f for f in entry.get("formats_optin", [])
                       if isinstance(f, str)}
            current.add(fmt) if optin else current.discard(fmt)
            entry["formats_optin"] = sorted(current)
            self._save_state(state)
            return True, None

    # -- codec registry ---------------------------------------------------
    def codec_for_format(self, fmt):
        """Highest-priority trusted+enabled codec opted into fmt, or
        None (built-in wins). Resolved live on every call: approving or
        disabling a codec takes effect without a restart."""
        fmt = str(fmt or "").lower().lstrip(".")
        candidates = [p for p in self.discover()
                      if p["enabled"] and p["manifest"]
                      and p["manifest"]["type"] == "codec"
                      and fmt in p["formats_optin"]]
        if not candidates:
            return None
        candidates.sort(key=lambda p: (-p["manifest"]["priority"], p["id"]))
        return candidates[0]

    def _entry_argv(self, plugin):
        folder = os.path.realpath(plugin["folder"])
        entry = os.path.realpath(os.path.join(
            folder, plugin["manifest"]["entry"]))
        if not entry.startswith(folder + os.sep) \
                or "__pycache__" in os.path.relpath(entry, folder).split(os.sep) \
                or _is_link(entry) or not os.path.isfile(entry):
            return None
        if entry.lower().endswith(".py"):
            return [sys.executable, entry]
        return [entry]

    def _run(self, plugin, args, stdin_bytes=b"", timeout=COMMAND_TIMEOUT):
        """Out-of-process, argv only, scrubbed env, capped output.
        Re-verifies the hash immediately before exec: approval covers
        exactly the bytes that were approved."""
        if plugin_hash(plugin["folder"], self.plugins_dir) != plugin["approved_hash"]:
            return None, "plugin files changed since approval"
        argv = self._entry_argv(plugin)
        if argv is None:
            return None, "entry point missing or escapes the plugin folder"
        env = {"PATH": os.environ.get("PATH", ""),
               "REMS_PLUGIN_ID": plugin["id"],
               "PYTHONDONTWRITEBYTECODE": "1"}
        if os.name == "nt":
            for key in ("SystemRoot", "TEMP", "TMP"):
                if key in os.environ:
                    env[key] = os.environ[key]
        try:
            proc = subprocess.run(
                argv + args, input=stdin_bytes, capture_output=True,
                timeout=timeout, shell=False, env=env,
                cwd=plugin["folder"])
        except subprocess.TimeoutExpired:
            return None, f"plugin timed out after {timeout}s"
        except OSError as exc:
            return None, f"plugin failed to start: {exc.strerror or exc}"
        if len(proc.stdout) > MAX_OUTPUT_BYTES \
                or len(proc.stderr) > MAX_OUTPUT_BYTES:
            return None, "plugin output exceeded the size cap"
        return proc, None

    def run_command_plugin(self, pid, request):
        plugin = self._find(pid)
        if plugin is None or not plugin["enabled"] \
                or plugin["manifest"]["type"] != "command":
            return None, "command plugin is not enabled"
        payload = json.dumps(request if isinstance(request, dict) else {}) \
            .encode("utf-8")
        if len(payload) > MAX_OUTPUT_BYTES:
            return None, "request too large"
        proc, error = self._run(plugin, [], payload)
        if error:
            return None, error
        if proc.returncode != 0:
            return None, f"plugin exited {proc.returncode}"
        try:
            result = json.loads(proc.stdout.decode("utf-8", "replace"))
        except ValueError:
            result = {"output": proc.stdout.decode("utf-8", "replace")}
        return result, None

    def decode_with_codec(self, fmt, input_path, output_path):
        """Decode input_path to output_path (PNG) via the opted-in codec
        for fmt. Returns (plugin_id | None, error | None); None plugin
        means no codec opted in and the built-in path should run."""
        plugin = self.codec_for_format(fmt)
        if plugin is None:
            return None, None
        proc, error = self._run(
            plugin, ["decode", os.path.abspath(input_path),
                     os.path.abspath(output_path)], timeout=CODEC_TIMEOUT)
        if error:
            return plugin["id"], error
        if proc.returncode != 0:
            return plugin["id"], f"codec exited {proc.returncode}"
        try:
            size = os.path.getsize(output_path)
        except OSError:
            return plugin["id"], "codec produced no output"
        if size == 0 or size > MAX_CODEC_OUTPUT_BYTES:
            return plugin["id"], "codec output size out of bounds"
        return plugin["id"], None

    # -- external-tool API ------------------------------------------------
    def authenticate_external(self, token, remote_addr):
        """Plugin for a localhost external-tool token, or None. Only
        trusted+enabled external-tool plugins; hash compared in
        constant time; the raw token is never stored."""
        if remote_addr not in ("127.0.0.1", "::1") \
                or not isinstance(token, str) or not token:
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        state = self._load_state()
        for plugin in self.discover():
            if not plugin["enabled"] or not plugin["manifest"] \
                    or plugin["manifest"]["type"] != "external-tool":
                continue
            stored = self._entry(state, plugin["id"]).get("token_hash")
            if stored and hmac.compare_digest(digest, stored):
                return plugin
        return None

    def publish_state(self, current, items, selection):
        """UI-published snapshot external tools read. Bounded, plain
        JSON-able values only (the route sanitizes field by field)."""
        with self._lock:
            prev_id = (self._published["current"] or {}).get("id")
            self._published = {
                "current": current, "list": items[:500],
                "selection": selection[:500],
                "seq": self._published["seq"] + 1,
                "updated_at": int(time.time()),
            }
            cur_id = (current or {}).get("id")
            if cur_id != prev_id:
                self._events.append({
                    "seq": self._published["seq"], "type": "navigation",
                    "current_id": cur_id,
                    "at": self._published["updated_at"]})
                self._events = self._events[-100:]
            return self._published["seq"]

    def external_state(self):
        with self._lock:
            return dict(self._published)

    def external_events(self, since):
        with self._lock:
            return [e for e in self._events if e["seq"] > since]

    def queue_host_command(self, plugin, command):
        if command not in HOST_COMMANDS:
            return None, "command not in the allowlist"
        if "run-commands" not in plugin["manifest"]["capabilities"]:
            return None, "plugin did not declare run-commands"
        with self._lock:
            self._commands = [c for c in self._commands
                              if c["expires"] > time.time()][-31:]
            self._command_seq += 1
            item = {"seq": self._command_seq, "command": command,
                    "plugin": plugin["id"], "expires": time.time() + 30}
            self._commands.append(item)
            return item["seq"], None

    def drain_host_commands(self):
        with self._lock:
            now = time.time()
            pending = [c for c in self._commands if c["expires"] > now]
            self._commands = []
            return pending


_manager = None


def get_plugin_manager():
    global _manager
    if _manager is None:
        _manager = PluginManager()
    return _manager
