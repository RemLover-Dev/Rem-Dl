#!/usr/bin/env python3

# Worker entry must precede GUI imports, migrations, workers and server startup.
# The same branch supports source installs and rebuilt frozen applications.
import sys

if len(sys.argv) == 4 and sys.argv[1] == '--rems-jxl-worker':
    from core.jxl.worker import run as _run_jxl_worker
    _run_jxl_worker(sys.argv[2], sys.argv[3])
    raise SystemExit(0)

# Frozen builds cannot re-exec a Python interpreter for gallery-dl, so the
# app re-execs ITSELF as the gallery-dl CLI (workers/zerochan launcher).
# gallery_dl.main() parses sys.argv, so drop our flag and hand over.
if len(sys.argv) > 1 and sys.argv[1] == '--rems-gallery-dl':
    del sys.argv[1]
    from gallery_dl import main as _gallery_dl_main
    raise SystemExit(_gallery_dl_main() or 0)

try:
    # ponytail: must run before GTK initializes (i.e. before import webview)
    import gi
    gi.require_version('GLib', '2.0')
    from gi.repository import GLib  # type: ignore[import-not-found]
    GLib.set_prgname('Rems_Dl')  # must match Icon= / desktop file id
except Exception:
    pass

import ctypes
import contextlib

try:
    _libc = ctypes.CDLL("libc.so.6")
except OSError:
    _libc = None  # Windows/macOS: no malloc_trim, arenas are not the issue there

if sys.platform == "win32":
    try:
        # Set explicit AppUserModelID so Windows taskbar shows the app icon instead of Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('RemLoverDev.RemsDl.App.1.0')
    except Exception:
        pass

import hashlib
import html
import io
import json
import logging
import os
import queue
import re
import signal
import subprocess
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import requests
from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    jsonify,
    make_response,
    request,
    send_file,
    send_from_directory,
)
from flask_socketio import SocketIO
from PIL import Image, ImageOps

try:
    import pillow_jxl  # Registers optional JXL decoding for gallery thumbnails.

    # ponytail: plugin defaults to one libjxl thread per CPU core per decode;
    # a 16k-file JXL gallery generating previews pinned every core
    from pillow_jxl import JpegXLImagePlugin
    JpegXLImagePlugin.DECODE_THREADS = 1
except (ImportError, OSError):
    pillow_jxl = None
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from core.jobs import submit_shared
from core.runtime_paths import (
    app_base_dir,
    initial_window_size,
    resource_root,
    web_directory,
    webview_gui,
)

BASE_DIR = app_base_dir()
os.makedirs(BASE_DIR, exist_ok=True)
STATIC_FOLDER = web_directory()

APP_NAME = "Rems Dl"
DOWNLOAD_DIR_NAME = "Rems Dl"
LEGACY_DOWNLOAD_DIR_NAME = "Rem God"
MASTER_FOLDER = os.path.join(BASE_DIR, DOWNLOAD_DIR_NAME)
# Auto-migrate legacy "Rem God" download folder to "Rems Dl" (one-time, safe).
if os.path.isdir(os.path.join(BASE_DIR, LEGACY_DOWNLOAD_DIR_NAME)) and not os.path.isdir(MASTER_FOLDER):
    try:
        os.rename(os.path.join(BASE_DIR, LEGACY_DOWNLOAD_DIR_NAME), MASTER_FOLDER)
        print(f"Migrated legacy '{LEGACY_DOWNLOAD_DIR_NAME}' folder to '{DOWNLOAD_DIR_NAME}'.")
    except Exception as e:
        print(f"Folder migration warning: {e}")

load_dotenv(os.path.join(BASE_DIR, ".env"), interpolate=False)

from core import notifications, pixiv_notify, tag_excludes, watchers
from core.database import DatabaseManager, SettingsManager
from core.planning_import import (
    DEFAULT_SITE,
    SITE_ALIASES,
    SITE_ORDER,
    normalize_bulk_text,
)
from core.preview_cache import evict as evict_preview
from core.preview_cache import preview_path
from core.preview_cache import prune_older_than as prune_preview
from core.preview_cache import ready_for as preview_ready_for
from core.preview_cache import touch as touch_preview

# Respect administrator/user WebView2 flags. Heap/process limits and disabled
# throttling were not a memory guarantee and could break large-image views.
if sys.platform == "win32":
    os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", (
        "--disable-background-networking --disable-component-update "
        "--disable-sync --disable-features=TranslateUI --metrics-recording-only "
        "--no-first-run --no-default-browser-check"
    ))

# ponytail: a dead system proxy must never blackhole the local UI server
for _k in ("no_proxy", "NO_PROXY"):
    _have = {h.strip() for h in os.environ.get(_k, "").split(",") if h.strip()}
    if not {"127.0.0.1", "localhost"}.issubset(_have):
        os.environ[_k] = ",".join(sorted(_have | {"127.0.0.1", "localhost"}))

# Guard against missing distribution metadata in frozen PyInstaller bundles (e.g. rule34Py)
try:
    import importlib.metadata
    _orig_meta_version = importlib.metadata.version
    _orig_meta_distribution = importlib.metadata.distribution

    class _SafeDistribution:
        def __init__(self, name="rule34Py", ver="4.2.0"):
            self.version = ver
            self.metadata = {"Version": ver, "Name": name}

    def _safe_meta_version(distribution_name):
        try:
            return _orig_meta_version(distribution_name)
        except Exception:
            if distribution_name and str(distribution_name).lower() in (
                "rule34py", "gallery-dl", "gallery_dl"
            ):
                return "4.2.0"
            raise

    def _safe_meta_distribution(distribution_name):
        try:
            return _orig_meta_distribution(distribution_name)
        except Exception:
            if distribution_name and str(distribution_name).lower() in (
                "rule34py", "gallery-dl", "gallery_dl"
            ):
                return _SafeDistribution(str(distribution_name))
            raise

    importlib.metadata.version = _safe_meta_version
    importlib.metadata.distribution = _safe_meta_distribution
except Exception:
    pass

from core import media_sandbox, shared

# One-time: retitle any pre-update download tree (and the paths stored for it)
# to the current folder naming policy. Idempotent, and it never deletes data.
try:
    from core.folder_policy import migrate_folder_policy
    migrate_folder_policy(os.path.join(BASE_DIR, DOWNLOAD_DIR_NAME))
except Exception as _folder_policy_exc:
    print(f"Folder naming policy migration skipped: {_folder_policy_exc}")

DATABASE_DIR = os.path.join(BASE_DIR, "database")

settings = SettingsManager(BASE_DIR)
import core.database

core.database._settings_instance = settings

# Media sandbox worker mode (core/media_worker.py): re-invocation of this
# same executable with --media-worker runs ONE PIL job in a disposable
# child and exits — before any app/thread state exists here.
if len(sys.argv) > 1 and sys.argv[1] == "--media-worker":
    from core.media_worker import main as _media_worker_main
    sys.exit(_media_worker_main(sys.argv))

if settings.get("use_proxy"):
    os.environ["HTTP_PROXY"] = str(settings.get("proxy_url") or "")
    os.environ["HTTPS_PROXY"] = str(settings.get("proxy_url") or "")
    # ponytail: broken proxy must never blackhole localhost UI — always bypass
    _np = {h.strip() for h in os.environ.get("no_proxy", "").split(",") if h.strip()}
    os.environ["no_proxy"] = ",".join(sorted(_np | {"127.0.0.1", "localhost"}))
    os.environ["NO_PROXY"] = os.environ["no_proxy"]
else:
    os.environ["HTTP_PROXY"] = ""
    os.environ["HTTPS_PROXY"] = ""
    os.environ["no_proxy"] = "*"

app = Flask(__name__, static_folder=STATIC_FOLDER)
# ponytail: pin threading mode — gevent (installed) buffers emits from our native worker threads
socketio = SocketIO(app, async_mode="threading")


@app.errorhandler(404)
def _api_json_404(e):
    if request.path.startswith("/api/"):
        return jsonify({"error": "not found"}), 404
    return e


@app.errorhandler(Exception)
def _api_json_500(e):
    if request.path.startswith("/api/"):
        # Client errors (malformed JSON → BadRequest 400, 405, ...) keep
        # their status: rewriting every exception to 500 hid client bugs
        # as server failures and spammed the error log for bad input.
        from werkzeug.exceptions import HTTPException
        code = getattr(e, "code", None) or 500
        if isinstance(e, HTTPException) and code < 500:
            return jsonify({"error": (e.name or "request error").lower()}), code
        logging.getLogger("RemsDl.Server").error("Unhandled route error: %r", e)
        return jsonify({"error": "internal server error"}), 500
    raise e


def _json_dict():
    """Request JSON body as a dict, else None (caller returns 400).

    `request.json or {}` crashes with AttributeError on list/str/int bodies
    and raises BadRequest on malformed JSON; both must surface as 400.
    Silent parsing: malformed → None, never an exception."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else None

# headless/server mode: no pywebview window, the UI is served over HTTP to
# real browsers — the desktop-only gates below (UA check, tab-close shutdown,
# loopback token bypass, native pickers) must not apply
_HEADLESS = (
    os.environ.get("REMS_HEADLESS", "").lower() in ("1", "true", "yes")
    or any(arg in sys.argv for arg in ("--headless", "--server", "--no-window"))
)

from core.web_security import AccessGuard
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import safe_join

access_guard = AccessGuard(app.wsgi_app, headless=_HEADLESS)
# Honor X-Forwarded-For/Proto/Host/Prefix from the reverse proxy before the
# access guard runs, so host checks, client IPs and the Secure cookie flag see
# the real request. Without X-Forwarded-For every proxied client looks local.
# OPT-IN: ProxyFix trusts client-supplied X-Forwarded-* headers, so on a plain
# LAN binding (no proxy) any client could forge req.host past the host
# allowlist. Set REMS_TRUST_PROXY=1 only when traffic really passes a proxy.
# The guard itself is ALWAYS mounted — without it no route checks the token.
if os.environ.get("REMS_TRUST_PROXY") == "1":
    app.wsgi_app = ProxyFix(access_guard, x_for=1, x_proto=1, x_host=1, x_prefix=1)
else:
    app.wsgi_app = access_guard
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024

from core.extensions import get_extension_manager

extension_mgr = get_extension_manager(app, socketio)
try:
    extension_mgr.load_all_enabled()
except Exception as _ext_err:
    print(f"[EXTENSIONS] Startup load error: {_ext_err}", flush=True)


from werkzeug.serving import WSGIRequestHandler


class _KeepAliveHandler(WSGIRequestHandler):
    # werkzeug defaults to HTTP/1.0 — every thumbnail response closed the
    # connection, so a gallery page with hundreds of images paid a TCP
    # handshake each. HTTP/1.1 keep-alive lets the browser reuse its
    # 6 connections across all of them.
    protocol_version = "HTTP/1.1"

    def version_string(self):
        # Don't advertise the exact framework/runtime on every response.
        return "RemsDl"

_BROWSER_FALLBACK = False

shutdown_timer = None


def log_msg(worker_name, msg):
    from core.privacy import redact
    msg = redact(msg)
    # control chars let a tag/error string forge log lines
    msg = msg.replace("\n", "\\n").replace("\r", "")
    print(f"[{worker_name.upper()}] {msg}", flush=True)
    try: socketio.emit("python_log", {"worker": worker_name, "msg": msg})
    except Exception: pass

shared.log_callback = log_msg

def socketio_tag_handler(worker_name, filename, tags_list, artist_list, filepath=None, characters=None, copyrights=None, metadata_tags=None, outfits=None, groups=None, hair=None, eyes=None):
    try:
        DatabaseManager.add_image_history(worker_name, filename, tags_list, artist_list, filepath, characters, copyrights, metadata_tags, outfits, groups, hair, eyes)
        # Learn top tags from successfully downloaded images into local smart cache
        DatabaseManager.add_learned_tags(worker_name, (tags_list or [])[:10])
        socketio.emit("update_history")
    except Exception as e:
        print("Image Tag Save Error:", e)

shared.tag_callback = socketio_tag_handler
shared.MASTER_FOLDER = MASTER_FOLDER

def socketio_emit(event, data):
    try: socketio.emit(event, data)
    except Exception: print(f"[SOCKETIO] emit failed: {event}")

shared.emit_callback = socketio_emit

def _merge_learned_and_online(site, query, online_tags, limit=50):
    """Combine user's learned/favorite tags with live online suggestions.

    Source APIs hand back results already sorted by popularity (order=count),
    so a learned tag that also exists online keeps that position — only tags
    the site doesn't know stay pinned ahead.
    """
    learned = DatabaseManager.get_learned_suggestions(site, query, limit=limit)
    online = []
    online_keys = set()
    for t in online_tags:
        if isinstance(t, str):
            key = t.lower()
        elif isinstance(t, dict):
            # For complex dicts (like e-shuushuu or anime-pictures)
            name = t.get("name") or t.get("title") or t.get("tag") or ""
            if not name:
                continue
            key = str(name).lower()
        else:
            continue
        if key and key not in online_keys:
            online_keys.add(key)
            online.append(t)

    pinned = []
    seen = set()
    for t in learned:
        tl = str(t).lower()
        if tl and tl not in seen and tl not in online_keys:
            seen.add(tl)
            pinned.append(t)
    return (pinned + online)[:limit]



_SUGGEST_HOSTS = frozenset({"safebooru.org", "konachan.com", "capi-v2.sankakucomplex.com"})


def _live_tag_suggest(session, url, params=None, timeout=5):
    """GET a public autocomplete endpoint and coerce the response to list[str].

    The URL is validated against a literal host allowlist before any
    request: callers pass constants, and anything else is refused."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in _SUGGEST_HOSTS:
        return []
    try:
        resp = session.get(url, params=params, timeout=timeout)
        if resp.status_code != 200:
            return []
        try:
            data = resp.json()
        except Exception:
            return []
        out = []
        if isinstance(data, list):
            for item in data:
                if isinstance(item, str) and item.strip():
                    out.append(html.unescape(item.strip()))
                elif isinstance(item, dict):
                    for key in ("value", "name", "tag", "title", "label"):
                        val = item.get(key)
                        if isinstance(val, str) and val.strip():
                            out.append(html.unescape(val.strip()))
                            break
                if len(out) >= 50:
                    break
        # ponytail: autocomplete endpoints serve database junk ("1girl,") —
        # no valid booru tag ends with a comma
        out = [t for t in out if not t.endswith(",")]
        return list(dict.fromkeys(out))[:50]
    except Exception:
        return []

_SESSIONS = {}
_SESSIONS_LOCK = threading.Lock()

def get_session(site, net_config):
    """One Session per (site, proxy) — a fresh Session per autosuggest
    keystroke paid a new TCP + TLS handshake every time; pooling reuses
    the connection instead."""
    use_proxy = bool(net_config.get("use_proxy"))
    p = net_config.get("proxy_url") if use_proxy else ""
    key = (site, use_proxy, p, bool(net_config.get("verify_tls", True)))
    with _SESSIONS_LOCK:
        cached = _SESSIONS.get(key)
    if cached is not None:
        return cached
    session = requests.Session()
    if use_proxy:
        session.proxies = {"http": p, "https": p}
    else:
        session.proxies = {"http": "", "https": "", "no_proxy": "*"}
    session.verify = net_config.get("verify_tls", True)

    if site == "safe": session.headers.update({"User-Agent": "Rems_Dl/5.0", "Accept": "application/json"})
    elif site == "zero":
        session.headers.update({"User-Agent": "Mozilla/5.0", "Accept": "text/html,application/json,*/*"})
        adapter = HTTPAdapter(max_retries=Retry(total=3, backoff_factor=2.0, status_forcelist=[429, 500, 502, 503, 504], allowed_methods=["GET"]))
        session.mount("https://", adapter); session.mount("http://", adapter)
    elif site in ["neko"] or site == "yande": session.headers.update({"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    elif site == "kona":
        # same UA as the konachan worker itself — Mozilla gets 403 on tag.json
        session.headers.update({"User-Agent": "Rems_Dl/5.0 (by RemLover on GitHub)", "Accept": "application/json"})
    elif site == "dan":
        # help:api — identify with a unique UA, never impersonate a browser
        session.headers.update({"User-Agent": "Rems_Dl/5.1", "Accept": "application/json"})
    elif site == "gelbooru":
        # same UA as the gelbooru worker itself — bare python-requests gets 401
        session.headers.update({"User-Agent": "Rems_Dl/5.0 (by RemLover on GitHub)", "Accept": "application/json"})
    else:
        # Generic JSON-friendly UA for all booru/autocomplete fallbacks
        session.headers.update({"User-Agent": "Mozilla/5.0 (RemGodCatcher/5.1)", "Accept": "application/json"})
    with _SESSIONS_LOCK:
        if len(_SESSIONS) > 64:
            _SESSIONS.clear()  # a settings change rekeys; never let it grow
        _SESSIONS[key] = session
    return session


@app.route("/")
def index():
    # version-stamp css/js links so the webview cache can never serve stale
    # assets after an edit (this bit us once: fixed CSS invisible until purge)
    with open(os.path.join(STATIC_FOLDER, "index.html"), encoding="utf-8") as f:
        html = f.read()
    # Render the durable effects choice before JavaScript or unrelated startup work.
    mode = DatabaseManager.load_ui_config().get("performance_mode", "lite")
    mode = "full" if mode == "full" else "lite"
    html = html.replace('<head>', '<head>\n    <meta name="rems-performance-mode" content="' + mode + '">', 1)
    if access_guard.base_path:
        # nginx strips the subpath prefix before forwarding, so every URL the
        # browser uses must carry it — the frontend reads this global.
        html = html.replace('<head>', '<head>\n    <script>window.REMS_BASE=' +
                            json.dumps(access_guard.base_path) + ';</script>', 1)
    html = html.replace('<html lang="en">', '<html lang="en" data-effects="' + mode + '">', 1)
    label = "Full effects" if mode == "full" else "Lightweight (recommended)"
    option = '<option value="' + mode + '">'
    html = html.replace(option + label, option[:-1] + ' selected>' + label, 1)
    for name in (
        "css/style.css", "css/jxl.css",
        "js/script.js", "js/gpu-lanczos.js", "js/viewer.js", "js/contextmenu.js", "js/selection.js",
        "js/planning.js", "js/ux.js", "js/jxl.js",
    ):
        asset_path = os.path.join(STATIC_FOLDER, *name.split("/"))
        if not os.path.isfile(asset_path):
            continue
        st = os.stat(asset_path)
        v = f"{st.st_mtime_ns}-{st.st_size}"
        html = html.replace(name + '"', f"{name}?v={v}\"")
    return Response(html, mimetype="text/html")

@app.route("/user_wallpapers/<path:filename>")
def custom_wallpaper(filename):
    custom_dir = os.path.join(BASE_DIR, "user_wallpapers")
    candidate = os.path.realpath(os.path.join(custom_dir, filename))
    if not candidate.startswith(os.path.realpath(custom_dir) + os.sep):
        return send_from_directory(os.path.join(STATIC_FOLDER, "wallpaper"), filename)
    if os.path.exists(candidate):
        return send_from_directory(custom_dir, filename)
    return send_from_directory(os.path.join(STATIC_FOLDER, "wallpaper"), filename)

# Paths the user actually returned from the native picker (KDE kdialog/zenity),
# with an expiry. upload_wallpaper's path mode accepts only these — without this
# gate a same-origin script could POST any absolute path and have the server read
# and re-serve an arbitrary local image.
_WP_PICK_TTL = 300
_wp_recent_picks: dict[str, float] = {}


def _remember_wp_pick(path: str) -> None:
    now = time.time()
    for p, ts in list(_wp_recent_picks.items()):
        if now - ts > _WP_PICK_TTL:
            _wp_recent_picks.pop(p, None)
    _wp_recent_picks[path] = now


@app.route("/api/upload_wallpaper", methods=["POST"])
def upload_wallpaper():
    import secrets
    custom_dir = os.path.join(BASE_DIR, "user_wallpapers")
    os.makedirs(custom_dir, exist_ok=True)
    source = request.files.get("file")
    src_path = (request.form.get("path") or "").strip()
    try:
        if source is not None:
            content = source.stream.read(32 * 1024 * 1024 + 1)
        elif src_path:
            picked_ts = _wp_recent_picks.get(src_path, 0)
            if not picked_ts or time.time() - picked_ts > _WP_PICK_TTL:
                return jsonify({"success": False,
                                "error": "Pick an image with the file dialog first"}), 403
            src_path = os.path.realpath(src_path)
            if not os.path.isfile(src_path):
                return jsonify({"success": False, "error": "Picked image is gone"}), 400
            with open(src_path, "rb") as stream:
                content = stream.read(32 * 1024 * 1024 + 1)
        else:
            return jsonify({"success": False, "error": "No image selected"}), 400
        if len(content) > 32 * 1024 * 1024:
            return jsonify({"success": False, "error": "Wallpaper exceeds 32 MiB"}), 413
        with Image.open(io.BytesIO(content)) as image:
            suffix = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif"}.get(image.format or "")
            if not suffix:
                raise ValueError("Unsupported image format")
            image.verify()
        filename = secrets.token_hex(16) + suffix
        with open(os.path.join(custom_dir, filename), "xb") as stream:
            stream.write(content)
        return jsonify({"success": True, "filename": filename})
    except (OSError, ValueError, Image.DecompressionBombError):
        return jsonify({"success": False, "error": "Invalid wallpaper image"}), 400

@app.route("/<path:path>")
def static_files(path): return send_from_directory(STATIC_FOLDER, path)

@app.route("/api/config", methods=["GET", "POST"])
def config_manager():
    if request.method == "POST":
        data = _json_dict()
        if data is None:
            return jsonify({"success": False, "error": "JSON object required"}), 400
        proxy_url = str(data.get("proxy_url") or "")
        if data.get("use_proxy") and proxy_url and not re.match(r"^(https?|socks5h?)://", proxy_url):
            return jsonify({"success": False,
                            "error": "proxy_url must start with http://, https:// or socks5://"}), 400
        settings.update(data)
        settings.save_config()
        if settings.get("use_proxy"):
            os.environ["HTTP_PROXY"] = str(settings.get("proxy_url") or "")
            os.environ["HTTPS_PROXY"] = str(settings.get("proxy_url") or "")
            # ponytail: broken proxy must never blackhole localhost UI — always bypass
            _np = {h.strip() for h in os.environ.get("no_proxy", "").split(",") if h.strip()}
            os.environ["no_proxy"] = ",".join(sorted(_np | {"127.0.0.1", "localhost"}))
            os.environ["NO_PROXY"] = os.environ["no_proxy"]
        else:
            os.environ["HTTP_PROXY"] = ""
            os.environ["HTTPS_PROXY"] = ""
            os.environ["no_proxy"] = "*"
        return jsonify({"success": True})
    return jsonify(settings.config)

_fp_cache = {"data": None, "at": 0.0}
_FP_CACHE_TTL = 30.0

def _invalidate_fp_cache():
    _fp_cache["data"] = None
    _fp_cache["at"] = 0.0
    _TS_CACHE.clear()

def _forget_fp_cache_path(full):
    """Drop one file's filepath-cache entries instead of nuking the cache.

    A full invalidate makes the next /api/gallery re-walk the whole tree
    whenever any legacy row lacks a filepath — during active downloads that
    turned every gallery request into a multi-second disk walk."""
    data = _fp_cache["data"]
    if not data:
        return
    try:
        key = shared.gallery_path_key(full)
    except Exception:
        return
    if not key:
        return
    fn = os.path.basename(str(full))
    stored = data.pop("__path__:" + key, None)
    by_name = data.get("__by_name__")
    if isinstance(by_name, dict):
        hits = by_name.get(fn)
        if hits:
            keep = []
            for s in hits:
                try:
                    same = shared.gallery_path_key(s) == key
                except Exception:
                    same = False
                if same:
                    stored = stored or s
                else:
                    keep.append(s)
            if keep:
                by_name[fn] = keep
            else:
                by_name.pop(fn, None)
    if stored is not None:
        if data.get(fn) == stored:
            data.pop(fn, None)
        paths = data.get("__paths__")
        if isinstance(paths, set):
            # Stale leftovers here are harmless: the fix-up loop only uses
            # this set to SKIP rows the walk just confirmed; a string no row
            # holds anymore can never match, and a moved file's old string
            # drops out of the set on the next walk.
            paths.discard(stored)

@app.route("/api/folder", methods=["GET", "POST"])
def folder_manager():
    global MASTER_FOLDER
    if request.method == "POST":
        folder = (request.json or {}).get("folder", "")
        if not folder:
            return jsonify({"error": "empty"}), 400
        # Validate and constrain user-controlled folder path: must be an
        # existing absolute directory and live under the user's home root
        # (realpath defeats ".." traversal and symlink escapes).
        raw = os.path.normpath(folder)
        if not os.path.isabs(raw):
            return jsonify({"error": "invalid folder path"}), 400
        candidate = os.path.realpath(raw)
        safe_root = os.path.realpath(os.path.expanduser("~"))
        # startswith(home + sep) is the guard shape CodeQL's SafeAccessCheck
        # barrier recognizes; commonpath did not (alerts #44/#45).
        if not candidate.startswith(safe_root + os.sep):
            return jsonify({"error": "folder outside allowed root"}), 400
        if not os.path.isdir(candidate):
            return jsonify({"error": "folder does not exist"}), 400
        MASTER_FOLDER = candidate
        shared.MASTER_FOLDER = MASTER_FOLDER
        _invalidate_fp_cache()
        _TS_CACHE.clear()
    return jsonify({"folder": MASTER_FOLDER})

def _safe_dialog_start_path(start: str) -> str:
    """Canonicalize a picker start path: absolute, existing, no flag-like segments."""
    home = os.path.realpath(os.path.expanduser("~"))
    raw = str(start or "").strip()
    candidate = os.path.normpath(raw) if raw else home
    if not candidate:
        return home
    try:
        if not os.path.isabs(candidate):
            return home
        candidate = os.path.realpath(candidate)
        if not os.path.isdir(candidate):
            return home
        # Reject any path segment that could be parsed as a CLI flag.
        if any(seg.startswith("-") for seg in candidate.split(os.sep)):
            return home
        return candidate
    except Exception:
        return home


def _safe_subprocess_path_arg(path_value: str) -> str:
    """Return a safe absolute directory path for subprocess args, else home fallback."""
    home = os.path.realpath(os.path.expanduser("~"))
    try:
        candidate = _safe_dialog_start_path(path_value)
        if not candidate:
            return home
        # Disallow control characters/newlines and characters that may confuse CLI parsers.
        if any(ch in candidate for ch in ("\x00", "\r", "\n")):
            return home
        if any(ch in candidate for ch in ('"', "'", "`")):
            return home
        return candidate
    except Exception:
        return home


def _pick_folder_desktop(start: str):
    """User's desktop folder dialog (pywebview window -> OS native dialog -> tkinter).
    Returns path str if selected, None if cancelled, or False if no picker available.
    """
    safe_start = _safe_subprocess_path_arg(start)
    # 1. Try active pywebview window (skipped on KDE: its GTK chooser is not the
    # native dialog there — the kdialog picker in step 2 runs instead)
    kde_session = sys.platform.startswith("linux") and \
        "kde" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    if not kde_session:
        try:
            import webview
            wins = list(webview.windows)
            if wins:
                folder_dialog = getattr(getattr(webview, "FileDialog", None), "FOLDER", getattr(webview, "FOLDER_DIALOG", 20))
                result = wins[0].create_file_dialog(folder_dialog, directory=safe_start)
                if not result:
                    return None
                picked = result[0] if isinstance(result, (list, tuple)) else str(result)
                return picked or None
        except Exception:
            pass

    # 2. Platform-specific CLI dialogs
    import subprocess
    if sys.platform == "win32":
        try:
            ps_start = safe_start.replace("'", "''")
            ps_script = (
                "$ErrorActionPreference = 'Stop'; "
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$owner = New-Object System.Windows.Forms.Form; "
                "$owner.TopMost = $true; "
                "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
                f"$f.SelectedPath = '{ps_start}'; "
                "$f.Description = 'Select folder'; "
                "try { if ($f.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $f.SelectedPath } } "
                "finally { $f.Dispose(); $owner.Dispose() }"
            )
            r = subprocess.run(["powershell", "-STA", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                               capture_output=True, text=True, timeout=120, check=False,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if r.returncode == 0:
                out = (r.stdout or "").strip()
                return out or None
        except Exception:
            pass
    elif sys.platform == "darwin":
        try:
            osa = f'POSIX path of (choose folder with prompt "Select download folder:" default location POSIX file "{safe_start}")'
            r = subprocess.run(["osascript", "-e", osa], capture_output=True, text=True, timeout=120, check=False)
            if r.returncode == 0:
                out = (r.stdout or "").strip()
                return out or None
            return None
        except Exception:
            pass
    elif sys.platform.startswith("linux"):
        # argv elements are literals: kdialog/zenity start at home because
        # CodeQL's command-line query is flow-based (no path guard barriers).
        dialog_home = os.path.expanduser("~")
        for cmd in (
            ["kdialog", "--getexistingdirectory", dialog_home],
            ["zenity", "--file-selection", "--directory", f"--filename={dialog_home}/"],
        ):
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=300, check=False)
                if r.returncode == 0:
                    out = (r.stdout or "").strip().split("\n")[0].strip()
                    return out or None
                if not (r.stdout or "").strip():
                    return None
            except FileNotFoundError:
                continue
            except Exception:
                continue

    # 3. Universal tkinter fallback
    try:
        import tkinter
        from tkinter import filedialog
        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        picked = filedialog.askdirectory(initialdir=safe_start, title="Select download folder")
        root.destroy()
        return picked or None
    except Exception:
        pass

    return False

def _local_desktop_request():
    """Native pickers/revealers run on the SERVER's display — a remote
    client must paste the path instead of hanging the server's desktop.
    Headless has no desktop, and a same-host reverse proxy makes every
    remote request look local, so headless never counts as local."""
    return not _HEADLESS and request.remote_addr in ("127.0.0.1", "::1")

@app.route("/api/folder/browse", methods=["POST"])
def browse_folder():
    """Open the desktop's folder picker across Windows, macOS, and Linux."""
    global MASTER_FOLDER
    if not _local_desktop_request():
        return jsonify({"error": "The folder picker runs on the server machine — paste the server path instead"}), 501
    start = shared.MASTER_FOLDER if os.path.isdir(shared.MASTER_FOLDER) else os.path.expanduser("~")
    try:
        picked = _pick_folder_desktop(start)
        if picked is None:
            return jsonify({"cancelled": True, "folder": shared.MASTER_FOLDER})
        if picked is False:
            return jsonify({"error": "No folder picker available"}), 500
        path = os.path.normpath(picked)
    except Exception as e:
        print("Folder browse error:", e)
        return jsonify({"error": "folder browse failed"}), 500
    MASTER_FOLDER = path
    shared.MASTER_FOLDER = path
    _invalidate_fp_cache()
    _TS_CACHE.clear()
    return jsonify({"folder": path})


@app.route("/api/gallery/roots/browse", methods=["POST"])
def browse_gallery_root():
    """Open the desktop's folder picker for adding an extra gallery folder."""
    if not _local_desktop_request():
        return jsonify({"error": "The folder picker runs on the server machine — paste the server path instead"}), 501
    start = shared.MASTER_FOLDER if os.path.isdir(shared.MASTER_FOLDER) else os.path.expanduser("~")
    try:
        picked = _pick_folder_desktop(start)
        if picked is None:
            return jsonify({"cancelled": True})
        if picked is False:
            return jsonify({"error": "No folder picker available"}), 500
        return jsonify({"path": os.path.normpath(picked)})
    except Exception as e:
        print("Gallery root browse error:", e)
        return jsonify({"error": "folder browse failed"}), 500


_PICK_FILTERS = {
    "images": ("Images|*.png *.jpg *.jpeg *.webp *.gif",
               "--file-filter=Images | *.png *.jpg *.jpeg *.webp *.gif"),
    "cookies": ("Cookie files|*.txt *.json",
                "--file-filter=Cookie files | *.txt *.json"),
}

def _pick_image_file_desktop(kind="images"):
    """Native file picker via kdialog/zenity (same CLI-dialog pattern as
    _pick_folder_desktop's Linux branch — argv elements are literals).
    kind selects the dialog's file filter. Returns path str if selected,
    None if cancelled, or False if no picker available."""
    import subprocess
    kdialog_filter, zenity_filter = _PICK_FILTERS.get(kind, _PICK_FILTERS["images"])
    dialog_home = os.path.expanduser("~")
    for cmd in (
        ["kdialog", "--getopenfilename", dialog_home, kdialog_filter],
        ["zenity", "--file-selection", zenity_filter,
         f"--filename={dialog_home}/"],
    ):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=300, check=False)
            if r.returncode == 0:
                out = (r.stdout or "").strip().split("\n")[0].strip()
                return out or None
            if not (r.stdout or "").strip():
                return None
        except Exception:
            continue
    return False


@app.route("/api/file/browse", methods=["POST"])
def browse_file():
    """Native file picker — KDE gets kdialog/Dolphin's dialog; every other
    desktop falls back to the webview's own file input (unchanged behaviour).
    JSON body {"kind": "images"|"cookies"} selects the file filter."""
    if not _local_desktop_request():
        return jsonify({"error": "The file picker runs on the server machine — paste the path instead"}), 501
    kind = (request.get_json(silent=True) or {}).get("kind", "images")
    if kind not in _PICK_FILTERS:
        return jsonify({"error": "unknown kind"}), 400
    if not (sys.platform.startswith("linux") and
            "kde" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower()):
        return jsonify({"error": "no native picker"}), 501
    try:
        picked = _pick_image_file_desktop(kind)
    except Exception as e:
        print("File browse error:", e)
        return jsonify({"error": "file browse failed"}), 500
    if picked is None:
        return jsonify({"cancelled": True})
    if picked is False:
        return jsonify({"error": "No file picker available"}), 500
    _remember_wp_pick(picked)
    return jsonify({"path": picked})


def _pick_jxl_image():
    # ponytail: kdialog first — KDE expects Dolphin's own dialog here (same
    # order as /api/file/browse); the pywebview chooser surfaces a generic
    # toolkit file browser instead, which is what users reported seeing
    if sys.platform.startswith('linux'):
        import subprocess
        for command in (['kdialog', '--getopenfilename', os.path.expanduser('~'), 'Images|*.png *.jpg *.jpeg *.webp *.jxl'],
                        ['zenity', '--file-selection', '--file-filter=Images | *.png *.jpg *.jpeg *.webp *.jxl']):
            try:
                result = subprocess.run(command, capture_output=True, text=True, timeout=300, check=False)
                if result.returncode == 0:
                    return result.stdout.strip() or None
                if not (result.stdout or "").strip():
                    return None  # user cancelled
            except FileNotFoundError:
                continue
    try:
        import webview
        if webview.windows:
            result = webview.windows[0].create_file_dialog(webview.FileDialog.OPEN,
                file_types=('Images (*.png;*.jpg;*.jpeg;*.webp;*.jxl)',))
            return result[0] if result else None
    except Exception:
        pass
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        try:
            return filedialog.askopenfilename(title='Choose image for JPEG XL conversion',
                filetypes=[('Images', '*.png *.jpg *.jpeg *.webp *.jxl')]) or None
        finally:
            root.destroy()
    except Exception:
        return False


def _jxl_outputs_changed():
    _invalidate_fp_cache()
    _TS_CACHE.clear()


def _jxl_replace_index(source, target):
    from core.dedup_store import get_store as get_dedup_store
    from core.gallery_store import get_store
    root = os.path.realpath(shared.MASTER_FOLDER)
    old, new = str(source), str(target)
    indexed = old.startswith(root + os.sep)
    old_rel, new_rel = os.path.relpath(old, root), os.path.relpath(new, root)
    store, dedup = get_store(), get_dedup_store()

    def move(before, after, before_rel, after_rel):
        with shared._GALLERY_LOCK:
            if indexed:
                store.relocate_filepath(before_rel, after_rel, before, after)
            try:
                dedup.relocate_filepath(before, after)
            except Exception:
                if indexed:
                    store.relocate_filepath(after_rel, before_rel, after, before)
                raise
            if indexed and shared._gallery_cache['data'] is not None:
                cache = shared._gallery_cache
                before_name, after_name = os.path.basename(before), os.path.basename(after)
                entry = cache['by_fn'].get(before_name)
                expected = (before_rel.replace('\\', '/'), before.replace('\\', '/'))
                if entry is None or str(entry.get('filepath') or '').replace('\\', '/') not in expected:
                    # Rare stale lookup after an external rescan; normal batches
                    # use the maintained filename lookup without a library walk.
                    entry = next((item for item in cache['data'].get('images', [])
                        if str(item.get('filepath') or '').replace('\\', '/') in expected), None)
                if entry is not None:
                    if not entry.get('downloaded_at'):
                        entry['downloaded_at'] = datetime.fromtimestamp(os.path.getmtime(before)).isoformat()
                    entry['filepath'], entry['filename'] = after_rel, after_name
                    cache['by_fn'].pop(before_name, None)
                    cache['by_fn'][after_name] = entry
                    cache['filenames'].discard(before_name)
                    cache['filenames'].add(after_name)
        _jxl_outputs_changed()

    move(old, new, old_rel, new_rel)
    _preserve_converted_thumb(old, new)
    return lambda: move(new, old, new_rel, old_rel)


from core.jxl.routes import register as register_jxl_routes

jxl_service = register_jxl_routes(app, lambda: shared.MASTER_FOLDER,
    _pick_folder_desktop, _pick_jxl_image, _jxl_outputs_changed,
    os.path.join(DATABASE_DIR, 'jxl_display_cache'), replaced=_jxl_replace_index,
    local_only=_local_desktop_request)


# --- Automatic download conversion (settings tab) --------------------------
# Completed downloads ride the exact pipeline the JPEG XL Lab tool uses:
# the --rems-jxl-worker subprocess encodes (auto mode: reversible JPEG
# repack for .jpg, lossless for PNG/WebP) and re-embeds Rems tag categories,
# then commit_replacement verifies hash + tags and preserves file dates
# before swapping, and _jxl_replace_index keeps the gallery index + dedup
# store in step. Failures keep the original file, never lose it.
_auto_jxl_queue = queue.Queue()


def _auto_jxl_hook(filepath):
    if not settings.get("auto_convert_jxl"):
        return
    try:
        effort = int(settings.get("jxl_effort") or 5)
    except (TypeError, ValueError):
        effort = 5
    target = os.path.abspath(filepath)
    _auto_jxl_queue.put((target, max(1, min(9, effort))))
    # its UI cards stay unpublished until this conversion commits
    shared.mark_download_held(target)


def _auto_jxl_spawn_worker(request_path, response_path):
    import subprocess
    return subprocess.Popen(jxl_service.command(request_path, response_path),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=os.name != 'nt',
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def _auto_jxl_convert_one(path, effort):
    import json
    import subprocess
    import tempfile
    from pathlib import Path

    from core.jxl.cpu import conversion_threads
    from core.jxl.progress import eta_seconds, observe
    from core.jxl.resources import plan
    from core.jxl.service import ENCODE_EXTENSIONS, commit_replacement
    converted = None
    try:
        source = Path(path)
        if source.suffix.lower() not in ENCODE_EXTENSIONS or not source.is_file() or source.is_symlink():
            return
        if not jxl_service.available():
            log_msg("jxl-auto", "JPEG XL codec missing (install requirements-jxl.txt); keeping original")
            return
        try:
            _cost, pixels, kind = plan(source, 'auto')
        except Exception:
            pixels, kind = 0, 'lossless'
        started = time.monotonic()
        shared.notify_convert_start(os.path.abspath(path), eta_seconds(pixels, kind, effort))
        work = tempfile.TemporaryDirectory(prefix='rems-auto-jxl-')
        try:
            request_path = Path(work.name) / 'request.json'
            response_path = Path(work.name) / 'response.json'
            request_path.write_text(json.dumps({'source': str(source), 'mode': 'auto',
                'quality': 90, 'effort': effort, 'threads': conversion_threads()}), encoding='utf-8')
            process = _auto_jxl_spawn_worker(str(request_path), str(response_path))
            try:
                deadline = time.monotonic() + 600
                while process.poll() is None and time.monotonic() < deadline:
                    try:
                        process.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        shared.notify_convert_tick(os.path.abspath(path))
            finally:
                if process.poll() is None:  # hung encoder — kill it, original kept
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
            if process.returncode != 0 or not response_path.is_file():
                raise ValueError('Codec worker stopped or timed out; original kept')
            data = json.loads(response_path.read_text(encoding='utf-8'))
            if not data.get('ok'):
                raise ValueError(str(data.get('error') or 'Codec worker failed; original kept'))
            value = data['value']
            staged = Path(value['output']).resolve(strict=True)
            # Subprocess output is never trusted blindly — same staging-area check
            # the lab tool's finish() applies.
            if not staged.is_file() or staged.parent.resolve() != Path(work.name).resolve():
                raise ValueError('Invalid staged conversion output; original retained')
            new_target, _snapshot = commit_replacement(source, staged,
                value.get('output_name') or source.with_suffix('.jxl').name,
                value['source_sha256'], str(work.name), relocate=_jxl_replace_index)
            converted = str(new_target)
            observe(kind, effort, time.monotonic() - started, pixels)
            log_msg("jxl-auto", f"{source.name} → {source.with_suffix('.jxl').name} (tags, dates kept)")
            # history rows were written with the pre-conversion name — the rename
            # moved them in the store too; the open UI must refetch to follow it
            socketio.emit("update_history")
        finally:
            work.cleanup()
    finally:
        # publish held cards now: the .jxl path on a committed conversion,
        # the original file on an early return or a failure that kept it
        shared.release_download_publish(os.path.abspath(path), converted)


def _auto_jxl_loop():
    while True:
        path, effort = _auto_jxl_queue.get()
        try:
            _auto_jxl_convert_one(path, effort)
        except Exception as exc:
            log_msg("jxl-auto", f"{os.path.basename(path)} not converted: {exc}")
        finally:
            _auto_jxl_queue.task_done()


threading.Thread(target=_auto_jxl_loop, name='rems-auto-jxl', daemon=True).start()
shared.post_download_callback = _auto_jxl_hook


@app.route("/api/clipboard", methods=["POST"])
def set_clipboard():
    """Copy file URIs or data to system clipboard across Windows, macOS, and Linux.

    ?uri=1: body contains library-relative paths (single or newline-separated).
    Resolves each path to local file and sets clipboard so content survives app exit.
    """
    import shutil
    import subprocess
    from pathlib import Path

    data = request.get_data()
    if not data:
        return jsonify({"error": "empty"}), 400

    raw_mime = (request.content_type or "").split(";", 1)[0].strip().lower()
    allowed_mime_map = {
        "text/plain": "text/plain",
        "text/uri-list": "text/uri-list",
        "image/png": "image/png",
        "image/jpeg": "image/jpeg",
        "image/gif": "image/gif",
        "application/octet-stream": "application/octet-stream",
    }
    mime = allowed_mime_map.get(raw_mime, "application/octet-stream")

    resolved_paths = []
    if request.args.get("uri"):
        lines = [line.strip() for line in data.decode("utf-8", "replace").splitlines() if line.strip()]
        if not lines:
            return jsonify({"error": "empty"}), 400

        base = os.path.realpath(MASTER_FOLDER)
        fallback_index = None
        for rel in lines:
            full = os.path.realpath(os.path.join(base, rel))
            # .gallery_roots/<key>/... paths resolve to the real HDD root —
            # they must pass like master files or archived images can't copy
            if not _allowed_image_dir(full):
                return jsonify({"error": "forbidden"}), 403
            if not os.path.isfile(full):
                # absolute stored paths arrive relative (slash-merge)
                full = _recover_abs_filepath(full, rel)
            if not os.path.isfile(full):
                # auto-JXL renames the file after the log card was made
                sib = os.path.splitext(full)[0] + ".jxl"
                sib_root = _allowed_image_base(sib)
                # bare startswith is CodeQL's containment barrier (a helper call is not)
                if sib_root is not None and sib.startswith(sib_root + os.sep) and os.path.isfile(sib):
                    full = sib
            # bare startswith is CodeQL's containment barrier (a helper call is not)
            root = _allowed_image_base(full)
            if root is None or not full.startswith(root + os.sep):
                return jsonify({"error": "forbidden"}), 403
            if not os.path.isfile(full):
                name = os.path.basename(rel)
                stem = os.path.splitext(name)[0]
                if fallback_index is None:
                    # one tree walk per request, not one per unresolved path
                    fallback_index = {}
                    for root, _, files in os.walk(base):
                        for f in files:
                            fallback_index.setdefault(f, root)
                found = ""
                for hit in (name, (stem + ".jxl") if stem else ""):
                    root = fallback_index.get(hit) if hit else None
                    if not root:
                        continue
                    cand = os.path.realpath(os.path.join(root, hit))
                    if cand.startswith(base + os.sep) and os.path.isfile(cand):
                        found = cand
                        break
                if not found:
                    return jsonify({"error": "not found"}), 404
                full = found
            resolved_paths.append(full)

        uri_bytes = "".join(f"{Path(p).as_uri()}\r\n" for p in resolved_paths).encode("utf-8")
        data = uri_bytes
        mime = "text/uri-list"

    # Windows native file clipboard
    if sys.platform == "win32":
        if resolved_paths:
            try:
                escaped = [p.replace("'", "''") for p in resolved_paths]
                ps_cmd = "$paths = @(" + ", ".join(f"'{p}'" for p in escaped) + "); Set-Clipboard -LiteralPath $paths"
                r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                                   capture_output=True, text=True, timeout=5, check=False)
                if r.returncode == 0:
                    return jsonify({"ok": True})
            except Exception as e:
                print("Clipboard error:", e)
                return jsonify({"error": "internal clipboard error"}), 500
        return jsonify({"error": "no clipboard tool"}), 501

    # macOS native file clipboard
    if sys.platform == "darwin":
        if resolved_paths:
            try:
                escaped = [p.replace('\\', '\\\\').replace('"', '\\"') for p in resolved_paths]
                osa_items = ", ".join(f'(POSIX file "{p}")' for p in escaped)
                osa_cmd = f"set the clipboard to {{{osa_items}}}"
                r = subprocess.run(["osascript", "-e", osa_cmd], capture_output=True, text=True, timeout=5, check=False)
                if r.returncode == 0:
                    return jsonify({"ok": True})
            except Exception as e:
                print("Clipboard error:", e)
                return jsonify({"error": "internal clipboard error"}), 500
        return jsonify({"error": "no clipboard tool"}), 501

    # Linux (Wayland / X11)
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
        cmd = ["wl-copy", "--type", mime]
    elif shutil.which("xclip"):
        cmd = ["xclip", "-selection", "clipboard", "-t", mime, "-i"]
    else:
        return jsonify({"error": "no clipboard tool"}), 501

    try:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        assert p.stdin is not None
        p.stdin.write(data)
        p.stdin.close()
        try:
            p.wait(timeout=1.0)
            if p.returncode not in (0, None):
                return jsonify({"error": f"exit {p.returncode}"}), 500
        except subprocess.TimeoutExpired:
            pass
        return jsonify({"ok": True})
    except Exception as e:
        print("Clipboard error:", e)
        return jsonify({"error": "internal clipboard error"}), 500

# Secrets GET /api/api-settings must not return in plaintext; logins and the
# cookie-file PATH field (x_cookies) stay readable
_SECRET_SETTING_KEYS = frozenset({
    "rule34_api_key", "gelbooru_api_key", "danbooru_api_key", "gsbooru_api_key",
    "konachan_password", "sanka_password", "zerochan_password",
    "pixiv_refresh_token", "pixiv_cookie",
})
_SETTINGS_MASK = "\u2022\u2022\u2022\u2022"


def _mask_api_settings(data):
    masked = dict(data)
    for k in _SECRET_SETTING_KEYS:
        # A fixed sentinel, not a value tail: revealing the last 4 characters
        # of a key/password narrows a brute-force and is unnecessary — the UI
        # only needs to know the field is set, and POST keeps it on the sentinel.
        masked[k] = _SETTINGS_MASK if str(masked.get(k) or "") else ""
    # x_cookies must stay a readable PATH, but if the user pasted the cookie
    # STRING instead (has = / ; separators, like auth_token=...; ct0=...) it
    # is a live session — mask it like any other secret
    xv = str(masked.get("x_cookies") or "")
    if xv and ("=" in xv or ";" in xv):
        masked["x_cookies"] = _SETTINGS_MASK
    return masked


@app.route("/api/api-settings", methods=["GET", "POST"])
def api_settings_manager():
    if request.method == "POST":
        data = request.json or {}
        if not isinstance(data, dict):
            return jsonify({"error": "invalid payload"}), 400
        # mask round-trips through the settings inputs (GET populates them,
        # save re-POSTs everything): a sentinel means "keep what is stored"
        stored = settings.load_api_settings()
        for k in _SECRET_SETTING_KEYS:
            if isinstance(data.get(k), str) and data[k].startswith(_SETTINGS_MASK):
                data[k] = stored.get(k, "")
        xv = str(data.get("x_cookies") or "")
        if xv.startswith(_SETTINGS_MASK):
            data["x_cookies"] = stored.get("x_cookies", "")
        settings.save_api_settings(data)
        return jsonify({"success": True, "message": "All API keys saved successfully!"})
    return jsonify(_mask_api_settings(settings.load_api_settings()))


@app.route("/api/import-x-cookies", methods=["POST"])
def import_x_cookies():
    """Validate and stage an imported X cookie file for the Settings card.

    Accepts an uploaded cookie file or a path returned by the native
    picker (gated by the same recent-pick mechanism as wallpaper path
    uploads so this can't read arbitrary files). Returns the path to put
    into the X_COOKIES setting — the worker parses the file itself.
    """
    from workers.x_twitter import XWorker

    source = request.files.get("file")
    src_path = (request.form.get("path") or "").strip()
    try:
        if source is not None:
            content = source.stream.read(1024 * 1024 + 1)
            if len(content) > 1024 * 1024:
                return jsonify({"success": False, "error": "Cookie file exceeds 1 MiB"}), 413
        elif src_path:
            picked_ts = _wp_recent_picks.get(src_path, 0)
            if not picked_ts or time.time() - picked_ts > _WP_PICK_TTL:
                return jsonify({"success": False,
                                "error": "Pick the file with the file dialog first"}), 403
            src_path = os.path.realpath(src_path)
            if not os.path.isfile(src_path):
                return jsonify({"success": False, "error": "Picked file is gone"}), 400
            with open(src_path, "rb") as stream:
                content = stream.read(1024 * 1024 + 1)
        else:
            return jsonify({"success": False, "error": "No cookie file selected"}), 400

        text = content.decode("utf-8", errors="replace")
        converted = XWorker.load_cookie_string(text)
        lower = converted.lower()
        if "auth_token=" not in lower or "ct0=" not in lower:
            return jsonify({"success": False,
                            "error": "File has no auth_token/ct0 cookies — export the x.com session cookies"}), 400

        staged = os.path.join(DATABASE_DIR, "x_cookies_import.txt")
        # live session cookies — owner-only read, like the staged access token
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(staged, 0o600)  # pre-existing files keep their old mode
        return jsonify({"success": True, "path": staged})
    except OSError as e:
        print("X cookie import error:", e)
        return jsonify({"success": False, "error": "could not stage the cookie file"}), 400

_PIXIV_OAUTH = {"verifier": ""}  # pending PKCE verifier, set by /api/pixiv/oauth/start


@app.route("/api/pixiv/oauth/start", methods=["POST"])
def pixiv_oauth_start():
    """Start gallery-dl's `oauth:pixiv` flow: mint a PKCE challenge and hand
    the user the login URL to open in their browser."""
    import base64 as _base64
    import hashlib as _hashlib
    import secrets as _secrets

    verifier = _base64.urlsafe_b64encode(_secrets.token_bytes(64)).rstrip(b"=").decode()
    challenge = _base64.urlsafe_b64encode(
        _hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    _PIXIV_OAUTH["verifier"] = verifier
    url = ("https://app-api.pixiv.net/web/v1/login?client=pixiv-android"
           f"&code_challenge_method=S256&code_challenge={challenge}")
    return jsonify({"success": True, "url": url})


def _pixiv_session(cookie=None):
    session = requests.Session()
    if settings.get("use_proxy"):
        p = settings.get("proxy_url") or "http://127.0.0.1:10808"
        session.proxies = {"http": p, "https": p}
    session.verify = settings.get("verify_tls", True)
    if cookie:
        session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Cookie": f"PHPSESSID={cookie}",
        })
    return session


def _pixiv_token_post(session, code, verifier):
    resp = session.post(
        "https://oauth.secure.pixiv.net/auth/token",
        headers={"User-Agent": "PixivAndroidApp/5.0.234 (Android 11; Pixel 5)"},
        data={
            "client_id": "MOBrBDS8blbauoSck0ZfDbtuzpyT",
            "client_secret": "lsACyCD94FhDUtGTXi3QzcFE2uU1hqtDaKeqrdwj",
            "code": code,
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "include_policy": "true",
            "redirect_uri": "https://app-api.pixiv.net/web/v1/users/auth/pixiv/callback",
        },
        timeout=30,
    )
    body = resp.json()
    if "error" in body:
        return None, f"Token exchange failed: {body.get('error')}"
    return body.get("refresh_token", ""), None


@app.route("/api/pixiv/exchange-cookie", methods=["POST"])
def pixiv_exchange_cookie():
    """Exchange pasted input for an OAuth refresh token.

    Code path (gallery-dl `oauth:pixiv`): the user opened the URL from
    /api/pixiv/oauth/start, logged in, and pasted the `code` of the last
    'callback?state=...' Network entry (full callback URL works too).
    Cookie path: the login step runs server-side with a PHPSESSID cookie.
    Proxy is used only when use_proxy is on.
    """
    import base64 as _base64
    import hashlib as _hashlib
    import re as _re
    import secrets as _secrets

    body = _json_dict() or {}
    raw = ""
    for _key in ("code", "cookie"):
        _val = body.get(_key)
        if isinstance(_val, str) and _val.strip():
            raw = _val.strip()
            break
    if not raw:
        return jsonify({"success": False, "error": "Nothing pasted"}), 400

    try:
        if "PHPSESSID" in raw:
            m = _re.search(r"PHPSESSID=([0-9a-fA-F_]+)", raw)
            phpsessid = m.group(1) if m else raw.split(";")[0].strip()
            if not phpsessid or "=" in phpsessid:
                return jsonify({"success": False, "error": "Could not find PHPSESSID in the provided cookie"}), 400
            session = _pixiv_session(phpsessid)
            verifier = _base64.urlsafe_b64encode(_secrets.token_bytes(64)).rstrip(b"=").decode()
            challenge = _base64.urlsafe_b64encode(
                _hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            state = _secrets.token_urlsafe(16)

            login_url = "https://app-api.pixiv.net/web/v1/login"
            params = {"client": "pixiv-android", "code_challenge": challenge,
                      "code_challenge_method": "S256", "state": state}
            resp = session.get(login_url, params=params, timeout=30, allow_redirects=True)

            code = None
            for r in [resp, *resp.history]:
                loc = r.headers.get("Location", "") or r.url
                cm = _re.search(r"[?&]code=([^&#]+)", loc)
                if cm:
                    code = cm.group(1)
                    break
            if not code:
                cm = _re.search(r"[?&]code=([^&#]+)", resp.text)
                code = cm.group(1) if cm else None
            if not code:
                return jsonify({"success": False, "error": "Login with this cookie failed (no auth code returned). The cookie may be expired — log in to pixiv.net again and copy a fresh PHPSESSID."}), 400
        else:
            cm = _re.search(r"[?&]code=([^&#]+)", raw)
            if cm:
                code = urllib.parse.unquote(cm.group(1))
            elif " " in raw or raw.startswith("http"):
                return jsonify({"success": False, "error": "No code= found — paste the 'code' value (or the full callback URL) of the last 'callback?state=...' Network entry."}), 400
            else:
                code = raw
            verifier = _PIXIV_OAUTH["verifier"]
            if not verifier:
                return jsonify({"success": False, "error": "No login URL started — click 'Get login URL' in Settings → Pixiv first (your code must match its code_challenge)."}), 400
            session = _pixiv_session()

        refresh_token, err = _pixiv_token_post(session, code, verifier)
        if err:
            return jsonify({"success": False, "error": err}), 400
        if not refresh_token:
            return jsonify({"success": False, "error": "Token exchange returned no refresh token"}), 400

        data = {**settings.load_api_settings(), "pixiv_refresh_token": refresh_token}
        if "PHPSESSID" in raw:
            data["pixiv_cookie"] = raw
        settings.save_api_settings(data)
        return jsonify({"success": True, "refresh_token": refresh_token})
    except Exception as e:
        print("Pixiv auth error:", e)
        return jsonify({"success": False, "error": "pixiv auth failed"}), 500

@app.route("/api/tags/zerochan", methods=["POST"])
def get_zerochan_suggestions():
    data = request.json or {}
    query = (data.get("query", "") or "").strip()
    if len(query) < 2: return jsonify(_merge_learned_and_online("zero", query, []))
    cleaned = []
    try:
        session = get_session("zero", data.get("net_config", {}))
        session.headers.update({"X-Requested-With": "XMLHttpRequest", "Referer": "https://www.zerochan.net/"})
        resp = session.get("https://www.zerochan.net/suggest", params={"q": query}, timeout=5)
        if resp.status_code == 200:
            try:
                if "{" in resp.text or "[" in resp.text:
                    sugs = resp.json()
                else:
                    sugs = [s.strip() for s in resp.text.splitlines() if s.strip()]
            except Exception:
                sugs = [s.strip() for s in resp.text.splitlines() if s.strip()]
            for s in sugs:
                if isinstance(s, dict):
                    for key in ("value", "name", "tag", "title", "label"):
                        val = s.get(key)
                        if isinstance(val, str) and val.strip():
                            cleaned.append(val.split('|')[0].strip())
                            break
                elif isinstance(s, str) and s.strip():
                    cleaned.append(s.split('|')[0].strip())
            cleaned = [c for c in dict.fromkeys(cleaned) if c]
    except Exception: pass
    return jsonify(_merge_learned_and_online("zero", query, cleaned))

@app.route("/api/tags/safe", methods=["POST"])
def get_safe_suggestions():
    data = request.json or {}
    query = (data.get("query", "") or "").lower().strip().replace(" ", "_")
    if len(query) < 2: return jsonify(_merge_learned_and_online("safe", query, []))
    names = []
    try:
        session = get_session("safe", data.get("net_config", {}))
        live = _live_tag_suggest(
            session, "https://safebooru.org/autocomplete.php", params={"q": query})
        if live: return jsonify(_merge_learned_and_online("safe", query, live))
    except Exception: pass
    try:
        session = get_session("safe", data.get("net_config", {}))
        resp = session.get("https://safebooru.org/index.php",
                           params={"page": "dapi", "s": "tag", "q": "index",
                                   "name_pattern": query + "%", "orderby": "count",
                                   "order": "DESC", "limit": 50, "json": 1},
                           timeout=5)
        if resp.status_code == 200:
            try:
                payload = resp.json()
                items = payload.get("tag", payload) if isinstance(payload, dict) else payload
                scored = []
                for t in items:
                    if not isinstance(t, dict) or not t.get("name"):
                        continue
                    try:
                        c = int(t.get("count", t.get("post_count", 0)) or 0)
                    except (TypeError, ValueError):
                        c = 0
                    scored.append((html.unescape(t["name"]), c))
                names = [n for n, _ in sorted(scored, key=lambda nc: -nc[1])]
            except Exception:
                import xml.etree.ElementTree as _et
                try:
                    root = _et.fromstring(resp.text)
                    names = [(html.unescape(el.get("name", "")), int(el.get("count", 0) or 0))
                             for el in root.iter("tag") if el.get("name")]
                    names = [n for n, _ in sorted(names, key=lambda nc: -nc[1])]
                except Exception:
                    names = []
            names = [n for n in names if n.lower().startswith(query)]
    except Exception: pass
    return jsonify(_merge_learned_and_online("safe", query, names))

@app.route("/api/tags/rule34", methods=["POST"])
def get_rule34_suggestions():
    data = request.json or {}
    query = (data.get("query", "") or "").strip()
    if len(query) < 2: return jsonify(_merge_learned_and_online("rule34", query, []))
    try:
        session = get_session("rule34", data.get("net_config", {}))
        resp = session.get("https://api.rule34.xxx/autocomplete.php", params={"q": query}, timeout=3)
        if resp.status_code == 200:
            live = [item.get("value") for item in resp.json() if isinstance(item, dict) and "value" in item]
            if live: return jsonify(_merge_learned_and_online("rule34", query, live))
    except Exception: pass
    try:
        session = get_session("rule34", data.get("net_config", {}))
        resp = session.get("https://gelbooru.com/index.php",
                           params={"page": "autocomplete2", "term": query,
                                   "type": "tag_query", "limit": 20}, timeout=5)
        if resp.status_code == 200:
            live = [item.get("value") for item in resp.json() if isinstance(item, dict) and "value" in item]
            if live: return jsonify(_merge_learned_and_online("rule34", query, live))
    except Exception: pass
    return jsonify(_merge_learned_and_online("rule34", query, []))

@app.route("/api/tags/zerochan/subtags", methods=["POST"])
def get_zerochan_subtags():
    """Sub-tag boxes (outfits etc.) from a Zerochan tag page carousel."""
    from workers.zerochan import parse_zerochan_subtags
    data = request.json or {}
    tag = (data.get("tag", "") or "").strip().lstrip("-")
    if not tag:
        return jsonify([])
    try:
        session = get_session("zero", data.get("net_config", {}))
        session.headers.update({"X-Requested-With": "XMLHttpRequest", "Referer": "https://www.zerochan.net/"})
        resp = session.get("https://www.zerochan.net/" + urllib.parse.quote_plus(tag), timeout=10)
        if resp.status_code == 200:
            return jsonify(parse_zerochan_subtags(resp.text)[:30])
    except Exception: pass
    return jsonify([])

@app.route("/api/tags/anime_dl/subtags", methods=["POST"])
def get_anime_dl_subtags():
    """Child tags via api.anime-pictures.net: resolve tag id, then /children."""
    from curl_cffi import requests as curl_requests
    data = request.json or {}
    tag = (data.get("tag", "") or "").strip().lower()
    if not tag:
        return jsonify([])
    try:
        net = data.get("net_config", {}) or {}
        s = curl_requests.Session(impersonate="chrome131")
        if net.get("use_proxy") and net.get("proxy_url"):
            s.proxies = {"http": net["proxy_url"], "https": net["proxy_url"]}
        s.cookies.set("sitelang", "en", domain=".anime-pictures.net")
        r = s.get("https://api.anime-pictures.net/api/v3/tags", params={"tag": tag, "lang": "en"}, timeout=20)
        if r.status_code != 200:
            return jsonify([])
        hits = [t for t in r.json().get("tags", []) if isinstance(t, dict) and str(t.get("tag", "")).lower() == tag]
        if not hits:
            return jsonify([])
        r2 = s.get(f"https://api.anime-pictures.net/api/v3/tags/{hits[0]['id']}/children", params={"lang": "en"}, timeout=20)
        if r2.status_code != 200:
            return jsonify([])
        kind: dict = {1: "character", 4: "artist", 5: "copyright", 7: "metadata"}
        out = []
        for t in r2.json().get("tags", []):
            if not isinstance(t, dict) or not t.get("tag"):
                continue
            out.append({"name": t["tag"], "count": t.get("num_pub", t.get("num", 0)),
                        "kind": kind.get(t.get("type"), "tag"), "id": t.get("id")})
        return jsonify(out)
    except Exception:
        return jsonify([])

@app.route("/api/tags/yande", methods=["POST"])
def get_yande_suggestions():
    data = request.json or {}
    query = (data.get("query", "") or "").lower().strip().replace(" ", "_")
    if len(query) < 2: return jsonify(_merge_learned_and_online("yande", query, []))
    names = []
    try:
        session = get_session("yande", data.get("net_config", {}))
        resp = session.get("https://yande.re/tag.json",
                           params={"name": query + "*", "order": "count", "limit": 20},
                           timeout=5)
        if resp.status_code == 200:
            payload = resp.json()
            items = payload if isinstance(payload, list) else payload.get("tags", [])
            names = [t.get("name") for t in items
                     if isinstance(t, dict) and t.get("name")
                     and str(t["name"]).lower().startswith(query)]
    except Exception: pass
    return jsonify(_merge_learned_and_online("yande", query, names))

@app.route("/api/tags/kona", methods=["POST"])
def get_kona_suggestions():
    data = request.json or {}
    query = (data.get("query", "") or "").lower().strip().replace(" ", "_")
    if len(query) < 2: return jsonify(_merge_learned_and_online("kona", query, []))
    live = []
    try:
        session = get_session("kona", data.get("net_config", {}))
        live = _live_tag_suggest(
            session, "https://konachan.com/tag.json",
            params={"name": query + "*", "limit": 50, "order": "count"})
    except Exception: pass
    return jsonify(_merge_learned_and_online("kona", query, live))

@app.route("/api/tags/dan/subtags", methods=["POST"])
def get_dan_subtags():
    """Related + wiki-linked tags from danbooru's related_tag endpoint."""
    data = request.json or {}
    tag = (data.get("tag", "") or "").strip().lstrip("-")
    if not tag:
        return jsonify([])
    try:
        session = get_session("dan", data.get("net_config", {}))
        _login, _key = os.environ.get("DANBOORU_LOGIN", ""), os.environ.get("DANBOORU_API_KEY", "")
        auth = (_login, _key) if _login and _key else None
        resp = session.get("https://danbooru.donmai.us/related_tag.json",
                           params={"query": tag}, auth=auth, timeout=8)
        if resp.status_code != 200:
            return jsonify([])
        payload = resp.json()
        seen = {}
        wiki = payload.get("wiki_page_tags", []) if isinstance(payload, dict) else []
        for t in wiki:
            if isinstance(t, dict) and t.get("name"):
                seen.setdefault(t["name"], t.get("post_count", 0))
        for item in payload.get("related_tags", []) if isinstance(payload, dict) else []:
            if isinstance(item, (list, tuple)) and len(item) >= 1 and item[0]:
                seen.setdefault(str(item[0]), item[1] if len(item) > 1 else 0)
            elif isinstance(item, dict) and item.get("name"):
                seen.setdefault(item["name"], item.get("post_count", 0))
        out = [{"tag": n, "count": c} for n, c in seen.items()
               if n.lower() != tag.lower()][:15]
        return jsonify(out)
    except Exception:
        return jsonify([])

@app.route("/api/tags/dan", methods=["POST"])
def get_dan_suggestions():
    data = request.json or {}
    query = (data.get("query", "") or "").lower().strip()
    if len(query) < 2: return jsonify(_merge_learned_and_online("dan", query, []))
    names = []
    try:
        session = get_session("dan", data.get("net_config", {}))
        auth = None
        _login, _key = os.environ.get("DANBOORU_LOGIN", ""), os.environ.get("DANBOORU_API_KEY", "")
        if _login and _key:
            auth = (_login, _key)
        resp = session.get("https://danbooru.donmai.us/autocomplete.json",
                           params={"search[query]": query + "*", "search[type]": "tag_query"},
                           auth=auth, timeout=5)
        if resp.status_code == 200:
            for t in resp.json():
                if isinstance(t, dict) and t.get("value"):
                    names.append(html.unescape(t["value"]))
                elif isinstance(t, str) and t.strip():
                    names.append(html.unescape(t.strip()))
            names = list(dict.fromkeys(names))[:20]
    except Exception: pass
    return jsonify(_merge_learned_and_online("dan", query, names))

@app.route("/api/tags/sankaku", methods=["POST"])
def get_sankaku_suggestions():
    data = request.json or {}
    query = (data.get("query", "") or "").lower().strip()
    if len(query) < 2: return jsonify(_merge_learned_and_online("sankaku", query, []))
    names = []
    try:
        session = get_session("sankaku", data.get("net_config", {}))
        resp = session.get("https://sankakuapi.com/tags/autosuggestCreating",
                           params={"lang": "en", "tag": query, "show_meta": 1,
                                   "target": "post", "show_rating": "true"},
                           timeout=5)
        if resp.status_code == 200:
            payload = resp.json()
            items = payload if isinstance(payload, list) else payload.get("tags", [])
            names = [t.get("tagName") or t.get("name") for t in items
                     if isinstance(t, dict) and (t.get("tagName") or t.get("name"))]
            names = [n for n in dict.fromkeys(names) if n and not n.endswith(",")]
    except Exception: pass
    if not names:
        try:
            session = get_session("sankaku", data.get("net_config", {}))
            names = _live_tag_suggest(
                session, "https://capi-v2.sankakucomplex.com/autocomplete",
                params={"tag": query})
        except Exception: pass
    return jsonify(_merge_learned_and_online("sankaku", query, names))

@app.route("/api/tags/gelbooru", methods=["POST"])
def get_gelbooru_suggestions():
    data = request.json or {}
    query = (data.get("query", "") or "").lower().strip().replace(" ", "_")
    if len(query) < 2: return jsonify(_merge_learned_and_online("gelbooru", query, []))
    names = []
    try:
        session = get_session("gelbooru", data.get("net_config", {}))
        params = {"page": "dapi", "s": "tag", "q": "index",
                  "name_pattern": query + "%", "orderby": "count",
                  "order": "DESC", "limit": 20, "json": 1}
        api_key = os.getenv("GELBOORU_API_KEY", "")
        user_id = os.getenv("GELBOORU_USER_ID", "")
        if api_key and user_id:
            params["api_key"] = api_key
            params["user_id"] = user_id
        resp = session.get("https://gelbooru.com/index.php", params=params, timeout=5)
        if resp.status_code == 200:
            data = resp.json()
            tags = data.get("tag", data) if isinstance(data, dict) else data
            names = [html.unescape(t["name"]) for t in tags if isinstance(t, dict) and t.get("name")]
    except Exception: pass
    return jsonify(_merge_learned_and_online("gelbooru", query, names))

@app.route("/api/tags/anime_dl", methods=["POST"])
def get_anime_dl_suggestions():
    data = request.json or {}
    query = (data.get("query", "") or "").strip()
    if len(query) < 1: return jsonify(_merge_learned_and_online("anime_dl", query, []))
    names = []
    try:
        from curl_cffi import requests as curl_requests
        net = data.get("net_config", {}) or {}
        s = curl_requests.Session(impersonate="chrome131")
        if net.get("use_proxy") and net.get("proxy_url"):
            s.proxies = {"http": net["proxy_url"], "https": net["proxy_url"]}
        s.cookies.set("sitelang", "en", domain=".anime-pictures.net")
        r = s.get("https://api.anime-pictures.net/api/v3/tags:autocomplete",
                  params={"tag": query, "lang": "en"}, timeout=10)
        if r.status_code == 200:
            items = r.json().get("tags", [])
            scored = []
            for t in items:
                if not isinstance(t, dict) or not t.get("t"):
                    continue
                try:
                    c = int(t.get("c", 0) or 0)
                except (TypeError, ValueError):
                    c = 0
                scored.append((t["t"], c))
            ql = query.lower()
            names = ([n for n, _ in sorted(((n, c) for n, c in scored if n.lower().startswith(ql)), key=lambda nc: -nc[1])]
                     + [n for n, _ in sorted(((n, c) for n, c in scored if not n.lower().startswith(ql)), key=lambda nc: -nc[1])])
    except Exception: pass
    return jsonify(_merge_learned_and_online("anime_dl", query, names))

@app.route("/api/tags/eshuushuu", methods=["POST"])
def get_eshuushuu_suggestions():
    data = request.json or {}
    query = (data.get("query", "") or "").lower().strip()
    if len(query) < 2: return jsonify([])
    try:
        session = get_session("eshuushuu", data.get("net_config", {}))
        resp = session.get("https://e-shuushuu.net/api/v1/search",
                           params={"q": query, "limit": 25}, timeout=8)
        if resp.status_code == 200:
            payload = resp.json()
            items = payload.get("hits", payload) if isinstance(payload, dict) else payload
            # ponytail: typed objects, not bare names — same title can be an
            # artist, a character and a general tag at once; the UI colors rows
            # by type so identical titles stay distinguishable
            out = []
            for t in items:
                if not isinstance(t, dict):
                    continue
                title = t.get("title") or t.get("name")
                if not title:
                    continue
                try:
                    ttype = int(t.get("type", 0))
                except (TypeError, ValueError):
                    ttype = 0
                out.append({"title": title, "type": ttype})
            if out: return jsonify(out[:50])
    except Exception:
        pass
    return jsonify([])

@app.route("/api/tags/nekosapi", methods=["POST"])
def get_nekosapi_suggestions():
    data = request.json or {}
    query = (data.get("query", "") or "").lower()
    live = _refresh_nekosapi_live_tags(data.get("net_config", {}))
    # no query = the tag dropdown wants the whole vocabulary (~50 tags)
    if len(query) < 2:
        return jsonify(live)
    out = [t for t in live if t.lower().startswith(query)]
    return jsonify(out[:50])

_nekosapi_live_cache = {"tags": [], "at": 0.0}
_nekosapi_refreshing = False

def _harvest_nekosapi_tags(now, disk):
    session = get_session("nekosapi", {})
    seen = list(disk)
    for offset in (0, 100, 200, 300, 400):
        resp = session.get("https://api.nekosapi.com/v4/images",
                           params={"limit": 100, "offset": offset}, timeout=10)
        if resp.status_code != 200:
            break
        items = resp.json().get("items", [])
        if not items:
            break
        for im in items:
            for t in im.get("tags", []) or []:
                if t and t not in seen:
                    seen.append(t)
    if seen:
        try:
            import json as _json
            with open(os.path.join(DATABASE_DIR, "nekosapi_live_tags.json"),
                      "w", encoding="utf-8") as f:
                _json.dump({"tags": seen, "at": now}, f)
        except Exception:
            pass
        _nekosapi_live_cache.update(tags=seen, at=now)

def _refresh_nekosapi_live_tags(net_config):
    # ponytail: no tag catalogue endpoint exists, so harvest the
    # vocabulary from browsed images instead, refreshed daily
    import time as _time
    now = _time.time()
    if _nekosapi_live_cache["tags"] and now - _nekosapi_live_cache["at"] < 86400:
        return _nekosapi_live_cache["tags"]
    try:
        import json as _json
        with open(os.path.join(DATABASE_DIR, "nekosapi_live_tags.json"),
                  "r", encoding="utf-8") as f:
            saved = _json.load(f)
        disk = saved.get("tags", []) or []
        if disk and now - float(saved.get("at", 0)) < 86400:
            _nekosapi_live_cache.update(tags=disk, at=now)
            return disk
    except Exception:
        disk = []
    # the harvest is 5 blocking HTTP pages — never hold the request thread
    # for that; serve yesterday's vocabulary and refresh in the background
    global _nekosapi_refreshing
    if not _nekosapi_refreshing:
        _nekosapi_refreshing = True

        def _bg():
            global _nekosapi_refreshing
            try:
                _harvest_nekosapi_tags(now, disk)
            finally:
                _nekosapi_refreshing = False

        threading.Thread(target=_bg, daemon=True).start()
    return disk

@app.route("/api/tags/nekosbest", methods=["POST"])
def get_nekosbest_endpoints():
    data = request.json or {}
    return jsonify(_refresh_nekosbest_endpoints(data.get("net_config", {})))

_nekosbest_eps_cache = {"eps": {}, "at": 0.0}

def _refresh_nekosbest_endpoints(net_config):
    # /endpoints is the API's own category catalogue — daily refresh like nekosapi
    import time as _time
    now = _time.time()
    if _nekosbest_eps_cache["eps"] and now - _nekosbest_eps_cache["at"] < 86400:
        return _nekosbest_eps_cache["eps"]
    eps_file = os.path.join(DATABASE_DIR, "nekosbest_endpoints.json")
    disk = {}
    try:
        import json as _json
        with open(eps_file, "r", encoding="utf-8") as f:
            saved = _json.load(f)
        disk = saved.get("eps", {}) or {}
        if disk and now - float(saved.get("at", 0)) < 86400:
            _nekosbest_eps_cache.update(eps=disk, at=now)
            return disk
    except Exception:
        pass
    try:
        session = get_session("neko", net_config or {})
        # nekos.best Cloudflare-blocks bare Mozilla — same UA the worker sends
        session.headers.update({"User-Agent": "Rems_Dl/5.0 (by RemLover on GitHub)"})
        resp = session.get("https://nekos.best/api/v2/endpoints", timeout=10)
        if resp.status_code == 200:
            raw = resp.json() or {}
            eps = {k: str((v or {}).get("format", "png")).lower()
                   for k, v in raw.items() if isinstance(k, str)}
            if eps:
                try:
                    import json as _json
                    with open(eps_file, "w", encoding="utf-8") as f:
                        _json.dump({"eps": eps, "at": now}, f)
                except Exception:
                    pass
                _nekosbest_eps_cache.update(eps=eps, at=now)
                return eps
    except Exception:
        pass
    return disk

_nekosia_tags_cache = {"tags": [], "at": 0}

@app.route("/api/tags/nekosia", methods=["POST"])
def get_nekosia_suggestions():
    import time as _time
    data = request.json or {}
    query = (data.get("query", "") or "").lower().strip()
    if len(query) < 2: return jsonify([])
    # ponytail: /tags has no search param — fetch all once/hour, filter here
    if not _nekosia_tags_cache["tags"] or _time.time() - _nekosia_tags_cache["at"] > 3600:
        try:
            session = get_session("nekosia", data.get("net_config", {}))
            resp = session.get("https://api.nekosia.cat/api/v1/tags", timeout=10)
            if resp.status_code == 200:
                tags = resp.json().get("tags", [])
                _nekosia_tags_cache["tags"] = [t for t in tags if isinstance(t, str)]
                _nekosia_tags_cache["at"] = _time.time()
        except Exception: pass
    live = [t for t in _nekosia_tags_cache["tags"] if t.lower().startswith(query)][:50]
    return jsonify(live)

@app.route("/api/tags/gsbooru", methods=["POST"])
def get_gsbooru_suggestions():
    data = request.json or {}
    query = (data.get("query", "") or "").lower().strip()
    if len(query) < 2: return jsonify(_merge_learned_and_online("gsbooru", query, []))
    names = []
    try:
        session = get_session("gsbooru", data.get("net_config", {}))
        resp = session.get(
            "https://gsbooru.org/api/tags",
            # prefix match, not substring: "*ram*" matches "frame"/"scaramouche"
            params={"tag_string": f"{query}*", "limit": 10, "sort": "post_count"},
            headers={"Authorization": f"Bearer {os.getenv('GSBOORU_API_KEY', '')}"},
            timeout=8)
        if resp.status_code == 200:
            items = resp.json().get("tags", [])
            names = [t.get("name") for t in items
                     if isinstance(t, dict) and t.get("name")]
    except Exception: pass
    return jsonify(_merge_learned_and_online("gsbooru", query, names))

# --- TAG HISTORY & FAVORITES API ---
@app.route("/api/history", methods=["GET"])
def get_tag_history(): return jsonify(DatabaseManager.load_tag_history())

@app.route("/api/history/clear", methods=["POST"])
def clear_tag_history():
    DatabaseManager.clear_tag_history()
    return jsonify({"success": True})

@app.route("/api/history/remove", methods=["POST"])
def remove_tag_history():
    data = request.json or {}
    if not data.get("site") or not data.get("tag"):
        return jsonify({"error": "site and tag required"}), 400
    DatabaseManager.remove_tag_history(data["site"], data["tag"], data.get("rating"))
    return jsonify({"success": True})

# --- DOWNLOAD PLANNING LIST API ---
@app.route("/api/planning", methods=["GET"])
def get_planning_list():
    entries = [e for e in DatabaseManager.load_planning_list()
               if isinstance(e, dict) and e.get("id")]
    return jsonify({"entries": entries, "sites": SITE_ORDER, "default_site": DEFAULT_SITE})

@app.route("/api/planning/add", methods=["POST"])
def add_planning_entry():
    data = request.json or {}
    site = str(data.get("site") or "").strip().lower()
    tags = str(data.get("tags") or "").strip()
    if not site:
        return jsonify({"error": "site required"}), 400
    if not tags:
        return jsonify({"error": "tags required"}), 400
    if site not in SITE_ALIASES:
        return jsonify({"error": f"unknown site '{site}'"}), 400
    entry = DatabaseManager.add_planning_entry(
        site, tags, str(data.get("rating") or "").strip(), str(data.get("note") or ""))
    if entry is None:
        return jsonify({"error": "an identical entry is already in the list", "duplicate": True}), 409
    return jsonify({"success": True, "entry": entry})

@app.route("/api/planning/update", methods=["POST"])
def update_planning_entry():
    data = request.json or {}
    entry_id = data.get("id")
    if not entry_id:
        return jsonify({"error": "id required"}), 400
    patch = {}
    for field in ("site", "tags", "rating", "note"):
        if field in data and isinstance(data[field], str):
            value = data[field].strip()
            if field == "site" and value and value not in SITE_ALIASES:
                return jsonify({"error": f"unknown site '{value}'"}), 400
            if field in ("tags", "note") and len(value) > 500:
                return jsonify({"error": f"{field} too long (max 500)"}), 400
            patch[field] = value
    if "completed" in data:
        patch["completed"] = bool(data["completed"])
    entry = DatabaseManager.update_planning_entry(entry_id, patch)
    if entry is None:
        return jsonify({"error": "entry not found or empty fields"}), 404
    return jsonify({"success": True, "entry": entry})

@app.route("/api/planning/remove", methods=["POST"])
def remove_planning_entry():
    data = request.json or {}
    if not data.get("id"):
        return jsonify({"error": "id required"}), 400
    if not DatabaseManager.remove_planning_entry(data["id"]):
        return jsonify({"error": "entry not found"}), 404
    return jsonify({"success": True})

@app.route("/api/planning/clear", methods=["POST"])
def clear_planning_entries():
    mode = ((request.json or {}).get("mode") or "all")
    if mode not in ("all", "completed", "duplicates"):
        return jsonify({"error": "mode must be 'all', 'completed' or 'duplicates'"}), 400
    removed = DatabaseManager.clear_planning_list(mode)
    return jsonify({"success": True, "removed": removed})

@app.route("/api/planning/normalize", methods=["POST"])
def normalize_planning_text():
    text = (request.json or {}).get("text")
    if text is None or not str(text).strip():
        return jsonify({"error": "text required"}), 400
    rows = normalize_bulk_text(str(text), existing=DatabaseManager.load_planning_list())
    return jsonify({"rows": rows, "sites": SITE_ORDER, "default_site": DEFAULT_SITE})

@app.route("/api/planning/import", methods=["POST"])
def import_planning_rows():
    data = request.json or {}
    rows = data.get("rows") or []
    if not isinstance(rows, list) or not rows:
        return jsonify({"error": "rows required"}), 400
    added = skipped = 0
    # when the sort is by row index, the app displays newest entries first,
    # so the paste order becomes the display order
    for row in reversed(rows):
        if not isinstance(row, dict):
            skipped += 1
            continue
        site = str(row.get("site") or "").strip().lower()
        tags = str(row.get("tags") or "").strip()
        if site not in SITE_ALIASES or not tags or len(tags) > 500:
            skipped += 1
            continue
        entry = DatabaseManager.add_planning_entry(
            site, tags, str(row.get("rating") or "").strip(), str(row.get("note") or ""))
        if entry is None:
            skipped += 1  # exact duplicate of an existing entry
        else:
            added += 1
    return jsonify({"success": True, "added": added, "skipped": skipped})

@app.route("/api/image_history", methods=["GET"])
def get_image_history():
    def _num(v, cast: type = int):
        try:
            return cast(v)
        except (TypeError, ValueError):
            return None
    limit = _num(request.args.get("limit"))
    if limit and limit > 0:
        # paged read for the History tab: 22k rows = 14MB + seconds of
        # jsonify/parse on every tab open; the archive renders 30 at a time
        try:
            from_ts = _num(request.args.get("from_ts"), float)
            to_ts = _num(request.args.get("to_ts"), float)
        except Exception:
            from_ts = to_ts = None
        # terms arrive underscore-normalized from the client, but re-normalize
        # here so raw q reuse (viewer/bookmarks) matches the same haystack
        terms = [t.lower().replace("_", " ").replace('"', "") for t in (request.args.get("q") or "").split() if t]
        hist, total = DatabaseManager.image_history_page(
            min(limit, 500), max(0, _num(request.args.get("offset")) or 0),
            terms, from_ts, to_ts)
        _enrich_image_history(hist)
        resp = jsonify(hist)
        resp.headers["X-Total-Count"] = str(total)
        return resp
    hist = DatabaseManager.load_image_history()
    _enrich_image_history(hist)
    return jsonify(hist)


@app.route("/api/image_history/lookup", methods=["GET"])
def lookup_image_history():
    """One history row by identity for the viewer's tag box — an indexed
    per-image read (~ms) instead of the full-history refetch, so tags land
    the instant a log/history card is opened."""
    filename = (request.args.get("filename") or "").strip()[:300]
    filepath = (request.args.get("filepath") or "").strip()[:1000] or None
    if not filename and not filepath:
        return jsonify({})
    row = DatabaseManager.image_history_get(filename or None, filepath)
    if row:
        # enrich replaces list elements with new dicts — return the enriched one
        hist = [row]
        _enrich_image_history(hist)
        row = hist[0]
    return jsonify(row or {})


def _enrich_image_history(hist):
    try:
        # favourite + dims come from the resident gallery's canonical-path
        # index (by_path, built once per load by _reindex_gallery_locked) —
        # rebuilding it here cost ~30k realpath syscalls per viewer open
        by_path = shared._gallery_cache.get("by_path") or {}
        for i, h in enumerate(hist):
            key = shared.gallery_path_key(h.get("filepath"),
                                          master_root=MASTER_FOLDER)
            rec = by_path.get(key)
            hist[i] = {**h, "favourite": bool(rec and rec.get("favourite"))}
            if rec and rec.get("width") and rec["width"] > 0 \
                    and rec.get("height") and rec["height"] > 0:
                hist[i]["width"] = int(rec["width"])
                hist[i]["height"] = int(rec["height"])
    except Exception:
        pass
    # old entries predate downloaded_at — approximate with the file's mtime
    for h in hist:
        if not h.get("downloaded_at"):
            fp = h.get("filepath")
            if not fp:
                h["downloaded_at"] = 0
                continue
            key = ("hist", fp, h.get("filename"))
            ts = _TS_CACHE.get(key)
            if ts is None:
                try:
                    ts = os.path.getmtime(os.path.join(MASTER_FOLDER, fp))
                except OSError:
                    ts = 0
                _TS_CACHE[key] = ts
            h["downloaded_at"] = ts

@app.route("/api/image_history/clear", methods=["POST"])
def clear_image_history():
    DatabaseManager.clear_image_history()
    return jsonify({"success": True})

@app.route("/api/image_history/remove", methods=["POST"])
def remove_image_history():
    data = request.json or {}
    history_id = data.get("history_id")
    filepath = data.get("filepath")
    filename = data.get("filename")
    if history_id is not None:
        try:
            removed = DatabaseManager.remove_image_history_by_id(int(history_id))
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "invalid history_id"}), 400
    elif filepath:
        removed = DatabaseManager.remove_image_history_by_filepath(filepath)
    elif filename:
        # A basename is not a stable identity. Keep the legacy API usable only
        # when it resolves to exactly one history row.
        if DatabaseManager.count_image_history_by_filename(filename) > 1:
            return jsonify({"success": False,
                            "error": "filename is ambiguous; history_id or filepath required"}), 409
        removed = DatabaseManager.remove_image_history(filename)
    else:
        return jsonify({"success": False, "error": "history_id or filepath required"}), 400
    return jsonify({"success": bool(removed), "removed": removed})

@app.route("/api/favorites", methods=["GET", "POST"])
def manage_favorites():
    if request.method == "POST":
        data = request.json or {}
        favs = DatabaseManager.toggle_favorite(data.get("site"), data.get("tag"))
        return jsonify({"success": True, "favorites": favs})
    return jsonify(DatabaseManager.load_favorites())


EXTENSIONS_IMAGE = {'.jxl','.jpg','.jpeg','.png','.webp','.gif','.bmp','.tiff','.tif'}
EXTENSIONS_VIDEO = {'.mp4','.webm','.mov','.avi','.mkv'}

def _walk_filepaths():
    cache = {}
    by_name = {}
    paths = set()   # exact stored strings seen this walk — see get_gallery
    # Master first; path keys are authoritative, while bare-name entries are
    # retained only as compatibility hints for old rows without a filepath.
    roots = [os.path.realpath(MASTER_FOLDER)] + _gallery_roots()
    for root_index, walk_root in enumerate(roots):
        for root, _, files in os.walk(walk_root):
            for fn in files:
                ext = os.path.splitext(fn)[1].lower()
                if ext not in EXTENSIONS_IMAGE and ext not in EXTENSIONS_VIDEO:
                    continue
                full = os.path.join(root, fn)
                if root_index == 0:
                    stored = os.path.relpath(full, MASTER_FOLDER)
                else:
                    # Preserve the historical absolute-path form for external
                    # roots in this cache; the scan writes .gallery_roots URLs.
                    stored = full
                    # rows store the symlink-alias form — seed it too so the
                    # fix-up set-membership skip also covers external rows
                    paths.add("/".join([
                        _ROOTS_LINK_DIR, _root_key(walk_root),
                        os.path.relpath(full, walk_root).replace("\\", "/")]))
                key = shared.gallery_path_key(full)
                if key:
                    cache["__path__:" + key] = stored
                paths.add(stored)
                by_name.setdefault(fn, []).append(stored)
                cache.setdefault(fn, stored)
    cache["__by_name__"] = by_name
    cache["__paths__"] = paths
    _fp_cache["data"] = cache
    _fp_cache["at"] = time.time()
    return cache


def _filepath_cache_lookup(fp_cache, img):
    """Resolve by canonical path first; only use basename for legacy rows."""
    if not fp_cache:
        return None
    filepath = img.get("filepath")
    key = shared.gallery_path_key(filepath, master_root=MASTER_FOLDER) if filepath else None
    if key:
        cached = fp_cache.get("__path__:" + key)
        if cached:
            return cached
    candidates = fp_cache.get("__by_name__", {}).get(img.get("filename"), [])
    # A moved legacy row can be adopted by basename only when exactly one
    # candidate exists. Multiple equal names are intentionally ambiguous.
    if len(candidates) == 1:
        return candidates[0]
    if not filepath:
        return fp_cache.get(img.get("filename", ""))
    return None

_fp_refreshing = False

def _build_filepath_cache(force=False):
    global _fp_refreshing
    data = _fp_cache["data"]
    if force or data is None:
        return _walk_filepaths()          # cold start: must walk once
    # TTL expired: serve the stale copy right here — re-walking a 21k-file
    # library inside the request blocks /api/gallery behind it every 30s
    # Downloads update paths constantly; keep serving the stale cache instead
    # of re-walking the whole tree between batches.
    if (time.time() - _fp_cache["at"] >= _FP_CACHE_TTL and not _fp_refreshing
            and not ACTIVE_JOBS):
        _fp_refreshing = True
        def _bg():
            global _fp_refreshing
            try:
                cache = _walk_filepaths()
                _auto_cull_gallery(cache.get("__paths__"))
            finally:
                _fp_refreshing = False
        threading.Thread(target=_bg, daemon=True).start()
    return data                           # fresh or stale: never block the request


def _auto_cull_gallery(known_paths=None):
    """Piggyback the TTL filepath refresh: prune gallery rows whose file
    disappeared outside the app (manual cleanup, external delete) so stale
    cards melt out within one TTL instead of waiting for a manual rescan.
    `known_paths` is the walk that just finished — present files need no stat."""
    try:
        with shared._GALLERY_LOCK:
            gallery = shared.load_gallery()
            removed_names = _prune_dead_gallery_entries(gallery, known_paths)
            if removed_names:
                shared.save_gallery(gallery)
    except Exception as e:
        print("Auto-cull error:", e)
        return
    if not removed_names:
        return
    # no _invalidate_fp_cache() here: the piggyback _bg run just rebuilt the
    # cache via _walk_filepaths(), and pruning rows never moves files —
    # invalidating threw away the fresh data and forced the next request
    # into a synchronous full-tree walk
    for item in removed_names:
        socketio.emit("image_deleted", item)
    socketio.emit("gallery_rescan_done", {
        "success": True, "startup": True, "added": 0,
        "removed_entries": len(removed_names), "removed_records": 0})

# ponytail: precomputed sort keys — stale if a file's mtime changes (or the
# master folder switches), only ever used for ordering, never for display
_TS_CACHE = {}

def _image_timestamp(img):
    key = (img.get("filepath", ""), img.get("downloaded_at", ""))
    ts = _TS_CACHE.get(key)
    if ts is not None:
        return ts
    dt = img.get("downloaded_at", "")
    if dt:
        try:
            ts = datetime.fromisoformat(dt).timestamp()
        except Exception:
            ts = 0
    else:
        ts = 0
        fp = img.get("filepath", "")
        if fp:
            full = os.path.join(MASTER_FOLDER, fp)
            if os.path.exists(full):
                ts = os.path.getmtime(full)
    _TS_CACHE[key] = ts
    if len(_TS_CACHE) > 20000:
        # A full clear drops the whole library's keys once the cache passes the
        # library size; evict only the oldest key so sorts stay warm.
        _TS_CACHE.pop(next(iter(_TS_CACHE)), None)
    return ts


def _apply_gallery_filters(images, keep_ids, site_filters, fav_only, type_filters, rating_filters, ts_range=None):
    def _get_all_tags(img):
        tags = img.get("tags", {})
        if isinstance(tags, dict):
            result = []
            for v in tags.values():
                if isinstance(v, list):
                    result.extend(v)
            return result
        return tags if isinstance(tags, list) else []

    if keep_ids is not None:
        # already resolved to a set of ids by _search_id_set — the tag rows
        # were never read, so filtering them here would only be slower
        images = [i for i in images
                  if (i.get("id") or i.get("filename")) in keep_ids]
    if site_filters:
        images = [i for i in images if i.get("site", "").lower() in site_filters]
    if fav_only:
        images = [i for i in images if i.get("favourite")]
    if type_filters:
        def matches_type(img):
            ext = os.path.splitext(img.get("filename",""))[1].lower()
            for tf in type_filters:
                if tf == "image" and ext in EXTENSIONS_IMAGE - {'.gif'}: return True
                if tf == "gif" and ext == '.gif': return True
                if tf == "video" and ext in EXTENSIONS_VIDEO: return True
            return False
        images = [i for i in images if matches_type(i)]
    if rating_filters:
        SUPPORTED_RATINGS = {
            "safebooru": {"safe"},
            "danbooru": {"safe", "sensitive", "questionable", "explicit"},
            "gelbooru": {"safe", "sensitive", "questionable", "explicit"},
            "gsbooru": {"safe", "sensitive", "questionable", "explicit"},
            "konachan": {"safe", "questionable", "explicit"},
            "yande": {"safe", "questionable", "explicit"},
            "sankaku": {"safe", "questionable", "explicit"},
            "rule34": {"explicit"},
            "nekosapi": {"safe", "sensitive", "questionable", "explicit"},
            "nekosia": {"safe", "sensitive"},
            "pixiv": {"safe", "questionable", "explicit"},
            "zerochan": {"safe"},
            "nekos.best": {"safe"},
            "nekos_best": {"safe"},
            "nekos.life": {"safe"},
            "nekos_life": {"safe"},
            "anime_dl": {"safe"},
            "eshuushuu": {"safe"},
        }
        rating_aliases = {
            "safe": ["safe", "rating:safe", "general", "rating:general", "rating:g"],
            "sensitive": ["sensitive", "suggestive", "rating:sensitive", "rating:s"],
            "questionable": ["questionable", "borderline", "rating:questionable", "rating:q"],
            "explicit": ["explicit", "rating:explicit", "rating:e", "nsfw", "r18"],
        }
        def matches_any_rating(img):
            site = shared.normalize_site(img.get("site", ""))
            # ponytail: rule34 is all-explicit with no rating in path or tags
            if site == "rule34" and "explicit" in rating_filters:
                return True
            # per-image rating stored at download beats sniffing: nekosapi
            # lumps multi-rating runs into one Safe_Sensitive_Questionable
            # folder whose name substring-matches every alias
            stored = str(img.get("rating") or "").strip().lower()
            if stored in ("safe", "sensitive", "questionable", "explicit"):
                return stored in rating_filters
            # lowered once per image — the nested rating loops reuse these
            fpl = img.get("filepath", "").lower()
            # whole path segments only: ".../Safe_Sensitive_Questionable/..."
            # must not count as Safe (nor Sensitive, nor Questionable)
            fpl_segs = frozenset(seg for seg in fpl.split("/") if seg)
            # pixiv's R18 tier is its questionable, only R18G is explicit —
            # the generic "r18" alias would drag R18 into the NSFW filter
            if site == "pixiv":
                canon = ("explicit" if "r18g" in fpl_segs else
                         "questionable" if "r18" in fpl_segs else "safe")
                return canon in rating_filters
            all_tags_l = [t.lower() for t in _get_all_tags(img)]
            # Safe-only / SFW imageboards and sources:
            is_inherently_safe = site in ("zerochan", "nekos.best", "nekos_best", "nekos.life", "nekos_life", "anime_dl", "eshuushuu", "safebooru")
            if is_inherently_safe and "safe" in rating_filters:
                if not any(exp in fpl or any(exp in t for t in all_tags_l) for exp in ("explicit", "nsfw", "rating:e", "r18")):
                    return True
            supported = SUPPORTED_RATINGS.get(site or "")
            if supported is None:
                return False
            for rf in rating_filters:
                if rf not in supported:
                    continue
                for p in rating_aliases.get(rf, [rf]):
                    if any(p in t for t in all_tags_l) or p in fpl_segs:
                        return True
            return False
        images = [i for i in images if matches_any_rating(i)]
    if ts_range is not None:
        t_from, t_to = ts_range
        images = [i for i in images if (t_from is None or _image_timestamp(i) >= t_from)
                  and (t_to is None or _image_timestamp(i) <= t_to)]
    return images


def _parse_ts_range():
    try:
        from_ts = float(request.args.get("from_ts", ""))
    except (TypeError, ValueError):
        from_ts = None
    try:
        to_ts = float(request.args.get("to_ts", ""))
    except (TypeError, ValueError):
        to_ts = None
    if from_ts is None and to_ts is None:
        return None
    return (from_ts, to_ts)


def _parse_search_terms(search):
    """(term, negated, exact) tuples from a search string.

    Commas separate tags so multi-word tags need no underscores; underscore
    == space on both sides (lowered at intake); 'tag' or "tag" matches the
    whole tag exactly (so bra won't hit braid), bare terms stay substring;
    leading "-" excludes.
    """
    terms = []
    for part in search.split(","):
        p = part.strip()
        if not p:
            continue
        neg = False
        if p.startswith("-") and len(p) > 1:
            neg, p = True, p[1:].strip()
        exact = False
        if len(p) >= 2 and p[0] == p[-1] and p[0] in "'\"":
            exact, p = True, p[1:-1]
        p = p.replace("_", " ").strip()
        if p:
            terms.append((p, neg, exact))
    return terms


_DIM_TOKEN = re.compile(
    # adjacent \s* runs around the optional op/quote groups are polynomial
    # on space-heavy input (CodeQL) — every quantifier stays anchored to a
    # literal/op/digit, so internal spacing like "h:< 800" is no longer matched
    r'(-?)["\']?\b([hw])\s*:\s*["\']?(>?<?)?(\d+)(>?<?)?["\']?',
    re.IGNORECASE)

def _parse_dim_terms(search):
    """((dim, op, value, negated) tuples, search string minus the tokens).

    h:/w: select by stored pixel dimensions; bare numbers are exact,
    '>' before or after the number means higher, '<' lower, leading '-'
    excludes. Quoting is cosmetic — "h:800" means the same as h:800.
    """
    conds = []
    # the token regex keeps every quantifier anchored (CodeQL) so it cannot
    # span "h:< 800" — close the op-to-digit gap before it runs instead
    search = re.sub(r'([hw]\s*:\s*[\'"]?[<>])[ \t]+(?=\d)', r'\1', search,
                    flags=re.IGNORECASE)

    def _grab(m):
        neg = m.group(1) == "-"
        dim = "height" if m.group(2).lower() == "h" else "width"
        ops = [o for o in (m.group(3), m.group(5)) if o]
        op = "=" if not ops else ("<" if "<" in ops[0] else ">")
        conds.append((dim, op, int(m.group(4)), neg))
        return " "
    return conds, _DIM_TOKEN.sub(_grab, search)

def _search_id_set(search):
    """The ids a tag query matches, resolved in the database.

    Filtering in Python meant materialising all 497725 tag rows on every
    request (~0.8s). Each term is answered by the store instead and the
    results are intersected here — positive terms narrow the set, negative
    ones are subtracted from it. Dimension terms (h:/w:) narrow/subtract
    the same way before the tag terms run.
    """
    dim_conds, search = _parse_dim_terms(search)
    terms = _parse_search_terms(search)
    keep = None
    # Empty positive intersections cannot be revived by later terms.
    if dim_conds:
        pos = [c[:3] for c in dim_conds if not c[3]]
        if pos:
            keep = shared.search_gallery_dims(pos)
            if not keep:
                return set()
    for q, neg, exact in terms:
        if neg:
            continue
        found = shared.search_tag_ids(q, exact)
        keep = found if keep is None else (keep & found)
        if not keep:
            return set()
    if keep is None:
        # every term was a negation: start from the whole library
        keep = shared.all_gallery_ids()
    for q, neg, exact in terms:
        if neg:
            keep -= shared.search_tag_ids(q, exact)
    if dim_conds:
        negs = [c[:3] for c in dim_conds if c[3]]
        if negs:
            keep -= shared.search_gallery_dims(negs)
    return keep


def _filter_gallery(images, search, site_filters, fav_only, type_filters,
                    rating_filters):
    """Apply the gallery filters without materialising the tag table.

    A tag query becomes a set of ids answered by SQL, and a rating is
    decided by the filepath and the stored rating field — only 31 of
    497725 tag rows carry a rating alias, so loading them all for a rating
    filter was ~0.8s spent answering nothing. The remaining predicates are
    elementwise on the tagless copies.
    """
    ts_range = _parse_ts_range()
    keep = _search_id_set(search) if search else None
    return _apply_gallery_filters(images, keep, site_filters, fav_only,
                                  type_filters, rating_filters,
                                  ts_range=ts_range)

_TAG_CHUNK = 500   # peak tags resident while reading: one chunk, not the whole library

@app.route("/api/gallery", methods=["GET"])
def get_gallery():
    search = request.args.get("search", "").lower().strip()
    site_filter_raw = request.args.get("site", "").lower().strip()
    site_filters = [s.strip() for s in site_filter_raw.split(",") if s.strip()] if site_filter_raw else []
    fav_only = request.args.get("favourites", "").lower() == "true"
    sort_by = request.args.get("sort", "newest")
    type_filter_raw = request.args.get("type", "all").lower().strip()
    type_filters = [t.strip() for t in type_filter_raw.split(",") if t.strip()] if type_filter_raw and type_filter_raw != "all" else []
    rating_filter_raw = request.args.get("rating", "").lower().strip()
    rating_filters = [r.strip() for r in rating_filter_raw.split(",") if r.strip()] if rating_filter_raw else []
    page = max(1, _safe_int(request.args.get("page", 1), 1))
    per_page = min(400, max(1, _safe_int(request.args.get("per_page", 24), 24)))

    gallery = shared.load_gallery()
    # copy before sort/fixup: the shared resident list must not be mutated
    # while another request iterates it (precedent: offline exports)
    images = list(gallery.get("images", []))
    # Known paths need no recursive disk walk before answering a search.
    # Startup/background refresh handles the normal repair case. Missing paths
    # still use the existing synchronous recovery behavior.
    fp_cache = _fp_cache['data']
    if fp_cache is None:
        fp_cache = _build_filepath_cache() if any(not i.get('filepath') for i in images) else {}
    else:
        # fresh copy returns instantly; a stale one serves here and spawns
        # the background re-walk PLUS the gallery auto-cull in _bg(). Without
        # this call the TTL branch was reachable only from rescan paths, so
        # /api/gallery never culled rows for externally deleted files
        _build_filepath_cache()
        fp_cache = _fp_cache['data']
    # in-memory fix-up only: a GET must not rewrite gallery.json (2.5MB per
    # page view), and deleting filepath on a cache miss drops live entries —
    # the cache is keyed by bare filename, so a walk miss/collision is wrong.
    # Rows whose exact stored string the walk just confirmed are skipped in
    # O(1); only moved/legacy rows pay for a canonical path lookup (a
    # realpath per row cost ~300ms+ per request at 30k images).
    walk_paths = fp_cache.get("__paths__")
    for img in images:
        if walk_paths is not None and img.get("filepath") in walk_paths:
            continue
        cached = _filepath_cache_lookup(fp_cache, img)
        if cached and img.get("filepath") != cached:
            img["filepath"] = cached
    images = [i for i in images if i.get("filepath")]
    images = _filter_gallery(images, search, site_filters, fav_only,
                             type_filters, rating_filters)

    if sort_by == "newest":
        images.sort(key=_image_timestamp, reverse=True)
    elif sort_by == "oldest":
        images.sort(key=_image_timestamp)
    else:
        images.sort(key=lambda x: (not x.get("favourite"), _image_timestamp(x)), reverse=False)

    total = len(images)
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, total_pages)
    start = (page - 1) * per_page
    page_imgs = images[start:start + per_page]
    warm_page_thumbs(page_imgs)
    # tags are read for the page being returned, never for the whole gallery
    # — and onto copies, so the resident list does not slowly regrow them
    page_tags = shared.gallery_tags_for(
        [p.get("id") or p.get("filename") for p in page_imgs])
    page_imgs = [dict(p, tags=page_tags.get(p.get("id") or p.get("filename")) or {})
                 for p in page_imgs]

    return jsonify({
        "images": page_imgs,
        "total": total,
        "page": page,
        "total_pages": total_pages,
        "per_page": per_page
    })

@app.route("/api/gallery/favourite", methods=["POST"])
def toggle_gallery_fav():
    data = request.json or {}
    img_id = data.get("id")
    with shared._GALLERY_LOCK:
        gallery = shared.load_gallery()
        for img in gallery["images"]:
            if img.get("id") == img_id:
                img["favourite"] = not img.get("favourite", False)
                # targeted write — a full save rewrites every row to flip one
                shared._store().set_favourite(img_id, img["favourite"])
                return jsonify({"success": True, "favourite": img["favourite"]})
    return jsonify({"success": False, "error": "not found"}), 404

@app.route("/api/gallery/favourite_batch", methods=["POST"])
def toggle_gallery_fav_batch():
    # N targeted row updates instead of N full gallery rewrites — with large
    # selections the old full save per toggle was the crawl
    ids = set((request.json or {}).get("ids") or [])
    if not ids:
        return jsonify({"success": True, "flipped": 0})
    with shared._GALLERY_LOCK:
        gallery = shared.load_gallery()
        store = shared._store()
        flipped = 0
        for img in gallery["images"]:
            if img.get("id") in ids:
                img["favourite"] = not img.get("favourite", False)
                store.set_favourite(img.get("id"), img["favourite"])
                flipped += 1
    return jsonify({"success": True, "flipped": flipped})

# --- Extensions & Addons Management API ---
@app.route("/api/extensions", methods=["GET"])
def get_extensions_catalog():
    try:
        mgr = get_extension_manager(app, socketio)
        catalog = mgr.get_catalog()
        contributions = mgr.get_ui_contributions()
        return jsonify({
            "success": True,
            "extensions": catalog,
            "contributions": contributions
        })
    except Exception as e:
        print("Extension catalog error:", e)
        return jsonify({"success": False, "error": "extension catalog failed"}), 500

@app.route("/api/extensions/install", methods=["POST"])
def install_extension():
    try:
        from core.extension_downloader import (
            install_from_github,
            install_from_local_path,
        )
        data = _json_dict() or {}
        def _s(v):
            return v.strip() if isinstance(v, str) else ""
        repo = _s(data.get("repo"))
        ext_id = _s(data.get("id"))
        local_path = _s(data.get("local_path"))

        if not local_path and not repo:
            return jsonify({"success": False, "error": "Missing 'repo' or 'local_path'"}), 400
        # Installing an extension executes its plugin.py in this process, so
        # EVERY install path (local folder or GitHub release) is opt-in:
        # the access token alone must not silently become code execution.
        if os.environ.get("REMS_ALLOW_LOCAL_EXT") != "1":
            return jsonify({"success": False,
                            "error": "Extension installs are disabled; set REMS_ALLOW_LOCAL_EXT=1 to allow them"}), 403
        if local_path:
            ok, msg = install_from_local_path(local_path, ext_id or os.path.basename(local_path))
        else:
            ok, msg = install_from_github(repo, ext_id or None)

        return jsonify({"success": ok, "message": msg})
    except Exception as e:
        print("Extension install error:", e)
        return jsonify({"success": False, "error": "extension install failed"}), 500

@app.route("/api/extensions/toggle", methods=["POST"])
def toggle_extension():
    try:
        data = _json_dict() or {}
        _id = data.get("id")
        ext_id = _id.strip() if isinstance(_id, str) else ""
        enabled = bool(data.get("enabled", True))
        if not ext_id:
            return jsonify({"success": False, "error": "Missing extension ID"}), 400

        mgr = get_extension_manager(app, socketio)
        if enabled:
            # Enabling runs third-party code in-process: opt-in via env only,
            # so a stray API call (or XSS) cannot silently arm an extension.
            if os.environ.get("REMS_ALLOW_LOCAL_EXT", "").strip().lower() not in ("1", "true", "yes", "on"):
                return jsonify({"success": False, "error": "Enabling extensions requires REMS_ALLOW_LOCAL_EXT=1"}), 403
            ok = mgr.enable_extension(ext_id)
        else:
            ok = mgr.disable_extension(ext_id)

        return jsonify({"success": ok, "enabled": enabled, "is_active": ext_id in mgr.active_plugins})
    except Exception as e:
        print("Extension toggle error:", e)
        return jsonify({"success": False, "error": "extension toggle failed"}), 500

@app.route("/api/extensions/uninstall", methods=["POST"])
def uninstall_extension():
    try:
        data = _json_dict() or {}
        _id = data.get("id")
        ext_id = _id.strip() if isinstance(_id, str) else ""
        if not ext_id:
            return jsonify({"success": False, "error": "Missing extension ID"}), 400

        mgr = get_extension_manager(app, socketio)
        ok = mgr.uninstall_extension(ext_id)
        return jsonify({"success": ok, "message": f"Extension '{ext_id}' uninstalled successfully."})
    except Exception as e:
        print("Extension uninstall error:", e)
        return jsonify({"success": False, "error": "extension uninstall failed"}), 500

@app.route("/api/extensions/check_update", methods=["POST"])
def check_extension_update():
    try:
        from core.extension_downloader import check_for_updates
        data = request.json or {}
        ext_id = (data.get("id") or "").strip()
        repo = (data.get("repo") or "").strip()
        if not ext_id or not repo:
            return jsonify({"success": False, "error": "Missing extension ID or repository"}), 400

        res = check_for_updates(ext_id, repo)
        return jsonify({"success": True, "update_info": res})
    except Exception as e:
        print("Extension update check error:", e)
        return jsonify({"success": False, "error": "extension update check failed"}), 500

@app.route("/api/gallery/favourite_by_name", methods=["POST"])
def toggle_gallery_fav_by_name():
    data = request.json or {}
    fn = str(data.get("filename") or "")
    filepath = data.get("filepath")
    wanted_path = shared.gallery_path_key(filepath, master_root=MASTER_FOLDER) if filepath else None
    with shared._GALLERY_LOCK:
        gallery = shared.load_gallery()
        if wanted_path:
            # filename first: a realpath per gallery row just to compare
            # against the wanted path made every toggle O(library)
            matches = [img for img in gallery["images"]
                       if (not fn or img.get("filename") == fn)
                       and shared.gallery_path_key(img.get("filepath"), master_root=MASTER_FOLDER) == wanted_path]
        else:
            matches = [img for img in gallery["images"]
                       if img.get("filename") == fn and fn]
        if not matches:
            return jsonify({"success": False, "error": "not found"}), 404
        if len(matches) > 1:
            return jsonify({"success": False, "error": "filename is ambiguous; filepath required"}), 409
        img = matches[0]
        img["favourite"] = not img.get("favourite", False)
        shared._store().set_favourite(img.get("id") or fn, img["favourite"])
        return jsonify({"success": True, "favourite": img["favourite"]})


def _move_to_trash(full_path):
    """Move a deleted image into a sibling .trash folder (recoverable)
    instead of unlinking it forever."""
    trash_dir = os.path.join(os.path.dirname(full_path), ".trash")
    os.makedirs(trash_dir, exist_ok=True)
    stem, ext = os.path.splitext(os.path.basename(full_path))
    for n in range(10000):
        candidate = os.path.join(trash_dir, stem + (f"-{n}" if n else "") + ext)
        if not os.path.exists(candidate):
            os.replace(full_path, candidate)
            return candidate
    raise OSError("trash name exhausted")


def _delete_gallery_item(img_id=None, filename=None, filepath=None):
    """Delete one gallery occurrence, never every row sharing its basename."""
    wanted_path = shared.gallery_path_key(filepath, master_root=MASTER_FOLDER) if filepath else None
    full_path = None
    stored_path = None
    fn = str(filename or "")
    gid = None
    with shared._GALLERY_LOCK:
        gallery = shared.load_gallery()
        matches = []
        for index, img in enumerate(gallery.get("images", [])):
            if img_id is not None and img.get("id") != img_id:
                continue
            if img_id is None and fn and img.get("filename") != fn:
                continue
            if img_id is None and not fn and not wanted_path:
                continue
            if wanted_path and shared.gallery_path_key(img.get("filepath"), master_root=MASTER_FOLDER) != wanted_path:
                continue
            matches.append((index, img))
        if not matches:
            return jsonify({"success": False, "error": "not found"}), 404
        if len(matches) > 1:
            return jsonify({"success": False,
                            "error": "filename is ambiguous; send gallery id or filepath"}), 409

        index, img = matches[0]
        stored_path = str(img.get("filepath") or "")
        fn = img.get("filename") or fn
        gid = img.get("id") or fn
        if not stored_path:
            return jsonify({"success": False, "error": "gallery path missing"}), 409

        # Absolute external-root paths are supported for legacy entries;
        # newer external paths resolve through the master .gallery_roots link.
        if os.path.isabs(stored_path):
            full_path = os.path.realpath(stored_path)
        else:
            full_path = os.path.realpath(os.path.join(MASTER_FOLDER, stored_path))

        exists = os.path.exists(full_path)
        allowed = _allowed_image_dir(full_path)
        if not exists and not allowed:
            # a row whose file (or whole external root) is gone is still
            # deletable; the missing-file branch below touches no disk
            try:
                roots = [os.path.realpath(os.path.expanduser(str(r)))
                         for r in (DatabaseManager.load_ui_config().get("gallery_roots") or [])
                         if isinstance(r, str) and r.strip()]
            except Exception:
                roots = []
            allowed = any(full_path.startswith(r + os.sep) for r in roots)
        if not allowed:
            return jsonify({"success": False, "error": "Invalid gallery path"}), 403

        # Physical deletion must succeed (or already be absent) before the DB
        # row is removed. Previously an OSError still returned success after
        # deleting every same-basename database entry.
        if exists:
            try:
                _evict_caches(full_path)
                _move_to_trash(full_path)
            except OSError as e:
                print("Gallery file delete error:", e)
                return jsonify({"success": False, "error": "Could not delete the file (details in server logs)"}), 500

        try:
            # Commit the exact persistent row before mutating the resident
            # list. If SQLite fails, retain the index entry so a rescan or
            # retry can reconcile the already-removed physical file.
            shared._store().delete(gid)
        except Exception as e:
            print("Gallery index delete error:", e)
            return jsonify({"success": False,
                            "error": "File removed but gallery index update failed (details in server logs)"}), 500
        gallery["images"].pop(index)
        shared.drop_gallery_path_index(img)

    # targeted forget: a full fp-cache invalidate made the next gallery
    # request re-walk the tree; the sort-key cache drops only this path
    _forget_fp_cache_path(full_path)
    try:
        for k in list(_TS_CACHE):
            if isinstance(k, tuple) and k and k[0] in (stored_path, full_path):
                _TS_CACHE.pop(k, None)
    except Exception:
        pass
    history_warning = False
    try:
        DatabaseManager.remove_image_history_by_filepath(stored_path)
    except Exception as e:
        history_warning = True
        print("History delete error:", e)
    dedup_warning = False
    try:
        from core.dedup_store import get_store
        get_store().remove_by_filepath(full_path)
    except Exception as e:
        dedup_warning = True
        print("Dedup cleanup error:", e)
    socketio.emit("image_deleted", {
        "id": gid, "filename": fn, "filepath": stored_path,
    })
    return jsonify({"success": True, "dedup_warning": dedup_warning,
                    "history_warning": history_warning})


@app.route("/api/gallery/delete_by_name", methods=["POST"])
def delete_gallery_image_by_name():
    data = _json_dict()
    if data is None:
        return jsonify({"success": False, "error": "JSON object required"}), 400
    fn = str(data.get("filename") or "")
    filepath = data.get("filepath")
    return _delete_gallery_item(filename=fn, filepath=filepath)

# extra library roots: user-added folders (e.g. images parked on an HDD)
# whose files join the gallery. Master always scans first and wins filename
# Gallery roots: extra image folders (e.g. an HDD archive) scanned alongside
# the master download folder. Each root gets a hidden symlink inside master
# (.gallery_roots/<id> -> root) so extra-root files store RELATIVE filepaths
# through the link — every existing os.path.join(MASTER_FOLDER, filepath)
# call, thumbnail and URL keeps working with zero churn, and the realpath
# guard still resolves to the true root for the allowlist check.
_ROOTS_LINK_DIR = ".gallery_roots"


def _root_key(root):
    return hashlib.sha256(root.encode("utf-8", "surrogateescape")).hexdigest()[:10]


def _is_dir_link(path):
    return os.path.islink(path) or getattr(os.path, "isjunction", lambda _p: False)(path)


def _remove_dir_link(path):
    if os.name == "nt":
        try:
            os.rmdir(path)
        except OSError:
            os.remove(path)
    else:
        try:
            os.remove(path)
        except OSError:
            os.rmdir(path)


def _ensure_root_link(root):
    if not os.path.isdir(MASTER_FOLDER):
        return None
    link_dir = os.path.join(MASTER_FOLDER, _ROOTS_LINK_DIR)
    os.makedirs(link_dir, exist_ok=True)
    link = os.path.join(link_dir, _root_key(root))
    target_real = os.path.realpath(root)
    try:
        if _is_dir_link(link) and os.path.realpath(link) == target_real:
            return link
    except OSError:
        pass
    tmp = link + ".tmp"
    if os.path.lexists(tmp):
        try:
            _remove_dir_link(tmp)
        except OSError:
            pass
    try:
        os.symlink(root, tmp, target_is_directory=True)
        if os.name == "nt" and os.path.lexists(link):
            _remove_dir_link(link)
        os.replace(tmp, link)
        return link
    except OSError:
        if os.path.lexists(tmp):
            try:
                _remove_dir_link(tmp)
            except OSError:
                pass
        if os.name != "nt":
            raise
    if os.path.lexists(link):
        _remove_dir_link(link)
    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", link, root],
        capture_output=True,
        text=True,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0 or not os.path.isdir(link) or os.path.realpath(link) != target_real:
        raise OSError((proc.stderr or proc.stdout or "mklink /J failed").strip())
    return link


def _configured_gallery_roots():
    """Every saved extra root, existing or not — a missing one is an offline
    drive and must stay visible so the user can remove it."""
    try:
        raw = DatabaseManager.load_ui_config().get("gallery_roots") or []
    except Exception:
        raw = []
    roots = []
    if isinstance(raw, list):
        for r in raw:
            if isinstance(r, str) and r.strip():
                p = os.path.realpath(os.path.expanduser(r.strip()))
                if p != os.path.realpath(MASTER_FOLDER):
                    roots.append(p)
    return roots


def _gallery_roots():
    return [p for p in _configured_gallery_roots() if os.path.isdir(p)]


def _gallery_root_bases():
    """Roots a user may add as extra gallery folders: home plus the OS's
    external-drive mount points. Windows drive roots are the mount points."""
    bases = [os.path.realpath(os.path.expanduser("~"))]
    if os.name == "nt":
        bases.extend(f"{letter}:\\" for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ")
    else:
        bases.extend(["/media", "/mnt", "/run/media", "/Volumes"])
    return bases


def _gallery_root_base(path):
    for base in _gallery_root_bases():
        base = os.path.realpath(base).rstrip(os.sep) or os.sep
        if path.startswith(base + os.sep):
            return base
    return None


def _allowed_image_base(full):
    """The master/extra root containing `full`, or None. The containment test
    is a bare startswith because CodeQL's path-injection query only recognises
    that shape as a barrier: callers repeat it inline (see the sinks)."""
    for b in [os.path.realpath(MASTER_FOLDER)] + _gallery_roots():
        if full.startswith(b + os.sep):
            return b
    return None


def _allowed_image_dir(full):
    """realpath prefix check against master + pairs of extra gallery roots
    (sep-suffixed so a sibling whose name prefixes the root fails the check:
    foo vs foobar). Extra-root files resolve through .gallery_roots links to
    their true path, so this covers them too."""
    return _allowed_image_base(full) is not None


def _safe_gallery_path(filepath):
    """safe_join resolves the relative case and rejects traversal, absolute
    and (Windows) backslash paths before any os call sees user input.
    Absolute candidates (rows stored with HDD-root filepaths — posix or
    Windows drive form) re-resolve directly; the caller's _allowed_image_dir
    guard still decides what leaves the library."""
    safe = safe_join(MASTER_FOLDER, filepath)
    if safe is not None:
        return os.path.realpath(safe)
    if os.path.isabs(filepath) or filepath.startswith("/"):
        return os.path.realpath(filepath)
    return None


def _recover_abs_filepath(full, filepath):
    """werkzeug's slash-merge rewrites "/api/...//mnt/x" URLs to "mnt/x"
    (leading slash eaten by the 308), so rows stored with absolute filepaths
    (extra gallery roots) arrive relative and miss. Recover them ONLY after
    the relative lookup failed, so a real master file is never shadowed."""
    if os.path.isfile(full) or filepath.startswith("/"):
        return full
    cand = os.path.realpath(os.sep + filepath)
    if cand != full and os.path.isfile(cand) and _allowed_image_dir(cand):
        return cand
    return full


@app.route("/api/gallery/roots", methods=["GET", "POST", "DELETE"])
def gallery_roots_manage():
    if request.method == "GET":
        roots = _gallery_roots()
        for r in roots:
            try:
                _ensure_root_link(r)
            except OSError:
                pass
        # configured roots whose folder is gone (unplugged drive): still list
        # them so the UI can offer removal instead of hiding the ghost rows
        offline = [r for r in _configured_gallery_roots() if r not in roots]
        return jsonify(master=os.path.realpath(MASTER_FOLDER), roots=roots,
                       offline=offline)
    payload = request.get_json(silent=True) or {}
    try:
        saved = list(DatabaseManager.load_ui_config().get("gallery_roots") or [])
    except Exception:
        saved = []
    master = os.path.realpath(MASTER_FOLDER)
    if request.method == "POST":
        path = str(payload.get("path", "")).strip()
        if not path:
            return jsonify(error="path required"), 400
        p = os.path.realpath(os.path.expanduser(path))
        base = _gallery_root_base(p)
        # bare startswith is CodeQL's containment barrier (a helper call is not)
        if base is None or not p.startswith(base + os.sep):
            return jsonify(error="Choose a folder inside your home or on an external drive"), 400
        home = os.path.realpath(os.path.expanduser("~"))
        home_parent = os.path.dirname(home)
        # the drive-root base must not make home, its ancestors, or its
        # siblings on the same parent selectable
        if (p == home or p == os.path.dirname(p) or home.startswith(p + os.sep)
                or (home_parent != os.path.dirname(home_parent)
                    and p.startswith(home_parent + os.sep)
                    and not p.startswith(home + os.sep))):
            return jsonify(error="Choose a folder inside your home or on an external drive"), 400
        if not os.path.isdir(p):
            return jsonify(error="Folder does not exist"), 400
        if p == master or master.startswith(p + os.sep) or p.startswith(master + os.sep):
            return jsonify(error="Folder overlaps the download folder"), 400
        if any(os.path.realpath(r) == p for r in saved):
            return jsonify(error="Folder already added"), 409
        saved.append(p)
        saved2 = saved
        try:
            _ensure_root_link(p)
        except OSError as link_err:
            print("Gallery root link error:", link_err)
            return jsonify(error="Cannot link folder into the library (details in server logs)"), 500
    else:
        path = str(payload.get("path", "")).strip()
        if not path:
            return jsonify(error="path required"), 400
        p = os.path.realpath(os.path.expanduser(path))
        saved2 = [r for r in saved if os.path.realpath(os.path.expanduser(r)) != p]
        if len(saved2) == len(saved):
            return jsonify(error="Folder is not on the root list"), 404
        link = os.path.join(MASTER_FOLDER, _ROOTS_LINK_DIR, _root_key(p))
        try:
            # realpath comparison instead of readlink: ntpath.readlink returns
            # the stored string unnormalized, which misses on Windows
            if _is_dir_link(link) and os.path.realpath(link) == p:
                _remove_dir_link(link)
        except OSError:
            pass
    DatabaseManager.update_ui_config({"gallery_roots": saved2})
    return jsonify(roots=_gallery_roots())


@app.route("/api/gallery/file/<path:filepath>")
def gallery_file(filepath):
    # safe_join first (traversal/absolute rejection), then realpath+guard:
    # normpath+startswith alone lets "../<prefix-sibling>" through when a
    # root's name prefixes another directory (foo vs foobar) — the guard is
    # sep-suffixed and covers master + extra gallery roots
    full = _safe_gallery_path(filepath)
    root = None if full is None else _allowed_image_base(full)
    # bare startswith is CodeQL's containment barrier (a helper call is not)
    if full is None or root is None or not full.startswith(root + os.sep):
        return "Forbidden", 403
    if not os.path.isfile(full):
        # downloads convert to JXL after the history row was already written
        # with the original extension; old card links must still resolve to
        # the converted file (same name, .jxl suffix) — a stale original path
        # 404ing forever makes every pre-conversion log card unviewable
        converted = os.path.splitext(full)[0] + ".jxl"
        if converted != full and os.path.isfile(converted):
            full = converted
    full = _recover_abs_filepath(full, filepath)
    root = _allowed_image_base(full)
    if root is None or not full.startswith(root + os.sep):
        return "Forbidden", 403
    if not os.path.isfile(full):
        return "Image was deleted", 404
    # Only media leaves the library — extra gallery roots can live anywhere
    # (user's HDD folders), so without this the route would serve any file
    # the process can read (e.g. /etc/shadow through a linked root).
    if os.path.splitext(full)[1].lower() not in (EXTENSIONS_IMAGE | EXTENSIONS_VIDEO):
        return "Forbidden", 403
    if os.path.splitext(full)[1].lower() in EXTENSIONS_VIDEO:
        # the viewer plays the original (audio kept) — keep its remux warm too
        touch_preview(full, PREVIEW_CACHE_DIR)
    # no-cache: stored but revalidated — a deleted file must 404 instead of
    # serving the day-old cached copy, and revalidation is a cheap 304
    if full.lower().endswith('.jxl') and request.args.get('download') != '1':
        try:
            from core.jxl.routes import browser_png
            compatible = browser_png(full, os.path.join(DATABASE_DIR, 'jxl_display_cache'))
            resp = send_file(compatible, mimetype='image/png', conditional=True)
        except Exception:
            return 'Unable to decode JXL. Install requirements-jxl.txt and restart.', 415
    else:
        resp = send_file(full, conditional=True,
                         as_attachment=request.args.get('download') == '1',
                         mimetype='image/jxl' if full.lower().endswith('.jxl') else None)
    resp.headers["Cache-Control"] = "private, no-cache"
    # a disguised payload must never be content-sniffed into HTML/JS
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return resp

@app.route("/api/gallery/preview/<path:filepath>")
def gallery_preview(filepath):
    # hover previews never play audio — serve an audio-free remux so WebKitGTK's
    # muted-video teardown doesn't freeze the main thread (multi-second pause()).
    # the remux is generated OFF the request: an inline ffmpeg (up to 120s) froze
    # the first hover after launch — that hover gets an empty reply instead and
    # the warm pool has the copy ready for the next one
    full = _safe_gallery_path(filepath)
    root = None if full is None else _allowed_image_base(full)
    # bare startswith is CodeQL's containment barrier (a helper call is not)
    if full is None or root is None or not full.startswith(root + os.sep):
        return "Forbidden", 403
    if not os.path.isfile(full):
        full = _recover_abs_filepath(full, filepath)
        root = _allowed_image_base(full)
        if root is None or not full.startswith(root + os.sep):
            return "Image was deleted", 404
        if not os.path.isfile(full):
            return "Image was deleted", 404
    try:
        dst = preview_ready_for(full, PREVIEW_CACHE_DIR)
    except Exception:
        dst = full  # src vanished mid-check rather than stall, serve original
    if dst is None:
        _queue_preview_warm(full)
        return "", 204
    resp = send_file(dst, mimetype="video/mp4", conditional=True)
    resp.headers["Cache-Control"] = "private, no-cache"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return resp

@app.route("/api/gallery/viewing", methods=["POST"])
def gallery_viewing():
    """Client report, lease-based: state 1 (without a lease) opens a viewer
    session and returns its lease id. State 1 with that lease id renews it
    (heartbeat); 410 tells the client its lease is already gone (expiry or
    outnumbered close) and it should stop heartbeating. State 0 revokes.
    Body arrives as JSON normally, or as text/plain when a sendBeacon blob
    survives WebKit content-type rules — parse both, never trust order."""
    payload = request.get_json(silent=True)
    if payload is None:
        try:
            import json as _json
            payload = _json.loads(request.get_data(as_text=True))
        except (ValueError, TypeError):
            payload = {}
    if not isinstance(payload, dict):
        payload = {}
    state = str(payload.get("state", ""))
    lease = payload.get("lease") or None
    if state == "1":
        if lease:
            if not _viewer_lease_renew(str(lease)):
                return jsonify(ok=True, lease=None), 410
            return jsonify(ok=True, lease=str(lease))
        return jsonify(ok=True, lease=_viewer_lease_open())
    if lease:
        _viewer_lease_close(str(lease))
    # the app has one shared viewer surface: any close is authoritative, so
    # leftover leases (double-click, races) must not outlive the viewer
    _viewer_lease_close_all()
    return jsonify(ok=True, lease=None)

@app.route("/api/gallery/display/<path:filepath>")
def gallery_display(filepath):
    # Fit-to-screen copy (long edge <= 2560) for the viewer: a 64MB PNG costs
    # 70ms to ship over loopback but _seconds_ for WebKitGTK to decode, so the
    # viewer shows this small JPEG first while the original decodes in the
    # background. Generated inline per request — neighbor prefetches land on
    # separate request threads, so several originals decode across cores in
    # parallel. Cached on disk under display_cache (evicted with the file).
    full = _safe_gallery_path(filepath)
    root = None if full is None else _allowed_image_base(full)
    # bare startswith is CodeQL's containment barrier (a helper call is not)
    if full is None or root is None or not full.startswith(root + os.sep):
        return "Forbidden", 403
    if not os.path.isfile(full):
        # same converted-sibling fallback as gallery_file: the viewer's first
        # stage is THIS route, so a stale link must resolve or every
        # pre-conversion card opens into a toast instead of a picture
        converted = os.path.splitext(full)[0] + ".jxl"
        if converted != full and os.path.isfile(converted):
            full = converted
    full = _recover_abs_filepath(full, filepath)
    root = _allowed_image_base(full)
    if root is None or not full.startswith(root + os.sep):
        return "Forbidden", 403
    if not os.path.isfile(full):
        return "Image was deleted", 404
    _open_priority_enter(full)  # from the first byte of handling: probes,
    try:                        # path/stat work and generation all prethroat thumbs
        cache_path = _display_cache_path(full)
        if os.path.exists(cache_path):
            resp = send_file(cache_path, conditional=True)
            resp.headers["Cache-Control"] = "private, no-cache"
            resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
            return resp
        display_full = False
        copy = _generate_display_full(full)
        if copy is None and _display_backlogged(full):
            # pool busy with hover-warm work: queue nothing, decode nothing —
            # an image-sized response now beats a place in a minutes-long queue.
            # Extension scan, not _thumb_want: its alpha probe would decode.
            for thumb_ext in (".jpg", ".png"):
                p = _thumb_cache_path(full, thumb_ext)
                if os.path.exists(p):
                    resp = send_file(p, mimetype="image/png" if thumb_ext == ".png" else "image/jpeg",
                                     conditional=True)
                    resp.headers["Cache-Control"] = "private, no-cache"
                    resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
                    return resp
            if full.lower().endswith('.jxl'):
                try:
                    from core.jxl.routes import browser_png
                    copy = browser_png(full, os.path.join(DATABASE_DIR, 'jxl_display_cache'))
                    display_full = True  # browser_png is the full-size original bytes
                except Exception:
                    return 'Unable to decode JXL. Install requirements-jxl.txt and restart.', 415
        prefer = copy or full  # unresizable (gif/apng/animated/small) → serve original
        if copy is None:
            display_full = True
        if copy is None and full.lower().endswith('.jxl'):
            # raw JXL in an <img> never decodes in WebKitGTK: route small
            # images (and unresizable jxl) through the same cached PNG copy
            # the /file route uses
            try:
                from core.jxl.routes import browser_png
                prefer = browser_png(full, os.path.join(DATABASE_DIR, 'jxl_display_cache'))
            except Exception:
                return 'Unable to decode JXL. Install requirements-jxl.txt and restart.', 415
        resp = send_file(prefer, conditional=True)
        resp.headers["Cache-Control"] = "private, no-cache"
        resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
        if display_full:
            # Lets the viewer skip its stage-2 decode of identical bytes.
            resp.headers["X-Rems-Display-Full"] = "1"
        return resp
    finally:
        _open_priority_exit(full)


# one small pool for the PIL fit-to-screen generation, plus one future per
# file: a rapid arrow-hold in the viewer used to queue a full decode per
# flip on every request thread and pinned the CPU — the gallery froze and
# paging starved. 2 workers keep UI work responsive; duplicate requests for
# the same file share a single job.
_display_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="displaygen")
_display_inflight = {}
_display_inflight_lock = threading.RLock()
# an open must not stand behind a hover-sweep backlog: while any open is in
# flight, background thumb/preview warmers AND request-side probes hold
# before starting new decode work — the file being opened itself is exempt
_open_priority_files = set()
_foreground_muted = threading.Event()  # set = warmers may run (default)
_open_priority_waiters = 0
_open_priority_lock = threading.Lock()
_foreground_muted.set()
# the viewer session (open .. close, client-reported) mutes too: a slow
# load AND everything before it (probes, path/stat work) hold warmers, and
# reading a fully-cached image does not restart the thumb churn underneath.
# Leases, not counters: open creates one, the client heartbeats a renewal,
# close revokes them all, and missed heartbeats simply age out — a lost
# beacon can never wedge the mute, neither can double-click residue
_VW_LEASE_TTL = 30.0        # seconds of life per renewal (2 missed heartbeats)
_viewer_leases = {}


def _sweep_viewer_leases_locked():
    now = time.monotonic()
    for _lease in [l for l, exp in _viewer_leases.items() if exp <= now]:
        _viewer_leases.pop(_lease, None)


def _refresh_mute_locked():
    _sweep_viewer_leases_locked()
    _foreground_muted.set() if (_open_priority_waiters <= 0 and
                                not _viewer_leases) else _foreground_muted.clear()


def _open_priority_enter(full):
    global _open_priority_waiters
    with _open_priority_lock:
        _open_priority_waiters += 1
        _open_priority_files.add(full)
        _refresh_mute_locked()


def _viewer_lease_open():
    import secrets
    new_lease = secrets.token_hex(6)
    with _open_priority_lock:
        _viewer_leases[new_lease] = time.monotonic() + _VW_LEASE_TTL
        _refresh_mute_locked()
    return new_lease


def _viewer_lease_renew(lease):
    with _open_priority_lock:
        if lease in _viewer_leases:
            _viewer_leases[lease] = time.monotonic() + _VW_LEASE_TTL
            return True
    return False


def _viewer_lease_close(lease):
    with _open_priority_lock:
        _viewer_leases.pop(lease, None)
        _refresh_mute_locked()


def _viewer_lease_close_all():
    with _open_priority_lock:
        _viewer_leases.clear()
        _refresh_mute_locked()


def _viewer_mute_active():
    """Cheap read for request threads deciding to fast-fail instead of stall.

    Sweeping AND refreshing here: the mute flag can outlive the leases that
    cleared it (an abandoned close beacon never triggers another lease
    event), so the read path is where expired leases tear their mute down."""
    with _open_priority_lock:
        _sweep_viewer_leases_locked()
        _refresh_mute_locked()
        return not _foreground_muted.is_set()


# and ONE decode at a time leaves the queue entirely (runs on the request
# thread instead of line position N in the pool)
_inline_display_slot = threading.Semaphore(1)


def _open_priority_exit(full):
    global _open_priority_waiters
    with _open_priority_lock:
        _open_priority_waiters -= 1
        _open_priority_files.discard(full)
        _refresh_mute_locked()


def _background_mute_hold(timeout=60):
    """Warm workers call before each job: blocks while the viewer session or
    an image load owns the box (priority) so its decode gets the cores.
    Timeout is a stuck-session safety: a missing close unwedges the pools."""
    _foreground_muted.wait(timeout)


def _display_queue_depth():
    try:
        return _display_pool._work_queue.qsize()
    except Exception:
        return 0


def _display_backlogged(full):
    return _display_queue_depth() > 3


def _generate_display_full(full):
    """(dst) — the fit-to-screen copy path for `full`, deduped concurrent
    requests; None when unresizable or generation failed (route serves the
    original instead).

    Open-priority: while this request generates, background warmers hold, so
    the decode gets the cores. Registering BEFORE submitting closes the gap
    where a warmer sees no waiter and grabs the cores first. A fresh open also
    waits at most one inline decode — when the shared pool is backing up
    (hover sweep), the decisive decode leaves the queue and runs here."""
    _open_priority_enter(full)
    try:
        fut = submit_shared(_display_pool, _display_inflight,
                            _display_inflight_lock, full, _make_display_copy)
        if _display_backlogged(full) and _inline_display_slot.acquire(blocking=False):
            try:
                return _make_display_copy(full)
            except Exception:
                pass  # fall through to the queued job / None below
            finally:
                _inline_display_slot.release()
        return fut.result() if fut is not None else None  # registry lock is released before waiting
    except Exception:
        return None
    finally:
        _open_priority_exit(full)


# viewer display decodes are the one place where patience is visible: they get
# half the cores (4 on this machine) so a single open finishes ~2x sooner.
# 2 pool workers × these threads plus the inline slot stays inside the core
# count, and the 1.1GB-per-8K decode ceiling holds (threads expand RSS <30%).
_JXL_DISPLAY_DECODE_THREADS = max(1, min(4, (os.cpu_count() or 4) // 2))


def _jxl_display_image(data, long_edge):
    """Decode JXL bytes for a viewer display copy (~70% of the JXL library is
    JPEG-reconstructed: pulling the embedded JPEG out of the container and
    draft-decoding it to the display edge is 0.1-0.7s instead of the 1.5-5s
    full JXL decode). Native stream decodes through the same Decoder call
    with the viewer's thread budget; bytes map to PIL exactly like
    JpegXLImagePlugin._open does."""
    assert pillow_jxl is not None
    jpeg, info, payload, icc_profile, jxl_boxes = pillow_jxl.Decoder(
        num_threads=_JXL_DISPLAY_DECODE_THREADS)(data)
    if info.mode == "F;16":          # float16 pixels -> float32, like the plugin
        info.mode = "F"
    if jpeg:
        if not payload.startswith(b"\xff\xd8"):
            raise ValueError("invalid JPEG reconstruction")
        im = Image.open(io.BytesIO(payload))
        if getattr(im, "is_animated", False) or getattr(im, "n_frames", 1) > 1:
            im.close()
            return None
        im.draft("RGB", (long_edge * 2, long_edge * 2))
        return im
    if info.mode not in ("RGB", "RGBA", "L", "LA", "I;16", "F"):
        raise ValueError(f"unsupported JXL pixel mode {info.mode}")
    im = Image.frombytes(info.mode, (info.width, info.height), payload)
    for box in jxl_boxes:
        if box.box_type == b"Exif" and len(box.data) >= 8:
            im.info["exif"] = (box.data[4:8] in (b"II\x2a\x00", b"MM\x00\x2a")
                               and box.data[4:] or box.data)
    if isinstance(icc_profile, bytes) and icc_profile:
        im.info["icc_profile"] = icc_profile
    return im


def _open_display_source(full, long_edge):
    """Source image for a viewer display copy. Everything else keeps
    Image.open; JXL surprises fall back to the ordinary decode."""
    if os.path.splitext(full)[1].lower() == ".jxl" and pillow_jxl is not None:
        try:
            with open(full, "rb") as f:
                im = _jxl_display_image(f.read(), long_edge)
            if im is not None:
                return im
        except Exception:
            pass  # numeric/pixel surprises fall back to the ordinary decode
    return Image.open(full)


_alpha_hint_cache = {}
_ALPHA_HINT_MAX = 4096


def _fast_image_dimensions(full, ext):
    """Header-only (width, height) or None. ffprobe reads JXL headers
    without decoding pixels; PIL size is lazy for other formats. Lets
    _make_display_copy skip the full decode when no resize is needed —
    that decode used to run (seconds of CPU) just to be discarded."""
    try:
        if ext == ".jxl":
            proc = media_sandbox.run_media(
                ["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                 "-select_streams", "v:0", "-show_entries", "stream=width,height",
                 "-of", "csv=p=0", full],
                capture_output=True, text=True, timeout=15, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            parts = (proc.stdout or "").strip().split(",")
            if len(parts) == 2:
                return int(parts[0]), int(parts[1])
            return None
        with Image.open(full) as im:
            return im.width, im.height
    except Exception:
        return None


def _display_copy_via_ffmpeg(full, cache_path):
    """Isolated decode for the fit-to-screen copy: an ffmpeg child process
    decodes, rotates (EXIF autorotation), and scales — hostile JXL/PNG
    bytes crash a disposable child, not this server process. Returns
    True when cache_path was written; False falls through to PIL."""
    try:
        with Image.open(full) as probe_im:
            if getattr(probe_im, "n_frames", 1) > 1:
                return False  # animated: PIL path returns None (serve original)
    except Exception:
        pass
    alpha = _thumb_alpha_hint(full)
    tmp = f"{cache_path}.{threading.get_ident()}.tmp" + (".png" if alpha else ".jpg")
    vf = (f"scale={VIEWER_DISPLAY_LONG_EDGE}:{VIEWER_DISPLAY_LONG_EDGE}"
          ":force_original_aspect_ratio=decrease:flags=lanczos")
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
           "-y", "-i", full, "-vf", vf, "-frames:v", "1"]
    cmd += (["-f", "image2pipe", "-vcodec", "png"] if alpha
            else ["-q:v", "3", "-pix_fmt", "yuvj444p"])
    cmd.append(tmp if not alpha else "pipe:1")
    try:
        proc = media_sandbox.run_media(cmd, capture_output=True, timeout=120, check=False,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        payload = proc.stdout if alpha else None
        if proc.returncode != 0 or (not alpha and not os.path.isfile(tmp)):
            return False
        if alpha:
            if not payload:
                return False
            with open(tmp, "wb") as fh:
                fh.write(payload)
        os.replace(tmp, cache_path)
        return True
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def _make_display_copy(full):
    cache_path = _display_cache_path(full)
    if os.path.exists(cache_path):
        return cache_path
    ext = os.path.splitext(full)[1].lower()
    if ext in EXTENSIONS_VIDEO:
        return None
    dims = _fast_image_dimensions(full, ext)
    if dims and max(dims) <= VIEWER_DISPLAY_LONG_EDGE:
        return None  # already fit-to-screen size: serving the original is the copy
    try:
        if _display_copy_via_ffmpeg(full, cache_path):
            _prune_generated_caches()
            return cache_path
    except Exception:
        pass  # fall through to the sandboxed PIL worker below
    # Sandboxed PIL worker (child process) before the in-process path:
    # thumbnail/display decodes of untrusted files stay out of the server.
    tmp_base = f"{cache_path}.{threading.get_ident()}.tmp"
    res = media_sandbox.run_media_python(
        "display_copy", {"src": full, "out": tmp_base, "long_edge": VIEWER_DISPLAY_LONG_EDGE},
        timeout=180)
    if res and res.get("reason") == "animated":
        return None
    if res and res.get("ok"):
        try:
            os.replace(tmp_base + res.get("ext", ".jpg"), cache_path)
        except OSError:
            pass
        else:
            _prune_generated_caches()
            return cache_path
    try:
        with _decode_gate(full), _open_display_source(full, VIEWER_DISPLAY_LONG_EDGE) as src:
            if not src:
                return None  # animated reconstructed JPEG: unshrinkable
            if getattr(src, "is_animated", False) or getattr(src, "n_frames", 1) > 1:
                return None
            w, h = src.size
            scale = VIEWER_DISPLAY_LONG_EDGE / max(w, h)
            if scale >= 1:
                return None  # already small enough for the raw fit-to-screen
            # EXIF rotate: browsers honor rotation on the original but PIL
            # saves the unrotated pixels, so portrait shots would display
            # sideways in the viewer until the original swaps in
            try:
                src = ImageOps.exif_transpose(src)
            except Exception:
                pass
            alpha = "A" in src.getbands() or "transparency" in src.info
            if alpha and src.mode != "RGBA":
                src = src.convert("RGBA")
            w, h = src.size
            scale = VIEWER_DISPLAY_LONG_EDGE / max(w, h)
            im = src.resize((max(1, round(w * scale)), max(1, round(h * scale))),
                            Image.Resampling.LANCZOS)
    except Exception:
        return None
    if not alpha and im.mode != "RGB":
        im = im.convert("RGB")
    # per-thread tmp + atomic replace: concurrent request threads never read
    # a torn file (same pattern as _cached_thumb)
    tmp = f"{cache_path}.{threading.get_ident()}.tmp"
    try:
        if alpha:
            im.save(tmp, format="PNG", compress_level=3)
        else:
            im.save(tmp, format="JPEG", quality=93, subsampling=0)
        os.replace(tmp, cache_path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return None
    finally:
        _trim_decode_heap()
    _prune_generated_caches()
    return cache_path


@app.route("/api/thumb_by_name/<filename>")
def thumb_by_name(filename):
    full = _safe_gallery_path(filename)
    if full is None or not _allowed_image_dir(full):
        return "Forbidden", 403
    png_cache = _thumb_cache_path(full, ".png")
    if not os.path.isfile(full) and os.path.isfile(png_cache):
        return _send_thumb(png_cache, "image/png")
    if os.path.isfile(full):
        cached, mime = _thumb_want(full)
        if cached and os.path.isfile(cached):
            return _send_thumb(cached, mime)
    if not os.path.isfile(full):
        # look it up in the cached walk (same 30s TTL as the gallery) — no os.walk per miss
        rel = _build_filepath_cache().get(os.path.basename(filename))
        if rel:
            full = os.path.realpath(os.path.join(MASTER_FOLDER, rel))
        if not _allowed_image_dir(full) or not os.path.isfile(full):
            return "Image was deleted", 404
    return redirect_to_thumb(full)


THUMB_CACHE = os.path.join(DATABASE_DIR, "thumb_cache")
os.makedirs(THUMB_CACHE, exist_ok=True)
# gallery tiles render at ~250px in the app's windows; 300px thumbs decoded
# 360KB+ each and paging accumulated them in the webview's image cache —
# 256px keeps tiles sharp while cutting decoded thumb RAM ~30%
THUMB_PX = 256
# cache filenames embed THUMB_PX: a size change must not be shadowed by
# entries generated at the old size
_LEGACY_THUMB_RE = re.compile(r"^[0-9a-f]{16}\.(jpg|png|json)$")


def _cleanup_legacy_thumbs():
    marker = os.path.join(THUMB_CACHE, ".v256_cleaned")
    if os.path.exists(marker):
        return
    try:
        for name in os.listdir(THUMB_CACHE):
            if _LEGACY_THUMB_RE.match(name):
                try:
                    os.remove(os.path.join(THUMB_CACHE, name))
                except OSError:
                    pass
        with open(marker, "w", encoding="utf-8") as f:
            f.write("1")
    except OSError:
        pass


# audio-free remuxes for hover previews: WebKitGTK blocks the main thread for
# seconds when a muted <video> with an audio track is stopped (see preview_cache)
PREVIEW_CACHE_DIR = os.path.join(DATABASE_DIR, "preview_cache")
os.makedirs(PREVIEW_CACHE_DIR, exist_ok=True)
# fit-to-screen JPEGs for the viewer's instant open (see gallery_display route)
DISPLAY_CACHE_DIR = os.path.join(DATABASE_DIR, "display_cache")
os.makedirs(DISPLAY_CACHE_DIR, exist_ok=True)
VIEWER_DISPLAY_LONG_EDGE = 2560


def _display_cache_path_raw(full, suffix, stat_info=None, version="display-v3"):
    """Suffix-specified display key; accepts pre-unlink stat identity."""
    if stat_info is None:
        st = os.stat(full)
        size, mtime_ns = st.st_size, st.st_mtime_ns
    else:
        mtime_ns, size = stat_info
    identity = f"{version}:{os.path.realpath(full)}:{size}:{mtime_ns}"
    return os.path.join(DISPLAY_CACHE_DIR, hashlib.sha256(identity.encode()).hexdigest()[:24] + suffix)


def _display_cache_path(full):
    st = os.stat(full)
    # Version the derived format and source bytes, not only the pathname.
    identity = f"display-v3:{os.path.realpath(full)}:{st.st_size}:{st.st_mtime_ns}"
    suffix = ".png" if _thumb_alpha_hint(full) else ".jpg"
    return os.path.join(DISPLAY_CACHE_DIR, hashlib.sha256(identity.encode()).hexdigest()[:24] + suffix)


def _thumb_cache_path(full, thumb_ext=".jpg"):
    # .png and .jpg are separate cache files for the same key: an old
    # flattened JPEG of a transparent source must never be mistaken for a
    # transparency-preserving thumbnail
    return os.path.join(THUMB_CACHE, hashlib.sha256(full.encode()).hexdigest()[:16] + f"t{THUMB_PX}" + thumb_ext)


DISPLAY_CACHE_MAX_BYTES = 512 * 1024 * 1024
THUMB_CACHE_MAX_BYTES = 256 * 1024 * 1024
_CACHE_PRUNE_EVERY = 100
_cache_writes_since_prune = 0
_cache_prune_lock = threading.Lock()


def _prune_cache_dir(cache_dir, max_bytes):
    """Delete the oldest cache files until the directory fits max_bytes."""
    try:
        names = os.listdir(cache_dir)
    except OSError:
        return 0
    entries = []
    total = 0
    for name in names:
        if name.endswith(".tmp"):
            continue
        path = os.path.join(cache_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            st = os.stat(path)
        except OSError:
            continue
        entries.append((st.st_mtime, st.st_size, path))
        total += st.st_size
    if total <= max_bytes:
        return 0
    removed = 0
    for _mtime, size, path in sorted(entries):
        if total <= max_bytes:
            break
        try:
            os.remove(path)
            total -= size
            removed += 1
        except OSError:
            pass
    return removed


def _prune_generated_caches(force=False):
    """Bound display and thumbnail caches; called at startup and periodically."""
    global _cache_writes_since_prune
    with _cache_prune_lock:
        if not force:
            _cache_writes_since_prune += 1
            if _cache_writes_since_prune < _CACHE_PRUNE_EVERY:
                return 0
        _cache_writes_since_prune = 0
        removed = _prune_cache_dir(DISPLAY_CACHE_DIR, DISPLAY_CACHE_MAX_BYTES)
        removed += _prune_cache_dir(THUMB_CACHE, THUMB_CACHE_MAX_BYTES)
        return removed


def _evict_caches(full, stat_info=None):
    """Drop thumb, preview-remux and display cache entries for a file.

    ``stat_info`` is the old ``(mtime_ns, size)`` identity captured before a
    dedup replacement unlinks the file. Manual delete paths call this before
    unlink and can leave it unset.
    """
    try:
        evict_preview(full, PREVIEW_CACHE_DIR, stat_info=stat_info)
    except TypeError:
        # Keep compatibility with preview-cache adapters from older bundles.
        try:
            evict_preview(full, PREVIEW_CACHE_DIR)
        except Exception:
            pass
    except Exception:
        pass
    for thumb_ext in (".png", ".jpg", ".json"):
        try:
            os.remove(_thumb_cache_path(full, thumb_ext))
        except OSError:
            pass
    for ver in ("display-v3", "display-v2"):
        for suf in (".png", ".jpg"):
            try:
                os.remove(_display_cache_path_raw(full, suf, stat_info, version=ver))
            except OSError:
                pass


def _dedup_replaced_cleanup(old_path, stat_info=None):
    """Remove stale gallery/history rows and caches after a keep-larger swap.

    This runs from a download worker thread after the dedup store confirms
    the old physical file was unlinked. Exact canonical path identity is used;
    a same-named file in another folder is never removed.
    """
    fn = os.path.basename(old_path)
    _forget_fp_cache_path(old_path)
    try:
        _evict_caches(old_path, stat_info=stat_info)
    except Exception as e:
        print("Dedup replace cache-evict error:", e)

    removed = False
    removed_id = None
    stored_path = None
    try:
        old_key = shared.gallery_path_key(old_path)
        with shared._GALLERY_LOCK:
            gallery = shared.load_gallery()
            for index, item in enumerate(gallery.get("images", [])):
                # a row at old_path must carry its basename — prefilter by
                # name so one replacement doesn't realpath the whole library
                if item.get("filename") != fn:
                    continue
                if shared.gallery_path_key(item.get("filepath"), master_root=MASTER_FOLDER) == old_key:
                    removed_id = item.get("id")
                    stored_path = item.get("filepath")
                    if removed_id:
                        shared._store().delete(removed_id)
                    gallery["images"].pop(index)
                    removed = True
                    shared.drop_gallery_path_index(item)
                    break
    except Exception as e:
        print("Dedup replace gallery cleanup error:", e)

    try:
        for k in list(_TS_CACHE):
            if isinstance(k, tuple) and k and k[0] in (stored_path, old_path):
                _TS_CACHE.pop(k, None)
    except Exception:
        pass

    try:
        target = stored_path or old_path
        removed_h = DatabaseManager.remove_image_history_by_filepath(target)
        if not removed_h and not stored_path:
            # no gallery row — history may store the master-relative form
            # while old_path is absolute (exact-match delete can't see it)
            rel = os.path.relpath(old_path, MASTER_FOLDER).replace("\\", "/")
            if not rel.startswith(".."):
                DatabaseManager.remove_image_history_by_filepath(rel)
    except Exception as e:
        print("Dedup replace history cleanup error:", e)

    # Always announce the swap: without the row the UI never learns the file
    # died and its log card lingers (fallback path in the master-relative
    # form the front-end cards carry). A no-match emission is harmless.
    emit_fp = stored_path if stored_path else os.path.relpath(old_path, MASTER_FOLDER)
    socketio.emit("image_deleted", {
        "id": removed_id, "filename": fn, "filepath": emit_fp,
    })


shared.dedup_replaced_hook = _dedup_replaced_cleanup
shared.history_delete_hook = DatabaseManager.remove_image_history_by_filepath


def _thumb_alpha_hint(full):
    """Cheap alpha probe from the image/stream header (no pixel decode).
    Memoized per stat-version in-process; the .json sidecar persists it across
    restarts. False on unreadable files — a broken header also defeats
    generation and falls through to the error path."""
    ext = os.path.splitext(full)[1].lower()
    if ext in (".jpg", ".jpeg"):
        return False
    try:
        st = os.stat(full)
        memo_key = (full, st.st_mtime_ns, st.st_size)
    except OSError:
        return False
    cached = _alpha_hint_cache.get(memo_key)
    if cached is None:
        probed = False
        if ext in EXTENSIONS_IMAGE and ext != ".jxl":
            try:
                with Image.open(full) as im:
                    cached = "A" in im.getbands() or "transparency" in im.info
                probed = True
            except Exception:
                probed = False
        if not probed:
            try:
                proc = media_sandbox.run_media(
                    ["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe", "-select_streams", "v:0",
                     "-show_entries", "stream=pix_fmt", "-of", "csv=p=0", full],
                    capture_output=True, text=True, timeout=20, check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                fmt = (proc.stdout or "").strip().lower()
                # pal8 carries GIF/PNG-8 transparency through the palette
                cached = fmt.startswith(
                    ("rgba", "bgra", "argb", "abgr", "ya", "yuva", "gbrap", "pal8"))
            except FileNotFoundError:
                try:
                    with Image.open(full) as im:
                        cached = "A" in im.getbands() or "transparency" in im.info
                except Exception:
                    cached = False
            except Exception:
                cached = False
        if len(_alpha_hint_cache) >= _ALPHA_HINT_MAX:
            _alpha_hint_cache.clear()
        _alpha_hint_cache[memo_key] = cached
    return cached


def _thumb_source_version(full):
    st = os.stat(full)
    return [st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def _remember_thumb_kind(full, suffix):
    from core.atomic_io import write_json
    try:
        write_json(_thumb_cache_path(full, ".json"), {
            "version": _thumb_source_version(full), "suffix": suffix}, backup=False)
    except OSError:
        pass  # A missing hint may cost a header probe, never a thumbnail.


def _thumb_want_fast(full):
    """Disk/json-only want decision: NEVER decodes the source (no alpha
    probe). None when undecidable without a probe — the calling route then
    decides whether to probe (generation) or fast-fail (serving)."""
    import json
    try:
        with open(_thumb_cache_path(full, ".json"), encoding="utf-8") as stream:
            hint = json.load(stream)
        suffix = hint.get("suffix")
        if suffix in (".png", ".jpg") and hint.get("version") == _thumb_source_version(full):
            return _thumb_cache_path(full, suffix), "image/png" if suffix == ".png" else "image/jpeg"
    except (OSError, ValueError, AttributeError):
        pass
    if os.path.splitext(full)[1].lower() in EXTENSIONS_VIDEO:
        return _thumb_cache_path(full, ".jpg"), "image/jpeg"
    if os.path.isfile(_thumb_cache_path(full, ".png")):
        return _thumb_cache_path(full, ".png"), "image/png"
    return None


def _thumb_want(full):
    """Restore the cached format without opening the source on every launch.

    Old JPEG thumbnails still get a one-time alpha check, so legacy flattened
    transparent sources regenerate as PNG. Hints expire if the source changes:
    a mismatch (edited source) or a missing hint (legacy entry, renames never
    got one) drops the on-disk files so nobody serves stale pixels."""
    import json
    try:
        with open(_thumb_cache_path(full, ".json"), encoding="utf-8") as stream:
            hint = json.load(stream)
        trusted = hint.get("suffix") in (".png", ".jpg") and \
            hint.get("version") == _thumb_source_version(full)
    except (OSError, ValueError, AttributeError):
        trusted = False
    if not trusted and any(os.path.isfile(_thumb_cache_path(full, ext))
                           for ext in (".json", ".png", ".jpg")):
        _remove_stale_thumb(full)
    try:
        with open(_thumb_cache_path(full, ".json"), encoding="utf-8") as stream:
            suffix = json.load(stream).get("suffix")
    except (OSError, ValueError, AttributeError):
        suffix = None
    if suffix in (".png", ".jpg"):
        return _thumb_cache_path(full, suffix), "image/png" if suffix == ".png" else "image/jpeg"
    if os.path.splitext(full)[1].lower() in EXTENSIONS_VIDEO:
        suffix = ".jpg"
    elif os.path.isfile(_thumb_cache_path(full, ".png")):
        suffix = ".png"  # Only alpha-preserving thumbnails use this suffix.
    else:
        # A fresh (never-cached) source is about to be generated anyway —
        # probing alpha here decodes the whole file (pillow_jxl decodes at
        # open). Skip it: _cached_thumb derives alpha during generation, and
        # the serving routes re-derive the want after that writes the hint.
        suffix = None
    if suffix is None:
        return None, None
    _remember_thumb_kind(full, suffix)
    return _thumb_cache_path(full, suffix), "image/png" if suffix == ".png" else "image/jpeg"


def _preserve_converted_thumb(before, after):
    """Carry a ready thumbnail to the converted path without decoding pixels."""
    import shutil
    temporary = None
    try:
        # Do not open an uncached source just to decide that there is no cache.
        if not any(os.path.isfile(_thumb_cache_path(before, ext)) for ext in (".png", ".jpg")):
            return
        cached, _mime = _thumb_want(before)
        if not cached or not os.path.isfile(cached):
            return
        suffix = os.path.splitext(cached)[1]
        target = _thumb_cache_path(after, suffix)
        temporary = target + "." + str(threading.get_ident()) + ".tmp"
        shutil.copyfile(cached, temporary)
        os.replace(temporary, target)
        _remember_thumb_kind(after, suffix)
    except OSError:
        pass  # Cache failure must not break a verified image conversion.
    finally:
        if temporary and os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass


def _generate_thumb_bytes(full):
    """(bytes, cache_ext, mime): THUMB_PX thumb. Prefers one ffmpeg pass
    (no in-process decode, so a huge source costs a bounded child instead
    of a resident frame) and falls back to Pillow when ffmpeg is absent or
    fails. PNG (alpha kept, palette transparency included) for transparent
    sources; JPEG otherwise."""
    if not full or _allowed_image_base(os.path.realpath(full)) is None:
        raise RuntimeError(f"Refusing to thumbnail untrusted path: {full!r}")
    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    ext = os.path.splitext(full)[1].lower()
    if ext in EXTENSIONS_VIDEO:
        # VA-API decode + GPU scale measured ~45% faster than software for
        # 4K H.264 first-frame extraction; falls back to the software chain
        # unchanged when the hardware path is unavailable or fails
        endargs = ["-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"]
        vf_soft = f"scale={THUMB_PX}:{THUMB_PX}:force_original_aspect_ratio=decrease,pad={THUMB_PX}:{THUMB_PX}:(ow-iw)/2:(oh-ih)/2"
        cmd_soft = ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe", "-threads", "1", "-filter_threads", "1",
                    "-y", "-i", full, "-vframes", "1", "-ss", "0", "-vf", vf_soft, *endargs]
        if sys.platform.startswith("linux"):
            try:
                proc = media_sandbox.run_media(["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe", "-threads", "1", "-filter_threads", "1",
                                       "-hwaccel", "vaapi", "-hwaccel_output_format", "vaapi",
                                       "-y", "-i", full, "-vframes", "1", "-ss", "0",
                                       "-vf", f"scale_vaapi=w={THUMB_PX}:h={THUMB_PX}:force_original_aspect_ratio=decrease,hwdownload,format=nv12,format=yuvj420p",
                                       *endargs],
                                      capture_output=True, timeout=10, check=False,
                                      creationflags=no_window)
                if proc.returncode == 0 and proc.stdout:
                    return proc.stdout, ".jpg", "image/jpeg"
            except Exception:
                pass  # documented VAAPI probe: hardware decode unavailable on this system
        proc = media_sandbox.run_media(cmd_soft, capture_output=True, timeout=10,
                              check=False, creationflags=no_window)
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout, ".jpg", "image/jpeg"
        raise RuntimeError("ffmpeg frame extraction failed")
    def _pillow_thumb():
        # Isolated decode first (media sandbox child); local PIL fallback.
        fd, tmp = tempfile.mkstemp(prefix=".thumb-", suffix=".tmp")
        os.close(fd)
        try:
            res = media_sandbox.run_media_python(
                "thumb", {"src": full, "out": tmp, "thumb_px": THUMB_PX}, timeout=120)
            if res and res.get("ok"):
                with open(tmp, "rb") as fh:
                    return fh.read(), res["ext"], res["mime"]
        except Exception:
            pass
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return _pillow_thumb_local()

    def _pillow_thumb_local():
        try:
            with _decode_gate(full), Image.open(full) as source:
                img = source
                try:
                    orientation = img.getexif().get(0x0112)
                except Exception:
                    orientation = None
                if orientation:
                    try:
                        img = ImageOps.exif_transpose(img)
                    except Exception:
                        pass
                alpha = "A" in img.getbands() or "transparency" in img.info
                if alpha:
                    if img.mode != "RGBA":
                        img = img.convert("RGBA")
                    img.thumbnail((THUMB_PX, THUMB_PX), Image.Resampling.LANCZOS)
                    buf = io.BytesIO()
                    img.save(buf, format="PNG")
                    return buf.getvalue(), ".png", "image/png"
                img.draft("RGB", (THUMB_PX * 2, THUMB_PX * 2))
                if img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
                img.thumbnail((THUMB_PX, THUMB_PX), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=82)
                return buf.getvalue(), ".jpg", "image/jpeg"
        finally:
            _trim_decode_heap()

    try:
        small_non_jxl = ext != ".jxl" and os.path.getsize(full) <= _BIG_SOURCE_BYTES
    except OSError:
        small_non_jxl = False
    if small_non_jxl:
        try:
            return _pillow_thumb()
        except Exception:
            pass

    # image: one ffmpeg pass (alpha sources keep PNG), isolating large/JXL decodes
    vf = (f"scale={THUMB_PX}:{THUMB_PX}:force_original_aspect_ratio=decrease"
          ":flags=lanczos")
    if _thumb_alpha_hint(full):
        codec, thumb_ext, mime = (["-f", "image2pipe", "-vcodec", "png", "pipe:1"],
                                  ".png", "image/png")
    else:
        codec, thumb_ext, mime = (["-f", "image2pipe", "-vcodec", "mjpeg",
                                   "-q:v", "4", "pipe:1"], ".jpg", "image/jpeg")
    proc = None
    with _thumb_child_slot:
        try:
            proc = media_sandbox.run_media(
                ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe", "-y", "-i", full, "-vframes", "1",
                 "-vf", vf, *codec], capture_output=True, timeout=120,
                check=False, creationflags=no_window)
        except FileNotFoundError:
            proc = None
    if proc is not None and proc.returncode == 0 and proc.stdout:
        return proc.stdout, thumb_ext, mime
    # Pillow fallback when ffmpeg is not installed (e.g. stock Windows) or fails
    return _pillow_thumb()


_BIG_SOURCE_BYTES = 12 * 1024 * 1024
_big_decode_slot = threading.Semaphore(1)
_thumb_child_slot = threading.Semaphore(2)


def _decode_gate(full):
    # Path trust boundary: decodes are the expensive/unsafe operation, so
    # refuse anything outside the master + extra gallery roots outright.
    real = os.path.realpath(full or "")
    if _allowed_image_base(real) is None:
        raise OSError(f"Refusing to decode untrusted path: {full!r}")
    try:
        big = os.path.getsize(real) > _BIG_SOURCE_BYTES
    except OSError:
        big = False
    return _big_decode_slot if big else contextlib.nullcontext()


def _trim_decode_heap():
    """A 79MP JXL decode peaks ~700MB (raw frame held twice by pillow_jxl and
    PIL, ~9 bytes/px); glibc keeps that arena resident so the RSS ratchets
    toward GBs over a browsing session. Hand freed blocks back to the OS after
    each decode (Linux-only; no-op elsewhere)."""
    if _libc is None:
        return
    try:
        _libc.malloc_trim(0)
    except Exception:
        pass


def _cap_malloc_arenas():
    """Python threads each get their own 64MB glibc arena, so a few concurrent
    decodes fragment the heap and RSS never comes back down. Two arenas keep
    the post-decode floor near the idle baseline."""
    if _libc is None:
        return
    try:
        _libc.mallopt(-8, 2)  # M_ARENA_MAX
    except Exception:
        pass


def _thumb_cache_write(data, thumb_ext, full):
    """Atomic disk write + versioned hint for a freshly generated thumb."""
    cache_path = _thumb_cache_path(full, thumb_ext)
    tmp = f"{cache_path}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, cache_path)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    _remember_thumb_kind(full, thumb_ext)
    _prune_generated_caches()
    return _thumb_cache_path(full, thumb_ext)


def _dedup_shared_decode_thumb(path, source):
    """Rescan hook: the dedup job just decoded `path` — persist a thumbnail for
    it if none exists. Generation is one ffmpeg pass (no second in-process
    decode), so the caller's decode is not reused."""
    try:
        for ext in (".png", ".jpg"):
            if os.path.isfile(_thumb_cache_path(path, ext)):
                return
    except OSError:
        pass
    data, thumb_ext, _mime = _generate_thumb_bytes(path)
    _thumb_cache_write(data, thumb_ext, path)


def _cached_thumb(full):
    """THUMB_PX thumb on disk under thumb_cache — survives restarts, nothing in
    RAM. The disk thumb is trusted only through the versioned hint: legacy
    entries and edited sources regenerate, not serve stale. Exceptions aren't
    cached, so a mid-download read retries next request. Returns
    (cache_path, mime); .png and .jpg caches never collide on one key."""
    cache_path, mime = _thumb_want(full)
    if cache_path and os.path.isfile(cache_path):
        return cache_path, mime
    data, thumb_ext, mime = _generate_thumb_bytes(full)
    cache_path = _thumb_cache_write(data, thumb_ext, full)
    return cache_path, "image/jpeg" if thumb_ext == ".jpg" else "image/png"


def _remove_stale_thumb(full):
    """Invalidate unusable thumb entries for `full` — only when a hint exists
    but disagrees with the source, or a legacy file sits with no hint."""
    for thumb_ext in (".json", ".png", ".jpg"):
        try:
            p = _thumb_cache_path(full, thumb_ext)
            if os.path.isfile(p):
                os.remove(p)
        except OSError:
            pass


# gallery page returns, then the browser starts asking for its thumbs —
# generate them onto disk here first with a bounded background pool, so
# browser requests share existing work and hit the cache instead of
# paying ~100-300ms of PNG decode each. Failures aren't cached, so the
# browser request still retries.
_thumb_warm_pool = ThreadPoolExecutor(max_workers=min(2, max(2, (os.cpu_count() or 4) // 2)), thread_name_prefix="thumbwarm")
# own pool: a remux can run minutes (ffmpeg timeout), never block thumb workers
_preview_warm_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="previewwarm")
# in-flight thumb decodes: warm pool + the 6 browser connections hit the same
# page seconds apart — without this, every PNG is decoded twice per fresh page
_thumb_inflight = {}
_thumb_inflight_lock = threading.RLock()
_preview_inflight = {}
_preview_inflight_lock = threading.RLock()

def _warm_preview(full):
    try:
        _background_mute_hold()  # image opens own the box first
        preview_path(full, PREVIEW_CACHE_DIR)
    except Exception as e:
        print("Preview remux failed:", full, e)


def _queue_thumb_warm(full, background=False):
    return submit_shared(_thumb_warm_pool, _thumb_inflight,
                         _thumb_inflight_lock, full, _warm_thumb,
                         max_pending=32 if background else None)


def _queue_preview_warm(full):
    return submit_shared(_preview_warm_pool, _preview_inflight,
                         _preview_inflight_lock, full, _warm_preview,
                         max_pending=8)


def _warm_thumb(full):
    try:
        _background_mute_hold()  # image opens own the box first
        _cached_thumb(full)
    except Exception:
        pass
    # Audio probes/remuxes belong to the separate preview pool. Thumbnail
    # requests must never wait for minutes of preview work.


def warm_page_thumbs(images):
    for img in images:
        fp = img.get("filepath")
        if fp:
            afp = os.path.join(MASTER_FOLDER, fp)
            _queue_thumb_warm(afp, background=True)
            # Video conversion starts on hover, not for every search result.


def _send_thumb(cache_path, mimetype: str | None = "image/jpeg"):
    """Serve the disk-cached THUMB_PX thumb. no-cache: the browser keeps the copy
    but revalidates, so a deleted source 404s instead of showing a ghost."""
    resp = send_file(cache_path, mimetype=mimetype, conditional=True)
    resp.headers["Cache-Control"] = "private, no-cache"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return resp


def _serve_stale_thumb(full):
    """Deleted-source fallback: any existing thumb (old JPEG included) still
    beats a broken icon."""
    for path, mime in ((_thumb_cache_path(full, ".png"), "image/png"),
                       (_thumb_cache_path(full, ".jpg"), "image/jpeg")):
        if os.path.exists(path):
            return _send_thumb(path, mime)
    return "Image was deleted", 404


def redirect_to_thumb(full_path):
    try:
        if os.path.isfile(full_path):
            hit = _thumb_want_fast(full_path)
            if hit and os.path.exists(hit[0]):
                return _send_thumb(hit[0], hit[1])
            # never stall a browser connection behind an open: miss during
            # mute answers at once; the viewer's card re-requests later
            if _viewer_mute_active():
                resp = make_response("", 503)
                resp.headers["Retry-After"] = "2"
                return resp
            want, mime = _thumb_want(full_path)
            if want and os.path.exists(want):
                return _send_thumb(want, mime)
            _background_mute_hold()  # an open image owns the decode cores first
            path, mime = _cached_thumb(full_path)
        else:
            return _serve_stale_thumb(full_path)
        return _send_thumb(path, mime)
    except Exception:
        return "Thumbnail generation failed", 415

@app.route("/api/gallery/thumb/<path:filepath>")
def gallery_thumb(filepath):
    full = _safe_gallery_path(filepath)
    root = None if full is None else _allowed_image_base(full)
    # bare startswith is CodeQL's containment barrier (a helper call is not)
    if full is None or root is None or not full.startswith(root + os.sep):
        return "Forbidden", 403
    # ponytail: cached thumb still beats a broken icon when the source was
    # deleted outside the app, so the stale fallback runs before isfile
    if not os.path.isfile(full):
        # auto-conversion renamed the sibling: generate the converted twin's
        # thumb instead of reporting the old path dead
        converted = os.path.splitext(full)[0] + ".jxl"
        if converted != full and os.path.isfile(converted):
            full = converted
        else:
            full = _recover_abs_filepath(full, filepath)
            root = _allowed_image_base(full)
            if root is None or not full.startswith(root + os.sep):
                return "Forbidden", 403
            if not os.path.isfile(full):
                return _serve_stale_thumb(full)
    root = _allowed_image_base(full)
    if root is None or not full.startswith(root + os.sep):
        return "Forbidden", 403
    hit = _thumb_want_fast(full)  # no decode on the serving path
    if hit and os.path.exists(hit[0]):
        return _send_thumb(hit[0], hit[1])
    # never stall behind an open: a miss during a viewer session (or an
    # in-flight image load) answers 503 at once, freeing the browser's few
    # connections — including the ones the display request itself needs.
    # _viewer_mute_active sweeps expired leases first: an abandoned close
    # beacon must mute thumbs for at most the lease TTL, not forever
    if _viewer_mute_active() and full not in _open_priority_files:
        resp = make_response("", 503)
        resp.headers["Retry-After"] = "2"
        return resp
    try:
        want, mime = _thumb_want(full)
        # the want-path check covers reruns; a stale flattened JPEG of an alpha
        # source lives on .jpg and is bypassed here by construction
        if want and os.path.exists(want):
            return _send_thumb(want, mime)
        # decode is already queued by warm_page_thumbs for this page — wait on
        # that single job instead of decoding the same PNG again on this
        # request thread (a missing entry is impossible in practice, but the
        # fallback submits so a stray request still generates)
        job = _queue_thumb_warm(full)
        if job is not None:
            job.result()
        # generation may have produced a different suffix (.png for alpha)
        # than the pre-hint want — re-derive rather than trust the stale path
        want, mime = _thumb_want(full)
        if want and os.path.exists(want):
            return _send_thumb(want, mime)
        raise RuntimeError("thumb generation failed")
    except Exception as e:
        if os.path.splitext(full)[1].lower() in EXTENSIONS_VIDEO:
            return "", 415
        print("Thumb generation error:", e)
        # اگه ارور داد، همون عکس اصلی رو بفرست تا والپیپر سیاه نشون نده!
        # non-media (planted .html/.svg) must not render inline on our origin
        resp = send_file(full, as_attachment=(
            os.path.splitext(full)[1].lower() not in (EXTENSIONS_IMAGE | EXTENSIONS_VIDEO)))
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
        return resp

@app.route("/api/gallery/warm_thumbs", methods=["POST"])
def warm_thumbs():
    """Viewer-close call: the cards whose thumbs 503'd under the viewer mute
    start generating the moment the mute lifts, instead of waiting on the
    client's retry ladder."""
    data = request.get_json(silent=True) or {}
    fps = data.get("filepaths") or []
    if not isinstance(fps, list):
        return jsonify({"queued": 0})
    queued = 0
    for fp in fps[:64]:
        if not isinstance(fp, str) or not fp:
            continue
        full = _safe_gallery_path(fp)
        root = None if full is None else _allowed_image_base(full)
        # bare startswith is CodeQL's containment barrier (a helper call is not)
        if full is None or root is None or not full.startswith(root + os.sep):
            continue
        if not os.path.isfile(full):
            continue
        if _thumb_want_fast(full):
            continue  # already cached — the retry refetch answers instantly
        _queue_thumb_warm(full)
        queued += 1
    return jsonify({"queued": queued})


def _gallery_stamp(images):
    # coarse change signal for route memos: size + total tags + fav count
    n_tags = n_favs = 0
    for i in images:
        t = i.get("tags", {})
        if isinstance(t, dict):
            n_tags += sum(len(v) for v in t.values() if isinstance(v, list))
        elif isinstance(t, list):
            n_tags += len(t)
        n_favs += bool(i.get("favourite"))
    return (len(images), n_tags, n_favs)

_sources_cache = {"key": None, "at": 0.0, "data": None}

@app.route("/api/gallery/embedded_site", methods=["GET"])
def gallery_embedded_site():
    """The site name(s) the file itself carries — the viewer's badge uses this
    when the stored row's site is empty or folder-derived (HDD archives whose
    top folder is the artist, not the site)."""
    rel = (request.args.get("filepath") or "").replace("\\", "/")
    if not rel:
        return jsonify({"sites": [], "site": ""})
    full = _safe_gallery_path(rel)
    root = None if full is None else _allowed_image_base(full)
    # bare startswith is CodeQL's containment barrier (a helper call is not)
    if full is None or root is None or not full.startswith(root + os.sep):
        return jsonify({"sites": [], "site": ""})
    if not os.path.isfile(full):
        return jsonify({"sites": [], "site": ""})
    ext = os.path.splitext(full)[1].lower()
    if ext not in EXTENSIONS_IMAGE:
        return jsonify({"sites": [], "site": ""})
    meta = shared.read_image_metadata_bounded(full)
    if not meta:
        return jsonify({"sites": [], "site": ""})
    try:
        sites, _t = shared.parse_meta(meta)
    except Exception:
        sites = []
    return jsonify({"sites": sites, "site": sites[0] if sites else ""})


@app.route("/api/gallery/sources", methods=["GET"])
def get_gallery_sources():
    search = request.args.get("search", "").lower().strip()
    fav_only = request.args.get("favourites", "").lower() == "true"
    type_filter_raw = request.args.get("type", "all").lower().strip()
    type_filters = [t.strip() for t in type_filter_raw.split(",") if t.strip()] if type_filter_raw and type_filter_raw != "all" else []
    rating_filter_raw = request.args.get("rating", "").lower().strip()
    rating_filters = [r.strip() for r in rating_filter_raw.split(",") if r.strip()] if rating_filter_raw else []
    ts_range = _parse_ts_range()
    images = shared.load_gallery().get("images", [])
    # ponytail: full pass over every image per poll — memoize per query for
    # _FP_CACHE_TTL, invalidated by the coarse gallery stamp
    key = (search, fav_only, tuple(type_filters), tuple(rating_filters), ts_range, _gallery_stamp(images))
    now = time.time()
    if _sources_cache["key"] == key and now - _sources_cache["at"] < _FP_CACHE_TTL:
        return jsonify(_sources_cache["data"])
    images = _filter_gallery(images, search, [], fav_only, type_filters, rating_filters)
    counts = {}
    for img in images:
        s = shared.normalize_site(img.get("site", ""))
        if not s:
            continue  # unattributed (external archives) — not a source
        counts[s] = counts.get(s, 0) + 1
    _sources_cache["key"] = key
    _sources_cache["at"] = now
    _sources_cache["data"] = counts
    return jsonify(counts)

@app.route("/api/gallery/delete", methods=["POST"])
def delete_gallery_image():
    data = _json_dict()
    if data is None:
        return jsonify({"success": False, "error": "JSON object required"}), 400
    img_id = data.get("id")
    if not img_id:
        return jsonify({"success": False, "error": "id required"}), 400
    return _delete_gallery_item(img_id=img_id)


def _tags_from_file(full):
    """The tags the file itself carries (embedded when it was downloaded).

    The embedded copy is the durable one: gallery.json can lose a record —
    batched write plus a hard kill, a corrupt file quarantined on load — while
    the file keeps every tag. Restoring from it is local, free, and works for
    sites with no md5 API. Falls back to the folder name (a hint, never a
    substitute) when the file carries nothing. Also returns the embedded site
    names (first = where it was downloaded from) — the reliable attribution
    when the user moved a tags directory out of its site folder.
    """
    # bounded reader: our metadata sits in the head/tail window, so a rescan
    # never loads a whole video just to look for a tag block (full reader
    # stays for verify-after-write paths in the JXL worker/md5 refetch)
    meta = shared.read_image_metadata_bounded(full)
    if not meta:
        return [], {"tag": []}
    try:
        sites, tags = shared.parse_meta(meta)
    except Exception:
        return [], {"tag": []}
    return sites, (tags if shared.count_tags(tags) else {"tag": []})


def _scan_and_merge_gallery():
    """Walk configured roots and merge by canonical file path, not basename.

    The master tree is scanned first. A same-name file under an extra root is
    not treated as a move when the master copy still exists (legacy root
    precedence). Different paths inside the master tree remain separate rows.
    A unique stale row can still be adopted when its file has genuinely moved.
    """
    gallery = shared.load_gallery()
    images = gallery.setdefault("images", [])
    count_added = count_fixed = count_checked = 0

    initial_ids = [item.get("id") or item.get("filename") for item in images]
    initial_ids = [gid for gid in initial_ids if gid is not None]
    initial_id_set = set(initial_ids)
    cached_tags = shared.gallery_tags_for(initial_ids) if initial_ids else {}

    def _stored(img):
        if img.get("tags") is not None:
            return img["tags"]
        gid = img.get("id") or img.get("filename")
        if gid is None:
            return {}
        if gid in initial_id_set:
            return cached_tags.get(gid) or {}
        return shared.entry_tags(img)

    fp_cache = {}
    fp_by_name = {}
    fp_paths = set()

    roots = _gallery_roots()
    for root in roots:
        try:
            _ensure_root_link(root)
        except OSError:
            pass

    by_path = {}
    by_name = {}
    for item in images:
        fn = item.get("filename")
        if fn:
            by_name.setdefault(fn, []).append(item)
        key = shared.gallery_path_key(item.get("filepath"), master_root=MASTER_FOLDER)
        if key:
            by_path[key] = item

    master_names = set()
    adopted_ids = set()
    master_real = os.path.realpath(MASTER_FOLDER)
    scan_roots = [(master_real, True)] + [(root, False) for root in roots]

    def _stored_full(item):
        stored = item.get("filepath") or ""
        if not stored:
            return ""
        return os.path.realpath(stored if os.path.isabs(stored)
                                else os.path.join(MASTER_FOLDER, stored))

    def _orphan_candidates(fn):
        rows = [item for item in by_name.get(fn, [])
                if (item.get("id") or id(item)) not in adopted_ids
                and item.get("filepath")
                and not os.path.isfile(_stored_full(item))]
        return rows

    for walk_root, is_master in scan_roots:
        for root, dirs, files in os.walk(walk_root):
            # Internal cache directories are not gallery content.
            dirs[:] = [d for d in dirs if d != ".remsdl" and d != "__pycache__"]
            for fn in files:
                ext = os.path.splitext(fn)[1].lower()
                if ext not in EXTENSIONS_IMAGE and ext not in EXTENSIONS_VIDEO:
                    continue
                full = os.path.join(root, fn)
                try:
                    mtime = os.path.getmtime(full)
                except OSError:
                    continue
                rel = os.path.relpath(full, walk_root)
                cache_stored = rel if is_master else full
                cache_key = shared.gallery_path_key(full)
                if cache_key:
                    fp_cache["__path__:" + cache_key] = cache_stored
                fp_paths.add(cache_stored)
                if not is_master:
                    fp_paths.add("/".join([
                        _ROOTS_LINK_DIR, _root_key(walk_root),
                        rel.replace("\\", "/")]))
                fp_by_name.setdefault(fn, []).append(cache_stored)
                fp_cache.setdefault(fn, cache_stored)
                if is_master:
                    stored = rel
                    master_names.add(fn)
                else:
                    stored = "/".join([_ROOTS_LINK_DIR, _root_key(walk_root),
                                       rel.replace("\\", "/")])
                    # Keep the historical master-root precedence for a twin
                    # across roots. Same-basename files inside the master root
                    # are not collapsed and have distinct path identities.
                    if fn in master_names:
                        continue

                path_key = shared.gallery_path_key(stored, master_root=MASTER_FOLDER)
                existing = by_path.get(path_key)
                parts = rel.replace("\\", "/").split("/")
                # Folder names are a hint, never a source: a top folder like
                # "Ringeko-Chan" is the artist/archive, not a site. A folder
                # only attributes when it normalizes to a canonical site
                # (the master tree's site folders) — everything else is "".
                folder_site = shared.normalize_site(parts[0]) if len(parts) > 1 else ""
                _CANON = set(shared.SITE_CANONICAL.values())

                if existing is None:
                    # A uniquely identifiable prior row whose old file is gone
                    # may follow a moved image into another root. Avoid
                    # guessing when several same-name rows are present.
                    candidates = _orphan_candidates(fn)
                    if len(candidates) == 1:
                        with shared._GALLERY_LOCK:
                            existing = candidates[0]
                            old_key = shared.gallery_path_key(existing.get("filepath"), master_root=MASTER_FOLDER)
                            if old_key:
                                by_path.pop(old_key, None)
                            existing["filepath"] = stored
                            existing["meta_mtime"] = mtime
                            by_path[path_key] = existing
                        adopted_ids.add(existing.get("id") or id(existing))
                        count_fixed += 1
                        # If the row's tags are already durable, no need to
                        # reread metadata just because it changed roots.
                        continue

                if existing is None and ext == ".jxl":
                    # JXL auto-conversion changes the suffix in place. Adopt
                    # only a stale same-directory/same-stem image row.
                    stem = os.path.splitext(fn)[0]
                    for item in by_name.get(stem + ".jpg", []) + by_name.get(stem + ".png", []) + by_name.get(stem + ".jpeg", []):
                        prev_full = _stored_full(item)
                        if os.path.isfile(prev_full):
                            continue
                        if os.path.dirname(prev_full) != os.path.dirname(os.path.realpath(full)):
                            continue
                        with shared._GALLERY_LOCK:
                            old_key = shared.gallery_path_key(item.get("filepath"), master_root=MASTER_FOLDER)
                            if old_key:
                                by_path.pop(old_key, None)
                            item["filename"], item["filepath"] = fn, stored
                            item["meta_mtime"] = mtime
                            by_path[path_key] = item
                            by_name.setdefault(fn, []).append(item)
                        existing = item
                        count_fixed += 1
                        break

                if existing is not None:
                    with shared._GALLERY_LOCK:
                        if not existing.get("filepath"):
                            existing["filepath"] = stored
                            by_path[path_key] = existing
                            count_fixed += 1
                        # Rows created before folder names stopped being sources
                        # carry the artist/archive folder as their site — drop it.
                        # Embedded metadata re-attributes when tags refresh.
                        ex_site = existing.get("site")
                        if ex_site:
                            ex_norm = shared.normalize_site(ex_site)
                            if ex_norm == "unknown" or (ex_norm == folder_site
                                                        and ex_norm not in _CANON):
                                existing["site"] = ""
                                count_fixed += 1
                        have = _stored(existing)
                        if shared.count_tags(have) <= 1 and existing.get("meta_mtime") != mtime:
                            existing["meta_mtime"] = mtime
                            count_checked += 1
                            file_sites, file_tags = _tags_from_file(full)
                            if shared.count_tags(file_tags) > shared.count_tags(have):
                                existing["tags"] = file_tags
                                if file_sites and existing.get("site") != shared.normalize_site(file_sites[0]):
                                    existing["site"] = shared.normalize_site(file_sites[0])
                                count_fixed += 1
                        elif not existing.get("site"):
                            # legacy row whose tags were imported back when
                            # folder names counted as sites: its embedded site
                            # was read but never written, so the row is
                            # invisible under every site filter. One metadata
                            # re-read repairs attribution; a file that names
                            # no site marks itself attempted (negative
                            # meta_mtime) so the rescan doesn't pay for it
                            # again until the file changes.
                            repaired = existing.get("meta_mtime")
                            if repaired is None or repaired >= 0 or -repaired != mtime:
                                file_sites, _ftags = _tags_from_file(full)
                                for s in file_sites:
                                    norm = shared.normalize_site(s)
                                    if norm in _CANON:
                                        existing["site"] = norm
                                        count_fixed += 1
                                        break
                                if not existing.get("site"):
                                    existing["meta_mtime"] = -mtime
                    continue

                tag = parts[1] if len(parts) > 2 else ""
                sites, tags = _tags_from_file(full)
                if not shared.count_tags(tags) and tag:
                    tags = {"tag": [tag]}
                attributed = shared.normalize_site(sites[0]) if sites else folder_site
                if attributed not in _CANON:
                    attributed = ""
                entry = {
                    "id": shared.gallery_id_for_path(
                        attributed, stored, fn, master_root=MASTER_FOLDER),
                    "filename": fn, "filepath": stored,
                    "site": attributed,
                    "tags": tags, "favourite": False,
                    "downloaded_at": datetime.fromtimestamp(mtime).isoformat(),
                }
                if shared.count_tags(tags) <= 1:
                    entry["meta_mtime"] = mtime
                with shared._GALLERY_LOCK:
                    images.append(entry)
                    by_path[path_key] = entry
                    by_name.setdefault(fn, []).append(entry)
                count_added += 1
                if count_added % 20 == 0:
                    socketio_emit("scan_progress", {
                        "added": count_added, "total": len(images)})

    # Collapse only duplicate rows for the SAME canonical path. Equal
    # basenames in separate folders are valid independent gallery entries.
    with shared._GALLERY_LOCK:
        if gallery["images"] is not images:
            # TTL auto-cull rebound the list while the walk was running:
            # re-attach the scan's own appends so they survive the save.
            # Cull-pruned rows are re-verified against disk first — their
            # files are gone, and blindly re-adding every scan-list row
            # would resurrect the ghosts the prune just removed.
            have = {shared.gallery_path_key(i.get("filepath"), master_root=MASTER_FOLDER)
                    for i in gallery["images"]}
            for img in images:
                k = shared.gallery_path_key(img.get("filepath"), master_root=MASTER_FOLDER)
                if not k or k in have:
                    continue
                fp = img.get("filepath") or ""
                probe = fp if os.path.isabs(fp) else os.path.join(MASTER_FOLDER, fp)
                if not os.path.isfile(probe):
                    continue
                gallery["images"].append(img)
            images = gallery["images"]
        seen = {}
        unique = []
        pathless = []
        for img in gallery["images"]:
            key = shared.gallery_path_key(img.get("filepath"), master_root=MASTER_FOLDER)
            if not key:
                pathless.append(img)
                continue
            prev = seen.get(key)
            if prev is None:
                seen[key] = img
                unique.append(img)
            else:
                t_img = _stored(img)
                t_prev = _stored(prev)
                if shared.count_tags(t_img) > shared.count_tags(t_prev):
                    prev["tags"] = t_img
                if img.get("favourite"):
                    prev["favourite"] = True
        # A pathless legacy twin (pre-path record) merges into its UNIQUE
        # same-name pathed row — same merge rules as same-path duplicates.
        # Several pathed same-name rows make the twin ambiguous: keep it.
        by_fn_pathed = {}
        for img in unique:
            by_fn_pathed.setdefault(img.get("filename"), []).append(img)
        for img in pathless:
            twins = by_fn_pathed.get(img.get("filename") or "", [])
            if len(twins) != 1:
                unique.append(img)
                continue
            prev = twins[0]
            t_img = _stored(img)
            t_prev = _stored(prev)
            if shared.count_tags(t_img) > shared.count_tags(t_prev):
                prev["tags"] = t_img
            if img.get("favourite"):
                prev["favourite"] = True
            count_fixed += 1
        gallery["images"] = unique
    fp_cache["__by_name__"] = fp_by_name
    fp_cache["__paths__"] = fp_paths
    _fp_cache["data"] = fp_cache
    _fp_cache["at"] = time.time()
    return gallery, count_added, count_fixed, count_checked

def _hash_missing_dedup(gallery):
    """Backfill dedup records for gallery images that were never hashed
    (files dropped into the folder manually). Safe to call after every scan.
    Also generates the sites' hash formats for stored images that predate
    source hashing — one resumable pass; a no-op once every row has hashes."""
    try:
        from core.dedup_store import get_store, set_rescan_thumb_hook
        # the signature jobs decode every unhashed file; building the thumb
        # from that same decode halves the cold-cache work for new files
        set_rescan_thumb_hook(_dedup_shared_decode_thumb)
        entries = []
        for img in gallery["images"]:
            rel = img.get("filepath") or ""
            if not rel or os.path.splitext(rel)[1].lower() not in EXTENSIONS_IMAGE:
                continue
            full = os.path.join(MASTER_FOLDER, rel)
            if os.path.isfile(full):
                entries.append((full, img.get("site")))
        n = get_store().add_missing(entries)
        set_rescan_thumb_hook(None)
        if n:
            print(f"Backfilled {n} dedup records for unhashed images")
        get_store().backfill_source_hashes()
        return n
    except Exception as e:
        print("Dedup backfill error:", e)
        try:
            from core.dedup_store import set_rescan_thumb_hook
            set_rescan_thumb_hook(None)
        except Exception:
            pass
        return 0

# one scan at a time: a manual rescan racing the deferred startup scan runs
# two unlocked walkers over the same resident list
_rescan_gate = threading.Lock()

@app.route("/api/gallery/rescan", methods=["POST"])
def rescan_gallery():
    # os.walk the whole library + dedup hashing takes seconds — a sync
    # request holds the connection the whole time; run it in a thread and
    # announce completion over the existing socket
    def _rescan():
        if not _rescan_gate.acquire(blocking=False):
            socketio.emit("gallery_rescan_done", {"success": True, "skipped": True})
            return
        try:
            gallery, count_added, count_fixed, _checked = _scan_and_merge_gallery()
            _TS_CACHE.clear()
            # deleted files must not linger as empty gallery cards until the
            # next restart — the startup prune alone left them visible all
            # session (manual rescans run far more often)
            with shared._GALLERY_LOCK:
                removed_names = _prune_dead_gallery_entries(gallery)
            for item in removed_names:
                socketio.emit("image_deleted", item)
            try:
                from core.dedup_store import get_store
                count_removed_records = get_store().count_missing_files()
            except Exception as e:
                print("Dedup sweep error:", e)
                count_removed_records = 0
            # SAVE BEFORE the dedup backfill: hashing 11k newly found images
            # takes many minutes — closing the app mid-hash (daemon thread)
            # used to discard the whole scan, so the folder read "as if it
            # was never added". Persist first, refresh the UI, hash after.
            shared.save_gallery(gallery)
            try:
                from core.gallery_store import get_store as get_gallery_store
                get_gallery_store().checkpoint()
            except Exception:
                pass
            socketio.emit("gallery_rescan_done", {
                "success": True, "added": count_added, "fixed": count_fixed,
                "removed_entries": len(removed_names),
                "removed_records": 0,
                "retained_records": count_removed_records})
            shared.start_dims_backfill()
            _hash_missing_dedup(gallery)
            _heal_bare_gallery_tags()
        except Exception as e:
            print("Rescan error:", e)
            socketio.emit("gallery_rescan_done", {"success": False})
        finally:
            _rescan_gate.release()
    threading.Thread(target=_rescan, daemon=True).start()
    return jsonify({"success": True, "started": True})

@app.route("/test/emit_startup_rescan", methods=["POST"])
def _test_emit_startup_rescan():  # pragma: no cover — headless E2E only
    if not os.environ.get("REMS_E2E_SIGNALS"):
        from flask import abort
        abort(404)
    payload = request.get_json(silent=True) or {}
    payload.setdefault("success", True)
    payload.setdefault("startup", True)
    socketio.emit("gallery_rescan_done", payload)
    return jsonify({"ok": True})

@app.route("/api/gallery/import", methods=["POST"])
def import_gallery_from_history():
    from core.shared import tags_dict_from_lists
    hist = DatabaseManager.load_image_history()
    # the filepath walk can scan the whole library — keep it outside the
    # gallery lock so downloads/favourites don't stall behind filesystem I/O
    fp_cache = _build_filepath_cache()
    with shared._GALLERY_LOCK:
        gallery = shared.load_gallery()
        existing_paths = {shared.gallery_path_key(i.get("filepath"), master_root=MASTER_FOLDER)
                          for i in gallery["images"] if i.get("filepath")}
        count = 0
        for entry in hist:
            fn = entry.get("filename", "")
            rel = _filepath_cache_lookup(fp_cache, entry) if fn else None
            path_key = shared.gallery_path_key(rel, master_root=MASTER_FOLDER) if rel else None
            if fn and path_key and path_key not in existing_paths:
                # a deleted image keeps its history name, but must not re-enter
                # the gallery as an empty (filepath-less) row.
                if not rel:
                    continue
                entry_tags = entry.get("tags", {})
                entry_artists = entry.get("artists", [])
                if isinstance(entry_tags, dict):
                    tags = entry_tags
                else:
                    tags = tags_dict_from_lists(entry_tags, entry_artists)
                gallery["images"].append({
                    "id": shared.gallery_id_for_path(entry.get("site", ""), rel,
                                                     fn, master_root=MASTER_FOLDER),
                    "filename": fn,
                    "filepath": rel,
                    "site": entry.get("site", ""),
                    "tags": tags,
                    "favourite": False,
                    "downloaded_at": ""
                })
                existing_paths.add(path_key)
                count += 1
        shared.save_gallery(gallery)
    return jsonify({"success": True, "imported": count})

@app.route("/api/ui_config", methods=["GET", "POST"])
def manage_ui_config():
    if request.method == "POST":
        changes = request.get_json(silent=True)
        if not isinstance(changes, dict):
            return jsonify({"error": "UI settings must be an object"}), 400
        if "performance_mode" in changes and changes["performance_mode"] not in ("lite", "full"):
            return jsonify({"error": "Invalid visual effects mode"}), 400
        # Allowlist: the frontend POSTs the whole loaded config back, so
        # unlisted keys are dropped silently (never persisted) instead of
        # rejecting the save. gallery_roots is deliberately NOT listed —
        # it is managed only by /api/gallery/roots, whose confinement
        # checks this route would bypass; dropping it here also means the
        # frontend's echo of the stored roots cannot overwrite them.
        _UI_CONFIG_KEYS = {
            "theme_mode", "performance_mode", "mute_auth_warnings",
            "wallpapers", "colors", "blur_ratings", "gallery_blur_nsfw",
            "viewer_zoom_pct", "fullscreen_key",
        }
        DatabaseManager.update_ui_config(
            {k: v for k, v in changes.items() if k in _UI_CONFIG_KEYS})
        return jsonify({"success": True})
    return jsonify(DatabaseManager.load_ui_config())


# ==========================================
# === PIXIV FOLLOWING NOTIFICATIONS ===
# ==========================================
# note: covered by test_pixiv_notifications even though the UI reads counts
# via /api/notifications?source=pixiv — keep the dedicated surface
@app.route("/api/pixiv/notifications", methods=["GET"])
def pixiv_notifications_get():
    items = pixiv_notify.load_items()
    return jsonify({
        "items": items,
        "unread": pixiv_notify.unread_count(items),
        "pending_toast": pixiv_notify.take_pending_toast(),
        "last_check": pixiv_notify.last_check_ts(),
        "error": pixiv_notify.STATE["error"],
        "checking": pixiv_notify.STATE["checking"],
        "interval_minutes": pixiv_notify.interval_minutes(),
        "due_in": pixiv_notify.seconds_until_due(),
    })


@app.route("/api/pixiv/notifications/read", methods=["POST"])
def pixiv_notifications_read():
    data = request.json or {}
    ids = data.get("ids")
    unread = pixiv_notify.mark_read(ids if ids else None)
    return jsonify({"unread": unread})


@app.route("/api/pixiv/notifications/check", methods=["POST"])
def pixiv_notifications_check():
    return jsonify({"started": pixiv_notify.check_now()})


@app.route("/api/pixiv/notifications/clear", methods=["POST"])
def pixiv_notifications_clear():
    pixiv_notify.clear_items()
    return jsonify({"unread": 0, "items": []})


# ==========================================
# === MULTI-SOURCE NOTIFICATIONS ===
# ==========================================
# status providers per source — a registry lookup, not scattered if/elif
NOTIF_STATUS = {
    "pixiv": lambda: {
        "last_check": pixiv_notify.last_check_ts(),
        "error": pixiv_notify.STATE["error"],
        "checking": pixiv_notify.STATE["checking"],
        "interval_minutes": pixiv_notify.interval_minutes(),
        "due_in": pixiv_notify.seconds_until_due(),
        "pending_toast": pixiv_notify.take_pending_toast(),
    },
}


@app.route("/api/notifications", methods=["GET"])
def notifications_get():
    # "all" = the general tab: every source mixed, newest first
    source = request.args.get("source") or None
    items, unread, by = notifications.summary(None if source == "all" else source)
    # the general tab has one status row: the only scheduled checker (pixiv)
    status_fn = NOTIF_STATUS.get(source or "") or (NOTIF_STATUS["pixiv"] if source == "all" else None)
    return jsonify({
        # items only when a page asks for them — the startup dot fetch
        # just wants the counts
        "items": items if source else [],
        "unread": unread,
        "unread_by_source": by,
        # the startup dot fetch must not consume the pixiv pending toast
        "status": (status_fn or dict)() if source else {},
    })


@app.route("/api/notifications/read", methods=["POST"])
def notifications_read():
    data = request.json or {}
    source = data.get("source") or ""
    if not source:
        return jsonify({"error": "source required"}), 400
    keys = data.get("keys") or data.get("ids")
    unread = notifications.mark_read(source, keys if keys else None)
    return jsonify({"unread": unread,
                    "unread_by_source": notifications.unread_by_source()})


@app.route("/api/notifications/clear", methods=["POST"])
def notifications_clear():
    data = request.json or {}
    source = data.get("source") or ""
    if not source:
        return jsonify({"error": "source required"}), 400
    notifications.clear(source)
    return jsonify({"unread": notifications.unread(),
                    "unread_by_source": notifications.unread_by_source()})


# ==========================================
# === TAG WATCHERS ===
# ==========================================
@app.route("/api/watchers", methods=["GET"])
def watchers_list():
    source = request.args.get("source") or None
    return jsonify({"watchers": watchers.list_watchers(source)})


@app.route("/api/watchers", methods=["POST"])
def watchers_create():
    w, err = watchers.create(request.get_json(silent=True))
    if err:
        return jsonify({"error": err}), 400
    return jsonify({"watcher": w})


@app.route("/api/watchers/<wid>", methods=["POST"])
def watchers_update(wid):
    w, err = watchers.update(wid, request.get_json(silent=True))
    if err:
        code = 404 if err == "watcher not found" else 400
        return jsonify({"error": err}), code
    return jsonify({"watcher": w})


@app.route("/api/watchers/<wid>", methods=["DELETE"])
def watchers_delete(wid):
    if not watchers.remove(wid):
        return jsonify({"error": "watcher not found"}), 404
    return jsonify({"success": True})


@app.route("/api/watchers/check_now", methods=["POST"])
def watchers_check_now():
    data = request.json or {}
    return jsonify({"started": watchers.check_now(data.get("source"))})


# ==========================================
# === PER-SITE TAG EXCLUDES ===
# ==========================================
@app.route("/api/tag-excludes", methods=["GET"])
def tag_excludes_list():
    return jsonify({"sites": list(tag_excludes.SITES),
                    "tags": tag_excludes.get(request.args.get("site")),
                    "all": tag_excludes.all()})


@app.route("/api/tag-excludes", methods=["POST"])
def tag_excludes_save():
    data = request.json or {}
    tags, err = tag_excludes.save(data.get("site"), data.get("tags"))
    if err:
        return jsonify({"error": err}), 400
    _purge_queued_excludes(str(data.get("site") or "").strip().lower())
    return jsonify({"tags": tags})


_NOTIF_THUMB_CACHE = {}  # url -> (bytes, content-type), bounded on insert
_NOTIF_THUMB_LOCK = threading.Lock()


_THUMB_SOURCES = {
    # source -> (referer, literal CDN suffixes the proxy may fetch from)
    "pixiv": ("https://www.pixiv.net/", ("pximg.net",)),
    "gelbooru": ("https://gelbooru.com/", ("gelbooru.com",)),
    "danbooru": ("https://danbooru.donmai.us/", ("donmai.us",)),
}


def _notif_thumb(url, source):
    """Fetch a hotlink-protected thumbnail server-side (shared by sources)."""
    from urllib.parse import urlsplit, urlunsplit
    referer, suffixes = _THUMB_SOURCES[source]
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (parsed.scheme != "https" or parsed.username or parsed.password
                or parsed.port not in (None, 443)
                or not any(host == s or host.endswith("." + s) for s in suffixes)):
            return jsonify({"error": "bad thumbnail URL"}), 400
        # Rebuild the request URL from validated parts only: https scheme,
        # the allowlisted host, and the original path/query — userinfo,
        # fragment and any ambient authority never reach the fetch.
        safe_url = urlunsplit(("https", host, parsed.path, parsed.query, ""))
    except ValueError:
        return jsonify({"error": "bad thumbnail URL"}), 400
    with _NOTIF_THUMB_LOCK:
        cached = _NOTIF_THUMB_CACHE.get(safe_url)
    if cached:
        return Response(cached[0], mimetype=cached[1])
    try:
        shared.validate_public_url(safe_url)
        # Never follow a provider redirect to an arbitrary local/network service.
        # codeql[py/full-ssrf] safe_url is rebuilt above from an allowlisted host (literal CDN suffixes per source), https-only, no credentials or nonstandard port; redirects are not followed
        with requests.get(safe_url, timeout=15, headers={"Referer": referer,
                          "User-Agent": "Mozilla/5.0"}, stream=True, allow_redirects=False, verify=settings.get("verify_tls", True)) as r:
            if r.status_code != 200:
                raise ValueError("Unexpected thumbnail response")
            ctype = (r.headers.get("Content-Type") or "").split(";")[0].lower()
            if ctype not in ("image/jpeg", "image/png", "image/gif", "image/webp", "image/avif"):
                raise ValueError("Unexpected thumbnail type")
            payload = bytearray()
            for chunk in r.iter_content(65536):
                payload.extend(chunk)
                if len(payload) > 1024 * 1024:
                    raise ValueError("Thumbnail too large")
    except Exception:
        return jsonify({"error": "thumbnail fetch failed"}), 502
    with _NOTIF_THUMB_LOCK:
        if len(_NOTIF_THUMB_CACHE) >= 64:
            _NOTIF_THUMB_CACHE.pop(next(iter(_NOTIF_THUMB_CACHE)), None)
        _NOTIF_THUMB_CACHE[safe_url] = (bytes(payload), ctype)
    return Response(bytes(payload), mimetype=ctype)


@app.route("/api/pixiv/notif_thumb")
def pixiv_notif_thumb():
    # pximg hotlink-blocks foreign referers, so the browser cannot fetch
    # these directly; fetch server-side with a pixiv referer instead
    return _notif_thumb(request.args.get("url", ""), "pixiv")


@app.route("/api/gelbooru/notif_thumb")
def gelbooru_notif_thumb():
    # img*.gelbooru.com 302s to an HTML hotlink page without a gelbooru
    # referer, which the browser cannot spoof -> fetch server-side
    return _notif_thumb(request.args.get("url", ""), "gelbooru")


@app.route("/api/danbooru/notif_thumb")
def danbooru_notif_thumb():
    # danbooru hotlinks are fine but previews live on cdn.donmai.us —
    # same server-side fetch keeps the card markup identical per source
    return _notif_thumb(request.args.get("url", ""), "danbooru")


# ==========================================
# === AUTO-SHUTDOWN SYSTEM ===
# ==========================================
def is_headless_mode():
    """Detect whether Rems Dl is running in headless, server, or Docker container mode."""
    return (
        os.environ.get("REMS_HEADLESS", "").lower() in ("1", "true", "yes")
        or os.environ.get("DOCKER", "").lower() in ("1", "true", "yes")
        or os.path.exists("/.dockerenv")
        or any(arg in sys.argv for arg in ("--headless", "--server", "--no-window"))
    )

def _close_stores():
    """Flush buffered state and fold SQLite WALs before process exit."""
    jxl_service.close()
    try:
        DatabaseManager.flush_learned_tags()
    except Exception:
        pass
    try:
        DatabaseManager.flush_image_history()
    except Exception:
        pass
    try:
        from core.gallery_store import close_store as close_gallery
        close_gallery()
    except Exception:
        pass
    try:
        from core.dedup_store import close_store as close_dedup
        close_dedup()
    except Exception:
        pass


@socketio.on("connect")
def handle_connect():
    global shutdown_timer
    if shutdown_timer:
        shutdown_timer.cancel()
        shutdown_timer = None
    print("Browser Tab Connected!")
    _emit_queue_state()

@socketio.on("disconnect")
def handle_disconnect():
    global shutdown_timer
    if is_headless_mode() or _BROWSER_FALLBACK:
        # Headless, server, or Docker instances must stay running across tab
        # disconnects — and browser-fallback mode may be accessed remotely,
        # where one closed tab must not kill the server for everyone
        return
    print("Browser Tab Closed! Shutting down in 3 seconds if not reconnected...")

    def shutdown_server():
        print(">>> No active tabs. Killing Rems Dl Server... <<<")
        _close_stores()
        os._exit(0)

    # cancel the previous timer: without this a quick reconnect+disconnect
    # leaves two timers, and the stale one kills a live tab
    if shutdown_timer:
        shutdown_timer.cancel()
    shutdown_timer = threading.Timer(3.0, shutdown_server)
    shutdown_timer.start()

def _flush_before_sigterm(signum, frame):
    # SIGTERM (systemctl stop, kill): flush history/learned tags and close
    # the SQLite stores so their WALs are checkpointed.
    _close_stores()
    os._exit(128 + signum)

try:
    signal.signal(signal.SIGTERM, _flush_before_sigterm)
except (ValueError, OSError, AttributeError, RuntimeError):
    pass  # not the main thread — leave the default disposition alone

# ==========================================

# ==========================================
# === DOWNLOAD QUEUE — one tag at a time per worker ===
# ==========================================
# each worker/site has its own queue and runs concurrently with other
# sites; requests within one site stay strictly serialized
ACTIVE_JOBS = {}      # site -> running job
DOWNLOAD_QUEUES = {}  # site -> [waiting jobs]
QUEUE_LOCK = threading.Lock()
# finish_report needs to know whether a site's queue continues (shared can't
# import us — attribute callback avoids the circular import)
shared.queue_has_more = lambda site: bool(DOWNLOAD_QUEUES.get(site))

def _safe_int(value, default=0):
    try:
        return int(str(value).strip() or default)
    except (ValueError, TypeError):
        return default

def _queue_entry(job):
    return {"site": job.get("worker", "?"),
            "tag": (job.get("tag") or job.get("category") or "").strip() or "?"}


def _drop_excluded_tags(job):
    """Strip permanent excludes from a queued job; False means nothing left."""
    site = str(job.get("worker") or "").strip().lower()
    tag = job.get("tag")
    if site in tag_excludes.SITES and tag:
        kept = tag_excludes.strip(site, tag)
        if kept != tag:
            shared.log_msg(site, f">>> Removed permanently excluded tag: {tag} <<<")
            job["tag"] = kept
        tag = kept
    return bool(tag or job.get("category") or job.get("user_id"))


def _purge_queued_excludes(site):
    with QUEUE_LOCK:
        q = DOWNLOAD_QUEUES.get(site)
        if not q:
            return
        DOWNLOAD_QUEUES[site] = [job for job in q if _drop_excluded_tags(job)]
    _emit_queue_state()


# form-level settings a START payload carries that must override what queued
# jobs snapshotted at enqueue time (identity keys tag/category/user_id and
# net_config stay per-job)
_QUEUE_SETTING_KEYS = ("limit", "rating", "exclusions", "exclude_ai", "method",
                       "sort_type", "sort_order", "format", "is_search",
                       "min_w", "min_h", "nsfw")

def _emit_queue_state():
    with QUEUE_LOCK:
        active = [_queue_entry(j) for j in ACTIVE_JOBS.values()]
        queued = [_queue_entry(j) for q in DOWNLOAD_QUEUES.values() for j in q]
    socketio.emit("dl_queue", {"active": active, "queue": queued})

def _start_job_thread(job):
    threading.Thread(target=_run_job, args=(job,), daemon=True).start()

def _run_job(job):
    site = job.get("worker")
    try:
        _dispatch_worker(job)
    except Exception as e:
        print(f"Worker error ({job.get('worker')}): {e}", flush=True)
    finally:
        # heal old images: this run may have fetched categories the earlier
        # download-time lookup failed (or the v1 cap skipped) — re-sort their tags
        try:
            g, h = shared.recategorize_all()
            if g or h:
                print(f"Tag recategorize: {g} gallery, {h} history entries fixed", flush=True)
        except Exception as e:
            print(f"Tag recategorize failed: {e}", flush=True)
        nxt = None
        with QUEUE_LOCK:
            # only hand off if we're still that site's active job — a
            # queue_bump may have superseded us (we're back on the queue)
            if ACTIVE_JOBS.get(site) is job:
                q = DOWNLOAD_QUEUES.get(site)
                if q:
                    nxt = q.pop(0)
                    ACTIVE_JOBS[site] = nxt
                else:
                    ACTIVE_JOBS.pop(site, None)
        if nxt is not None:
            entry = _queue_entry(nxt)
            shared.log_msg(entry["site"], f">>> Initializing queued job: {entry['tag']} <<<")
            _start_job_thread(nxt)
        _emit_queue_state()

def _dispatch_worker(data):
    """Run one download job to completion (blocking — called inside its own thread)."""
    worker = data.get("worker")
    net_config = data.get("net_config", {})
    tag = data.get("tag", data.get("category", "")).strip()

    if tag:
        try:
            # remember the search's filter controls so history jumps can restore them
            filters = {k: data.get(k) for k in ("nsfw", "rating", "method", "sort_type", "sort_order", "exclusions") if k in data}
            if "hide_pools" in net_config:
                filters["hide_pools"] = net_config["hide_pools"]
            DatabaseManager.add_tag_history(worker, tag, data.get("rating", "") or "",
                                            bool(data.get("exclude_ai", False)), filters)
            # Learn searched tags into local smart cache
            for single_tag in tag.replace(",", " ").split():
                # exclusion syntax (-tag) and AI markers are search syntax, not tags
                s = single_tag.strip()
                if len(s) >= 2 and not s.startswith("-"):
                    DatabaseManager.add_learned_tag(worker, s)
        except Exception as e:
            print("History Save Error:", e)

    # permanent per-site excludes ride along as '-' tokens, after the user's
    # query was recorded in history/learned tags
    if tag and worker in tag_excludes.SITES:
        if worker in ("anime_dl", "eshuushuu"):
            data["exclusions"] = (list(data.get("exclusions") or [])
                                  + tag_excludes.get(worker))
        else:
            data["tag"] = tag_excludes.apply(worker, tag)

    if worker == "zero":
        from workers.zerochan import worker_zerochan
        net_config["zerochan_login"] = os.getenv("ZEROCHAN_LOGIN") or os.getenv("ZEROCHAN_USERNAME", "")
        net_config["zerochan_password"] = os.getenv("ZEROCHAN_PASSWORD", "")
        worker_zerochan(data.get("tag", ""), _safe_int(data.get("limit", 50), 50), net_config)
    elif worker == "neko":
        from workers.nekos_best import worker_nekos_best
        worker_nekos_best(data.get("category", ""), _safe_int(data.get("limit", 20), 20), net_config)
    elif worker == "safe":
        from workers.safebooru import worker_safebooru
        worker_safebooru(data.get("tag", ""), _safe_int(data.get("limit", 50), 50), data.get("exclusions", []), net_config)
    elif worker == "rule34":
        from workers.rule34 import worker_rule34
        worker_rule34(data.get("tag", ""), _safe_int(data.get("limit", 50), 50), data.get("method", "and"), data.get("sort_type", "id"), data.get("sort_order", "desc"), data.get("exclusions", []), net_config, data.get("exclude_ai", False))
    elif worker == "gelbooru":
        from workers.gelbooru import worker_gelbooru
        worker_gelbooru(data.get("tag", ""), _safe_int(data.get("limit", 50), 50), data.get("rating", ""), data.get("exclusions", []), net_config)
    elif worker == "gsbooru":
        from workers.gsbooru import worker_gsbooru
        worker_gsbooru(data.get("tag", ""), _safe_int(data.get("limit", 50), 50), data.get("rating", ""), data.get("exclusions", []), net_config)
    elif worker == "nekos_life":
        from workers.nekos_life import worker_nekos_life
        worker_nekos_life(data.get("category", ""), _safe_int(data.get("limit", 20), 20), net_config, data.get("format", "both"))
    elif worker == "yande":
        from workers.yande import worker_yande
        worker_yande(data.get("tag", ""), _safe_int(data.get("limit", 50), 50), data.get("rating", ""), net_config)
    elif worker == "kona":
        from workers.konachan import worker_konachan
        worker_konachan(data.get("tag", ""), _safe_int(data.get("limit", 50), 50), data.get("rating", ""), data.get("exclusions", []), net_config)
    elif worker == "dan":
        from workers.danbooru import worker_danbooru
        worker_danbooru(data.get("tag", ""), _safe_int(data.get("limit", 50), 50), data.get("rating", ""), data.get("exclusions", []), net_config)
    elif worker == "sankaku":
        from workers.sankaku import worker_sankaku
        worker_sankaku(data.get("tag", ""), _safe_int(data.get("limit", 50), 50), data.get("rating", ""), data.get("exclusions", []), net_config)
    elif worker == "anime_dl":
        from workers.anime_dl import worker_anime_dl
        worker_anime_dl(data.get("tag", ""), _safe_int(data.get("limit", 50), 50), net_config, data.get("exclusions", []))
    elif worker == "pixiv":
        from workers.pixiv import worker_pixiv
        net_config["pixiv_refresh_token"] = os.getenv("PIXIV_REFRESH_TOKEN", "")
        worker_pixiv(data.get("tag", ""), _safe_int(data.get("limit", 50), 50), data.get("rating", ""), data.get("exclusions", []), net_config, data.get("exclude_ai", False))
    elif worker == "eshuushuu":
        from workers.eshuushuu import worker_eshuushuu
        worker_eshuushuu(data.get("tag", ""), _safe_int(data.get("limit", 50), 50),
                         data.get("exclusions", []), data.get("user_id", ""), net_config)
    elif worker == "nekosapi":
        from workers.nekosapi import worker_nekosapi
        worker_nekosapi(data.get("tag", ""), _safe_int(data.get("limit", 50), 50), data.get("rating", ""), net_config)
    elif worker == "nekosia":
        try:
            from workers.nekosia import worker_nekosia
            worker_nekosia(data.get("tag", ""), _safe_int(data.get("limit", 50), 50), data.get("rating", "safe"), net_config)
        except ImportError:
            # the job slot was already taken — dying silently here hands an
            # occupied slot to the queue with zero user feedback
            shared.log_msg("nekosia", "worker module missing — install it to use this source")
            shared.socketio_emit("worker_finished", shared.finish_report("nekosia", 0, 0, 0, False, lambda *_: None))
    elif worker == "x":
        net_config["x_cookies"] = os.getenv("X_COOKIES", "")
        net_config["x_username"] = os.getenv("X_USERNAME", "")
        from workers.x_twitter import worker_x
        worker_x(data.get("tag", ""), _safe_int(data.get("limit", 50), 50), net_config)

@socketio.on("get_queue")
def handle_get_queue():
    # ponytail: the connect-time emit can race the client's handler
    # registration on page load — pull again once listeners exist
    _emit_queue_state()

@socketio.on("start_worker")
def handle_start_worker(data):
    data = data or {}
    _drop_excluded_tags(data)
    site = data.get("worker")
    has_payload = any(data.get(k) for k in ("tag", "category", "user_id"))
    # settings_only: client's START with a waiting queue carries only the
    # form's settings — stamp them, kick the head, append nothing
    settings_only = bool(data.get("settings_only"))
    with QUEUE_LOCK:
        # queue entries snapshot settings at enqueue time — at START, the
        # form's current limit/rating override every waiting job of this site
        # (limit 2 then START = 2 images from each queued tag, not the old
        # per-enqueue snapshot)
        if DOWNLOAD_QUEUES.get(site) and any(k in data for k in _QUEUE_SETTING_KEYS):
            for job in DOWNLOAD_QUEUES[site]:
                for k in _QUEUE_SETTING_KEYS:
                    if k in data:
                        job[k] = data[k]
        if ACTIVE_JOBS.get(site) is None:
            # a batch that never reported (queue cleared/stopped mid-run)
            # must not inflate this run's task count
            shared.reset_batch(site or "")
            q = DOWNLOAD_QUEUES.get(site)
            if q:
                # START with jobs already waiting runs the head of the queue;
                # a fresh form payload joins the back instead of jumping the line
                if has_payload and not settings_only:
                    q.append(data)
                    entry = _queue_entry(data)
                    # count only jobs that stay behind — this one starts now
                    shared.log_msg(entry["site"], f">>> Enqueued {entry['tag']} ({len(q) - 1} waiting) <<<" if len(q) > 1 else f">>> Enqueued {entry['tag']} <<<")
                job = q.pop(0)
                ACTIVE_JOBS[site] = job
                _start_job_thread(job)
            elif has_payload:
                entry = _queue_entry(data)
                shared.log_msg(entry["site"], f">>> Enqueued {entry['tag']} <<<")
                ACTIVE_JOBS[site] = data
                _start_job_thread(data)
        elif has_payload and not settings_only:
            q = DOWNLOAD_QUEUES.setdefault(site, [])
            q.append(data)
            entry = _queue_entry(data)
            shared.log_msg(entry["site"], f">>> Enqueued {entry['tag']} ({len(q)} waiting) <<<")
    _emit_queue_state()


@socketio.on("queue_add")
def handle_queue_add(data):
    data = data or {}
    site = data.get("worker")
    if not site or not any(data.get(k) for k in ("tag", "category", "user_id")):
        return
    if not _drop_excluded_tags(data):
        return
    with QUEUE_LOCK:
        q = DOWNLOAD_QUEUES.setdefault(site, [])
        q.append(data)
        entry = _queue_entry(data)
        # nothing running: this job is the queue, not a waiter — a count of
        # itself reads as "1 waiting" beside its own download
        if ACTIVE_JOBS.get(site) is not None:
            shared.log_msg(entry["site"], f">>> Enqueued {entry['tag']} ({len(q)} waiting) <<<")
        else:
            shared.log_msg(entry["site"], f">>> Enqueued {entry['tag']} <<<")
    _emit_queue_state()

@socketio.on("stop_worker")
def handle_stop_worker(data):
    name = data.get("worker")
    shared.log_msg(name, ">>> STOP SIGNAL RECEIVED! Terminating connections... <<<")
    if name in shared.STOP_EVENTS:
        # copy: a worker appending its stop event mid-iteration crashes the loop
        for evt in list(shared.STOP_EVENTS[name]):
            evt.set()
    # stop stays per-site — cancel this site's waiting entries only,
    # other sites' queues keep their turn
    with QUEUE_LOCK:
        if DOWNLOAD_QUEUES.get(name):
            DOWNLOAD_QUEUES[name] = []
            shared.log_msg(name, ">>> Notice: queued request cancelled <<<")
    _emit_queue_state()

@socketio.on("queue_move")
def handle_queue_move(data):
    # ponytail: index-based ops, single-client trust — no per-entry ids
    site = data.get("site")
    with QUEUE_LOCK:
        q = DOWNLOAD_QUEUES.get(site) or []
        frm = _safe_int(data.get("from"), -1)
        to = _safe_int(data.get("to"), -1)
        if 0 <= frm < len(q) and to >= 0:
            job = q.pop(frm)
            q.insert(min(to, len(q)), job)
    _emit_queue_state()

@socketio.on("queue_cancel")
def handle_queue_cancel(data):
    site = data.get("site")
    with QUEUE_LOCK:
        q = DOWNLOAD_QUEUES.get(site) or []
        idx = _safe_int(data.get("index"), -1)
        if 0 <= idx < len(q):
            job = q.pop(idx)
            entry = _queue_entry(job)
            shared.log_msg(entry["site"], f">>> Notice: queued request cancelled ({entry['tag']}) <<<")
    _emit_queue_state()

@socketio.on("queue_bump")
def handle_queue_bump(data):
    # double-click / drop-on-running: hold this site's running job (back to
    # the front of its queue), start the picked one immediately
    site = data.get("site")
    promoted = None
    with QUEUE_LOCK:
        q = DOWNLOAD_QUEUES.get(site) or []
        idx = _safe_int(data.get("index"), -1)
        if 0 <= idx < len(q):
            target = q.pop(idx)
            held = ACTIVE_JOBS.get(site)
            if held is not None:
                for evt in shared.STOP_EVENTS.get(site, []):
                    evt.set()
                # queue: [target, held, ...] — the held job's exit handoff
                # (_run_job finally) starts target, and target's own exit
                # later starts held again. Starting target's thread HERE
                # would run two downloaders for one site concurrently.
                q.insert(0, held)
                q.insert(0, target)
                held_entry = _queue_entry(held)
                shared.log_msg(held_entry["site"], f">>> On hold: {held_entry['tag']} (resumes after next job) <<<")
            else:
                ACTIVE_JOBS[site] = target
                promoted = target
    if promoted is not None:
        entry = _queue_entry(promoted)
        shared.log_msg(entry["site"], f">>> Initializing queued job: {entry['tag']} <<<")
        _start_job_thread(promoted)
    _emit_queue_state()

def _heal_bare_gallery_tags():
    """Rescanned files arrive carrying only their folder name — refetch the
    real tags by md5 in the background.

    Runs after every scan: a file can reach disk without a download-time
    gallery record (pre-tracking downloads, a hard kill before the batched
    gallery flush, a pruned-then-restored entry), and the scan can only ever
    know its path. Idempotent and rate-limited, so a re-run is free when
    nothing is bare or the network is down.
    """
    from core import md5_refetch
    gallery = shared.load_gallery().get("images", [])
    md5_refetch.clear_stale_md5_misses(gallery)
    # bare-ness is the only predicate that reads tags: fetch them a chunk at a
    # time and keep only the verdict, so this pass never puts the whole
    # library's tags on the heap (and never re-queries per entry)
    bare, todo = [], []
    for start in range(0, len(gallery), _TAG_CHUNK):
        chunk = gallery[start:start + _TAG_CHUNK]
        tagmap = shared.gallery_tags_for(
            [c.get("id") or c.get("filename") for c in chunk])
        for i in chunk:
            tags = tagmap.get(i.get("id") or i.get("filename")) or {}
            if not md5_refetch.is_bare(i, tags):
                continue
            bare.append(i)
            if md5_refetch.worth_trying(i, tags):
                todo.append(i)
    if not todo:
        return
    # the counts survive a shutdown mid-run: they are read from the gallery,
    # so the next launch says how much is already done instead of starting
    # the story over
    no_api = sum(1 for i in bare if not md5_refetch.supports(i.get("site", "")))
    checked = sum(1 for i in bare
                  if md5_refetch.miss_count(i) >= md5_refetch.MISS_LIMIT)
    print(f"Recovering tags for {len(todo)} gallery images that only know their folder "
          f"({len(bare)} bare: {no_api} no md5 API, {checked} checked absent)")

    def _run():
        try:
            stats = md5_refetch.refetch_gallery_bare(entries=todo, progress=print)
        except Exception as e:
            print("md5 tag recovery error:", e)
            return
        if stats.get("refetched"):
            _invalidate_fp_cache()
        print(f"Recovered tags for {stats.get('refetched', 0)} images "
              f"(not found: {stats.get('not_found', 0)}, "
              f"unsupported site: {stats.get('unsupported', 0)}, "
              f"failed: {stats.get('failed', 0)})")

    threading.Thread(target=_run, daemon=True).start()


def _master_root_accessible():
    """True when MASTER_FOLDER is present and listable.

    A removable/network drive that is not mounted must not be mistaken for a
    library whose files were all deleted.
    """
    try:
        if not os.path.isdir(MASTER_FOLDER):
            return False
        os.listdir(MASTER_FOLDER)
        return True
    except OSError:
        return False


def _prune_dead_gallery_entries(gallery, known_paths=None):
    """Drop entries whose file no longer exists (deleted manually or by
    cleanups). A .gallery_roots row whose link itself is missing means the
    root is offline (HDD unmounted): those are KEPT, not pruned — pruning
    them would erase 11k real images on every early start. Must run under
    _GALLERY_LOCK: add_to_gallery inserts into this same list.

    `known_paths` comes from the TTL walk: a file in that set is present, so
    skip the per-row stat. Files added after the walk are not in it and still
    get the isfile check, so a fresh download is never culled."""
    if not _master_root_accessible():
        return []
    # an offline root keeps its rows only while it is still configured;
    # once the user removes it, its ghost rows must go
    configured_keys = {_root_key(r) for r in _configured_gallery_roots()}
    kept, removed_names = [], []
    for i in gallery["images"]:
        fp = i.get("filepath", "")
        if known_paths is not None and (fp in known_paths
                                        or fp.replace("\\", "/") in known_paths):
            kept.append(i)
            continue
        if os.path.isfile(os.path.join(MASTER_FOLDER, fp)):
            kept.append(i)
            continue
        parts = fp.replace("\\", "/").split("/")
        if (len(parts) > 2 and parts[0] == _ROOTS_LINK_DIR
                and parts[1] in configured_keys
                and not os.path.lexists(
                    os.path.join(MASTER_FOLDER, parts[0], parts[1]))):
            kept.append(i)
            continue
        removed_names.append({
            "id": i.get("id"),
            "filename": i.get("filename", ""),
            "filepath": fp,
        })
    if removed_names:
        gallery["images"] = kept
    return removed_names


def startup_rescan():
    if not _rescan_gate.acquire(blocking=False):
        return  # a manual rescan is already running — it covers this pass
    try:
        gallery, count, _fixed, checked = _scan_and_merge_gallery()
        _TS_CACHE.clear()
        if count:
            print(f"Rescanned {count} new images into gallery")

        # the rebind + save must not interleave with add_to_gallery's insert
        # or the download's row gets pruned with it
        with shared._GALLERY_LOCK:
            removed_names = _prune_dead_gallery_entries(gallery)
            if removed_names:
                print(f"Pruned {len(removed_names)} dead gallery entries")

            # _fixed/checked are entry mutations too — skipping the save would throw
            # the restored tags (and every read marker) away until the next rescan
            if count or removed_names or _fixed or checked:
                shared.save_gallery(gallery)
    finally:
        _rescan_gate.release()

    # hash records of moved/deleted files are retained (user request): they
    # keep dedup identity + thumbs; ghost reuse is pruned on hash lookup
    try:
        from core.dedup_store import get_store
        swept = get_store().count_missing_files()
        if swept:
            print(f"Retained {swept} dedup records for moved/deleted images")
    except Exception as e:
        print(f"Dedup sweep error: {e}")

    # the startup scan can GROW the library (files dropped in manually) —
    # tell the frontend so a page jump made against the pre-scan count can
    # retry its (client-kept) target page. Marked startup: silent refresh.
    try:
        socketio.emit("gallery_rescan_done", {
            "success": True, "startup": True, "added": count,
            "removed_entries": len(removed_names), "removed_records": 0})
    except Exception as e:
        print("startup rescan emit failed:", e)

    _hash_missing_dedup(gallery)
    _heal_bare_gallery_tags()
def _persist_generated_access_token():
    """Save an auto-generated token without exposing its value in logs."""
    if not getattr(access_guard, "token_generated", False):
        return None
    os.makedirs(DATABASE_DIR, exist_ok=True)
    token_path = os.path.join(DATABASE_DIR, "rems_access_token")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(token_path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        data = (access_guard.token + "\n").encode("utf-8")
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.chmod(token_path, 0o600)
    except OSError:
        pass
    return token_path


def _acquire_instance_lock(lock_path):
    """Hold the one-instance lock for this process's lifetime.

    Returns the open lock file (keep the reference), or None on an OS with
    neither fcntl nor msvcrt. Raises BlockingIOError when another copy of
    the app already holds it. The OS releases the lock when the process
    dies or the file is closed, so no stale-lock cleanup is needed.
    """
    parent = os.path.dirname(os.path.abspath(lock_path))
    os.makedirs(parent, exist_ok=True)
    lock_file = open(lock_path, "a+")
    try:
        import fcntl
    except ImportError:
        try:
            import msvcrt
        except ImportError:
            lock_file.close()
            return None
        # msvcrt locks byte ranges, so the file needs at least one byte.
        lock_file.write("1")
        lock_file.flush()
        lock_file.seek(0)
        try:
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
        except OSError:
            lock_file.close()
            raise BlockingIOError("instance lock held")
        return lock_file
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        raise
    return lock_file


if __name__ == "__main__":
    _cap_malloc_arenas()
    # one instance at a time: a second process shares database/ (gallery.json,
    # dedup.sqlite3 WAL) and has its own sockets — deletes and auto-culls in
    # one never reach the other, and the shared files race. The lock
    # auto-releases on process death; no liveness dance needed.
    try:
        _instance_lock_f = _acquire_instance_lock(
            os.path.join(DATABASE_DIR, "instance.lock"))
    except BlockingIOError:
        # Terminal=false desktop launches hide the print — surface via
        # notification when possible, otherwise it's "nothing happened"
        print("Rems Dl is already running — refusing to start a second "
              "instance (close the other window first)", flush=True)
        try:
            import subprocess
            subprocess.run(
                ["notify-send", "Rems Dl",
                 "Already running — a second instance is refusing to start"],
                timeout=5, check=False)
        except Exception:
            pass
        raise SystemExit(1)

    def _pick_loopback_port():
        import socket as _socket
        with _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    _bg_started = []
    _bg_lock = threading.Lock()

    def _start_background():
        """Warmers, rescan and watchers compete with GTK/WebKit init for the GIL
        and disk, so the desktop path starts them once the window is up."""
        # the 'shown' event and the 15s fallback Timer can fire together —
        # check + append must be one atomic step or both threads start warmers
        with _bg_lock:
            if _bg_started:
                return
            _bg_started.append(1)
        def _deferred_rescan():
            # the scan + hash-missing sweep pin every core for seconds; starting
            # them immediately made the user's FIRST gallery tab open/page switch
            # eat ~1.5s of GIL contention (measured toasts). Let the UI settle.
            time.sleep(6.0)
            startup_rescan()

        _rescan_thread = threading.Thread(target=_deferred_rescan, daemon=True)
        _rescan_thread.start()

        def _warm_caches(rescan_thread):
            """Move the first-interaction cold costs off the user's first click.

            load_gallery warms the resident copy immediately (a save never drops
            it). The sort keys and search index wait for the rescan to finish
            because it ends in save_gallery (drops the index) — warming before
            that would just be undone. The rescan also fills the filepath cache
            from its own walk, so no second tree walk is needed. Measured on the
            real library: ~837ms index build, ~75ms os.walk, ~63ms gallery load
            — all three were paid on the first search / first gallery page load.
            """
            # bound the hover-remux cache: previews not served for 30 days go;
            # serving touches the file, so an opened preview is never pruned
            try:
                pruned = prune_preview(PREVIEW_CACHE_DIR)
                if pruned:
                    print(f"Preview cache: removed {pruned} stale remuxes", flush=True)
            except Exception as e:
                print(f"Preview cache prune failed: {e}", flush=True)
            _cleanup_legacy_thumbs()
            try:
                pruned = _prune_generated_caches(force=True)
                if pruned:
                    print(f"Image caches: removed {pruned} stale display/thumb files", flush=True)
            except Exception as e:
                print(f"Image cache prune failed: {e}", flush=True)
            try:
                shared.load_gallery()
            except Exception:
                pass
            try:
                rescan_thread.join()
            except Exception:
                pass
            try:
                # precompute sort keys: entries without downloaded_at stat their
                # file on first sort — one stat storm moved off the first page
                for img in shared.load_gallery().get("images", []):
                    _image_timestamp(img)
            except Exception:
                pass
            try:
                _build_filepath_cache()
            except Exception:
                pass
            try:
                from core.gallery_store import get_store
                get_store().warm_search_index()
            except Exception:
                pass
            shared.start_dims_backfill(workers=2)
            # Warm a small leading slice of newest gallery thumbs so first open
            # stays responsive without a heavy 48-file decode burst at boot.
            try:
                newest = sorted(shared.load_gallery().get("images", []),
                                key=_image_timestamp, reverse=True)
                warm_page_thumbs(newest[:16])
            except Exception:
                pass

        threading.Thread(target=_warm_caches, args=(_rescan_thread,), daemon=True).start()
        pixiv_notify.start_watcher(
            get_config=lambda: {
                "use_proxy": settings.get("use_proxy"),
                "proxy_url": settings.get("proxy_url"),
                "verify_tls": settings.get("verify_tls", True),
                "refresh_token": (settings.load_api_settings().get("pixiv_refresh_token")
                                  or os.getenv("PIXIV_REFRESH_TOKEN", "")),
            },
            emit_fn=lambda payload: socketio.emit("notifications", payload),
            log_fn=lambda msg: log_msg("pixiv", msg),
        )
        watchers.start_scheduler(
            emit_fn=lambda payload: socketio.emit("notifications", payload),
            log_fn=lambda msg: log_msg("watcher", msg),
        )

    is_headless = is_headless_mode()

    try:
        port = int(os.environ.get("PORT", 0)) or _pick_loopback_port()
    except (TypeError, ValueError):
        port = _pick_loopback_port()  # malformed PORT must not brick startup
    host = os.environ.get("REMS_HOST", "127.0.0.1") if is_headless else "127.0.0.1"
    if host not in ("localhost", "127.0.0.1", "::1") and (not os.environ.get("REMS_ACCESS_TOKEN") or not os.environ.get("REMS_ALLOWED_HOSTS")):
        raise SystemExit("Network mode requires REMS_ACCESS_TOKEN (32+ characters) and REMS_ALLOWED_HOSTS.")
    url_host = "localhost" if host == "0.0.0.0" else "[::1]" if host in ("::", "::1") else host
    url = f"http://{url_host}:{port}"

    launch_url = access_guard.launch_url(url)

    if is_headless:
        token_path = _persist_generated_access_token()
        if token_path:
            print(f"Generated access token saved to {token_path} (permissions 0600).", flush=True)
        else:
            print("Using configured REMS_ACCESS_TOKEN (value is not logged).", flush=True)
        _start_background()
        print(f"Starting Rems Dl in headless/server mode on {url} ...")
        if host == "0.0.0.0":
            # the operator needs the LAN address to actually connect remotely
            print(f"Listening on all interfaces — reachable as http://<server-ip>:{port}", flush=True)
        socketio.run(app, host=host, port=port, debug=False, allow_unsafe_werkzeug=True, request_handler=_KeepAliveHandler)
        sys.exit(0)

    try:
        import webview as _pywebview
    except ImportError:
        _BROWSER_FALLBACK = True
        print("NOTE: pywebview is not installed or GUI libraries are missing.")
        print(f"Starting Rems Dl in web browser mode on {url} ...")
        token_path = _persist_generated_access_token()
        if token_path:
            print(f"Generated access token saved to {token_path} (permissions 0600).", flush=True)
        else:
            print("Using configured REMS_ACCESS_TOKEN (value is not logged).", flush=True)
        _start_background()
        threading.Timer(1.0, lambda: webbrowser.open(launch_url)).start()
        socketio.run(app, host="127.0.0.1", port=port, debug=False, allow_unsafe_werkzeug=True, request_handler=_KeepAliveHandler)
        sys.exit(0)

    print(f"Starting Rems Dl desktop app ({url} on internal loopback) ...")

    def start_server():
        socketio.run(app, host="127.0.0.1", port=port, debug=False, allow_unsafe_werkzeug=True, request_handler=_KeepAliveHandler)

    server_thread = threading.Thread(target=start_server, daemon=True)
    server_thread.start()
    # wait until the port actually accepts connections (was: fixed sleep(1.0))
    import socket as _ready_socket
    _deadline = time.time() + 5
    while time.time() < _deadline:
        try:
            with _ready_socket.create_connection(("127.0.0.1", port), timeout=0.25):
                break
        except OSError:
            time.sleep(0.03)
    else:
        time.sleep(0.5)

    _teardown_done = False

    def _teardown():
        # stop workers + flush only — must stay safe to run inside the GTK
        # 'closed' callback (no os._exit there: WebKit still has to terminate
        # its WebProcess, and killing the UI process mid-teardown makes it
        # die with a fatal error KDE then reports as an app crash)
        global _teardown_done, shutdown_timer
        if _teardown_done:
            return
        _teardown_done = True
        if shutdown_timer:
            try:
                shutdown_timer.cancel()
            except Exception:
                pass
            shutdown_timer = None
        try:
            for events in list(shared.STOP_EVENTS.values()):
                for ev in events:
                    try:
                        ev.set()
                    except Exception:
                        pass
        except Exception:
            pass
        _close_stores()

    def _shutdown_now():
        _teardown()
        os._exit(0)

    try:
        bundle_dir = resource_root()
        if sys.platform == "win32":
            icon_candidates = [
                os.path.join(bundle_dir, "icon", "icon.ico"),
                os.path.join(bundle_dir, "web", "icons", "icon.ico"),
                os.path.join(BASE_DIR, "icon", "icon.ico"),
                os.path.join(BASE_DIR, "web", "icons", "icon.ico"),
                os.path.join(bundle_dir, "icon", "icon.png"),
                os.path.join(BASE_DIR, "icon", "icon.png"),
            ]
        elif sys.platform == "darwin":
            icon_candidates = [
                os.path.join(bundle_dir, "icon", "icon.icns"),
                os.path.join(bundle_dir, "web", "icons", "icon.icns"),
                os.path.join(BASE_DIR, "icon", "icon.icns"),
                os.path.join(BASE_DIR, "web", "icons", "icon.icns"),
            ]
        else:
            icon_candidates = [
                os.path.join(bundle_dir, "icon", "icon.png"),
                os.path.join(bundle_dir, "web", "icons", "icon.png"),
                os.path.join(BASE_DIR, "icon", "icon.png"),
                os.path.join(BASE_DIR, "web", "icons", "icon.png"),
            ]
        icon_path = next((p for p in icon_candidates if os.path.isfile(p)), None)

        class _DesktopApi:
            def toggle_fullscreen(self):
                for w in list(_pywebview.windows):
                    w.toggle_fullscreen()

        # Screen dimensions are logical pixels, like create_window sizes.
        # Apply explicit GUI choice before querying screens: that property can
        # initialize the renderer on some pywebview versions.
        _gui = webview_gui()  # env override; pywebview's gui param is a literal union
        if _gui:
            os.environ['PYWEBVIEW_GUI'] = _gui
        try:
            _screen = _pywebview.screens[0]
            _window_size = initial_window_size(_screen.width, _screen.height)
        except Exception:
            _window_size = initial_window_size()
        _win = _pywebview.create_window(
            "Rems Dl",
            launch_url,
            width=_window_size[0],
            height=_window_size[1],
            js_api=_DesktopApi()
        )
        assert _win is not None
        try:
            _win.events.closed += _teardown
        except Exception:
            pass
        try:
            _win.events.shown += _start_background
        except Exception:
            pass
        # safety net if the 'shown' event never fires on this backend
        _bg_fallback = threading.Timer(15.0, _start_background)
        _bg_fallback.daemon = True
        _bg_fallback.start()

        try:
            _pywebview.start(
                user_agent="RemsDlDesktopApp/1.0",
                gui=_gui,  # type: ignore[arg-type]
                icon=icon_path
            )
        except Exception:
            # If the OS windowing system rejects the icon format, start cleanly without the custom icon
            _pywebview.start(
                user_agent="RemsDlDesktopApp/1.0",
                gui=_gui  # type: ignore[arg-type]
            )
        # start() returns once the Gtk window is destroyed; WebKit terminates
        # its WebProcess asynchronously — exiting immediately (as before) kills
        # the UI process mid-teardown and KDE reports the orphaned
        # WebKitWebProcess as an application crash. Teardown (workers, flush)
        # already buys time; the short pause covers the rest.
        _teardown()
        time.sleep(0.3)
        os._exit(0)
    except Exception as e:
        print(f"Desktop window could not be opened ({e}). Falling back to browser...")
        _BROWSER_FALLBACK = True
        _start_background()
        webbrowser.open(launch_url)
        try:
            server_thread.join()
        except KeyboardInterrupt:
            _shutdown_now()
