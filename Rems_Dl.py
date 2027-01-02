#!/usr/bin/env python3
# pylint: disable=invalid-name  # entry-point module name is frozen by Rems_Dl.spec

# Worker entry must precede GUI imports, migrations, workers and server startup.
# The same branch supports source installs and rebuilt frozen applications.
import sys

# Media sandbox worker (core/media_worker.py): ONE PIL job in a
# disposable child. This check MUST stay above the heavy imports —
# it used to sit ~240 lines down, so every thumb/display job paid
# ~0.9s importing Flask/requests/the whole app before decoding.
if len(sys.argv) > 1 and sys.argv[1] == "--media-worker":
    from core.media_worker import main as _media_worker_main
    sys.exit(_media_worker_main(sys.argv))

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

if sys.platform == "win32":
    try:
        # Set explicit AppUserModelID so Windows taskbar shows the app icon instead of Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('RemLoverDev.RemsDl.App.1.0')
    except Exception:
        pass

import hashlib
import html
import io
from core import fastjson as json
import logging
import os
import queue
import re
import signal
import subprocess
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
)
from flask_socketio import SocketIO
from PIL import Image

try:
    # pylint: disable-next=unused-import  # import itself registers the plugin
    import pillow_jxl  # Registers optional JXL decoding for gallery thumbnails.

    # ponytail: plugin defaults to one libjxl thread per CPU core per decode;
    # a 16k-file JXL gallery generating previews pinned every core
    from pillow_jxl import JpegXLImagePlugin
    JpegXLImagePlugin.DECODE_THREADS = 1
except (ImportError, OSError):
    pillow_jxl = None
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from core.fastjson import flask_provider, response_json
from core.jobs import submit_shared, submit_shared_info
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

DOWNLOAD_DIR_NAME = "Rems Dl"
LEGACY_DOWNLOAD_DIR_NAME = "Rem God"
MASTER_FOLDER = os.path.join(BASE_DIR, DOWNLOAD_DIR_NAME)
# Auto-migrate legacy "Rem God" download folder to "Rems Dl" (one-time, safe).
if os.path.isdir(os.path.join(BASE_DIR, LEGACY_DOWNLOAD_DIR_NAME)) and not os.path.isdir(MASTER_FOLDER):
    try:
        os.rename(os.path.join(BASE_DIR, LEGACY_DOWNLOAD_DIR_NAME), MASTER_FOLDER)
        print_redacted(f"Migrated legacy '{LEGACY_DOWNLOAD_DIR_NAME}' folder to '{DOWNLOAD_DIR_NAME}'.")
    except Exception as e:
        print_redacted(f"Folder migration warning: {e}")

load_dotenv(os.path.join(BASE_DIR, ".env"), interpolate=False)

from core import library_features, notifications, pixiv_notify, tag_excludes, watchers
from core.gallery_order import sort_gallery_images
from core.privacy import print_redacted
from core.database import DatabaseManager, SettingsManager
from core.ui_config import (
    filter_ui_config_changes,
    resolve_surface_style,
    validate_ui_config_changes,
)
from core.planning_import import (
    DEFAULT_SITE,
    SITE_ALIASES,
    SITE_ORDER,
    normalize_bulk_text,
)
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

from core import display_thumb as _display_thumb
from core import shared

# Re-exported cluster names: routes/tests reference Rems_Dl.<name>.
# Assignments (not imports) keep linters quiet and monkeypatching live.
DISPLAY_CACHE_DIR = _display_thumb.DISPLAY_CACHE_DIR
PREVIEW_CACHE_DIR = _display_thumb.PREVIEW_CACHE_DIR
THUMB_CACHE = _display_thumb.THUMB_CACHE
THUMB_PX = _display_thumb.THUMB_PX
VIEWER_DISPLAY_LONG_EDGE = _display_thumb.VIEWER_DISPLAY_LONG_EDGE
_JXL_DISPLAY_DECODE_THREADS = _display_thumb._JXL_DISPLAY_DECODE_THREADS
_cached_thumb = _display_thumb._cached_thumb
_cap_malloc_arenas = _display_thumb._cap_malloc_arenas
_cleanup_legacy_thumbs = _display_thumb._cleanup_legacy_thumbs
_decode_gate = _display_thumb._decode_gate
_dedup_replaced_cleanup = _display_thumb._dedup_replaced_cleanup
_dedup_shared_decode_thumb = _display_thumb._dedup_shared_decode_thumb
_display_cache_path = _display_thumb._display_cache_path
_display_cache_path_raw = _display_thumb._display_cache_path_raw
_evict_caches = _display_thumb._evict_caches
_generate_thumb_bytes = _display_thumb._generate_thumb_bytes
_jxl_display_image = _display_thumb._jxl_display_image
_make_display_copy = _display_thumb._make_display_copy
make_pixel_buffer = _display_thumb.make_pixel_buffer
_open_display_source = _display_thumb._open_display_source
_preserve_converted_thumb = _display_thumb._preserve_converted_thumb
_prune_cache_dir = _display_thumb._prune_cache_dir
_prune_generated_caches = _display_thumb._prune_generated_caches
_queue_preview_warm = _display_thumb._queue_preview_warm
_queue_thumb_warm = _display_thumb._queue_thumb_warm
_send_thumb = _display_thumb._send_thumb
_serve_stale_thumb = _display_thumb._serve_stale_thumb
_thumb_alpha_hint = _display_thumb._thumb_alpha_hint
_thumb_bucket = _display_thumb._thumb_bucket
_thumb_cache_path = _display_thumb._thumb_cache_path
_thumb_cache_write = _display_thumb._thumb_cache_write
_thumb_want = _display_thumb._thumb_want
_thumb_want_fast = _display_thumb._thumb_want_fast
_trim_decode_heap = _display_thumb._trim_decode_heap
redirect_to_thumb = _display_thumb.redirect_to_thumb
warm_page_thumbs = _display_thumb.warm_page_thumbs

# One-time: retitle any pre-update download tree (and the paths stored for it)
# to the current folder naming policy. Idempotent, and it never deletes data.
try:
    from core.folder_policy import migrate_folder_policy
    migrate_folder_policy(os.path.join(BASE_DIR, DOWNLOAD_DIR_NAME))
except Exception as _folder_policy_exc:
    print_redacted(f"Folder naming policy migration skipped: {_folder_policy_exc}")

DATABASE_DIR = os.path.join(BASE_DIR, "database")
library_features.configure(os.path.join(DATABASE_DIR, "library_features.json"))

settings = SettingsManager(BASE_DIR)
import core.database

core.database._settings_instance = settings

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

app = flask_provider(Flask(__name__, static_folder=STATIC_FOLDER))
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

from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import safe_join

from core.web_security import AccessGuard

def _external_plugin_auth(token, remote_addr):
    from core.plugins import get_plugin_manager
    return get_plugin_manager().authenticate_external(
        token, remote_addr) is not None


access_guard = AccessGuard(app.wsgi_app, headless=_HEADLESS,
                           external_auth=_external_plugin_auth)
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
    print_redacted(f"[EXTENSIONS] Startup load error: {_ext_err}", flush=True)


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

    def log_request(self, code="-", size="-"):
        # cycle 45: werkzeug's default per-request access log (auto-INFO
        # on stderr) floods stdout/Docker json-file unbounded — every
        # thumbnail, poll and unauthenticated probe. Blocked/auth events
        # log through AccessGuard's dedup helper; log_error stays.
        pass

_BROWSER_FALLBACK = False

shutdown_timer = None


def _bind_listen_socket(host, port):
    """Bind+listen NOW and hold the socket until the server adopts it.

    Picking a free port, releasing it, then loading the token launch
    URL into whatever bound the port in between let a local process
    squat the port and harvest the access token from the fragment
    exchange. Holding the bound socket from pick to serve closes the
    race: the window/browser can only ever reach our listener.
    Raises OSError when the port is taken — startup must fail loudly
    instead of opening the token URL at a stranger's server."""
    import socket as _socket
    family = _socket.AF_INET6 if ":" in str(host) else _socket.AF_INET
    sock = _socket.socket(family, _socket.SOCK_STREAM)
    try:
        if os.name == "posix":
            # restart over TIME_WAIT on a fixed PORT; POSIX reuse never
            # allows a second active listener (Windows reuse does, so
            # it stays off there)
            sock.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
        sock.bind((host, int(port)))
        sock.listen(128)
        return sock
    except BaseException:
        sock.close()
        raise


def _make_held_server(host, port, sock, wsgi_app=None):
    """Werkzeug server adopting an already-bound listening socket."""
    from werkzeug.serving import make_server
    return make_server(host, port, app if wsgi_app is None else wsgi_app,
                       threaded=True, request_handler=_KeepAliveHandler,
                       fd=sock.fileno())


def _serve_held(host, port, sock):
    server = _make_held_server(host, port, sock)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        sock.close()


def log_msg(worker_name, msg):
    from core.privacy import redact
    msg = redact(msg)
    # control chars let a tag/error string forge log lines
    msg = msg.replace("\n", "\\n").replace("\r", "")
    print_redacted(f"[{worker_name.upper()}] {msg}", flush=True)
    try: socketio.emit("python_log", {"worker": worker_name, "msg": msg})
    except Exception: pass

shared.log_callback = log_msg

def socketio_tag_handler(worker_name, filename, tags_list, artist_list,
                         filepath=None, characters=None, copyrights=None,
                         metadata_tags=None, outfits=None, groups=None,
                         hair=None, eyes=None):
    try:
        DatabaseManager.add_image_history(
            worker_name, filename, tags_list, artist_list, filepath,
            characters, copyrights, metadata_tags, outfits, groups, hair, eyes)
        # Learn top tags from successfully downloaded images into local smart cache
        DatabaseManager.add_learned_tags(worker_name, (tags_list or [])[:10])
        socketio.emit("update_history")
    except Exception as e:
        print_redacted("Image Tag Save Error:", e)

shared.tag_callback = socketio_tag_handler
shared.MASTER_FOLDER = MASTER_FOLDER

def socketio_emit(event, data):
    try: socketio.emit(event, data)
    except Exception: print_redacted(f"[SOCKETIO] emit failed: {event}")


def _emit_notifications(payload):
    """Emit + report whether any tab was connected to receive it.
    socketio.emit never raises with zero clients, so callers keeping
    a page-load fallback (pixiv pending toast) need this signal."""
    socketio.emit("notifications", payload)
    with _CONNECTED_LOCK:
        return bool(_CONNECTED_SIDS)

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



def _suggest_query(data, key="query", lower=False, underscore=False):
    """One normalization for every tag-suggest handler. Non-string input
    (int/list from a malformed client) is an empty query, not a 500."""
    raw = data.get(key, "")
    q = raw.strip() if isinstance(raw, str) else ""
    if lower:
        q = q.lower()
    if underscore:
        q = re.sub(r"\s+", "_", q)
    return q


def _suggest_session(data, site):
    net = data.get("net_config")
    return get_session(site, net if isinstance(net, dict) else {})


def _suggest_names(items, keys=("value", "name", "tag", "title", "label"),
                   unescape=False):
    """Names out of an autocomplete payload: dicts take the first present
    key, bare strings pass through; deduped, order (popularity) kept."""
    out = []
    if isinstance(items, list):
        for item in items:
            val = None
            if isinstance(item, str):
                val = item
            elif isinstance(item, dict):
                for k in keys:
                    if isinstance(item.get(k), str) and item[k].strip():
                        val = item[k]
                        break
            if isinstance(val, str) and val.strip():
                out.append(html.unescape(val.strip()) if unescape else val.strip())
    return list(dict.fromkeys(out))


_SUGGEST_MAX_BYTES = 1024 * 1024


def _suggest_bytes(resp):
    """Autocomplete body capped at 1 MiB, streamed; None when over cap.

    Callers pass stream=True so an unbounded/hostile upstream body is
    never fully buffered. The body is cached on the response so a
    JSON-then-XML fallback can re-read it after the stream is spent."""
    if hasattr(resp, "_rems_suggest_body"):
        return resp._rems_suggest_body  # may be None (over cap)
    body = None
    iter_content = getattr(resp, "iter_content", None)
    if callable(iter_content):
        chunks, total = [], 0
        try:
            for chunk in iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > _SUGGEST_MAX_BYTES:
                    chunks = None
                    break
                chunks.append(chunk)
        finally:
            close = getattr(resp, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        if chunks is not None:
            body = b"".join(chunks)
    elif isinstance(getattr(resp, "content", None), (bytes, bytearray)):
        if len(resp.content) <= _SUGGEST_MAX_BYTES:
            body = bytes(resp.content)
    else:
        raw = str(getattr(resp, "text", "") or "").encode("utf-8", "replace")
        if len(raw) <= _SUGGEST_MAX_BYTES:
            body = raw
    try:
        resp._rems_suggest_body = body
    except Exception:
        pass
    return body


def _suggest_json(resp):
    body = _suggest_bytes(resp)
    if body is None:
        raise ValueError("autocomplete response exceeds 1 MiB")
    return json.loads(body)


def _suggest_text(resp):
    body = _suggest_bytes(resp)
    if body is None:
        return None
    return body.decode(getattr(resp, "encoding", None) or "utf-8", "replace")


_SUGGEST_HOSTS = frozenset({"safebooru.org", "konachan.com", "capi-v2.sankakucomplex.com"})


def _live_tag_suggest(session, target_url, params=None, timeout=5):
    """GET a public autocomplete endpoint and coerce the response to list[str].

    The URL is validated against a literal host allowlist before any
    request: callers pass constants, and anything else is refused."""
    parts = urllib.parse.urlsplit(target_url)
    if parts.scheme != "https" or parts.hostname not in _SUGGEST_HOSTS:
        return []
    try:
        resp = session.get(target_url, params=params, timeout=timeout, stream=True)
        if resp.status_code != 200:
            return []
        try:
            data = _suggest_json(resp)
        except Exception:
            return []
        # ponytail: autocomplete endpoints serve database junk ("1girl,") —
        # no valid booru tag ends with a comma
        out = [t for t in _suggest_names(data, unescape=True)
               if not t.endswith(",")]
        return out[:50]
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

    if site == "safe": session.headers.update({"User-Agent": "Rems_Dl/6.0", "Accept": "application/json"})
    elif site == "zero":
        session.headers.update({"User-Agent": "Mozilla/5.0", "Accept": "text/html,application/json,*/*"})
        adapter = HTTPAdapter(max_retries=Retry(total=3, backoff_factor=2.0, status_forcelist=[429, 500, 502, 503, 504], allowed_methods=["GET"]))
        session.mount("https://", adapter); session.mount("http://", adapter)
    elif site in ["neko"] or site == "yande": session.headers.update({"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    elif site == "kona":
        # same UA as the konachan worker itself — Mozilla gets 403 on tag.json
        session.headers.update({"User-Agent": "Rems_Dl/6.0 (by RemLover on GitHub)", "Accept": "application/json"})
    elif site == "dan":
        # help:api — identify with a unique UA, never impersonate a browser
        session.headers.update({"User-Agent": "Rems_Dl/6.0", "Accept": "application/json"})
    elif site == "gelbooru":
        # same UA as the gelbooru worker itself — bare python-requests gets 401
        session.headers.update({"User-Agent": "Rems_Dl/6.0 (by RemLover on GitHub)", "Accept": "application/json"})
    else:
        # Generic JSON-friendly UA for all booru/autocomplete fallbacks
        session.headers.update({"User-Agent": "Mozilla/5.0 (RemGodCatcher/5.1)", "Accept": "application/json"})
    with _SESSIONS_LOCK:
        winner = _SESSIONS.get(key)
        if winner is not None:
            session.close()  # lost the build race — don't leak its pool
            return winner
        if len(_SESSIONS) > 64:
            evicted = list(_SESSIONS.values())
            _SESSIONS.clear()  # a settings change rekeys; never let it grow
        else:
            evicted = []
        _SESSIONS[key] = session
    for old in evicted:
        try: old.close()
        except Exception: pass
    return session


@app.route("/")
def index():
    # version-stamp css/js links so the webview cache can never serve stale
    # assets after an edit (this bit us once: fixed CSS invisible until purge)
    with open(os.path.join(STATIC_FOLDER, "index.html"), encoding="utf-8") as f:
        page_html = f.read()
    # Render the durable effects choice before JavaScript or unrelated startup work.
    _ui_cfg = DatabaseManager.load_ui_config()
    mode = _ui_cfg.get("performance_mode", "lite")
    mode = "full" if mode == "full" else "lite"
    surface = resolve_surface_style(_ui_cfg)
    page_html = page_html.replace('<head>', '<head>\n    <meta name="rems-performance-mode" content="' + mode + '">', 1)
    # Extensions panel is hidden in the frontend by default (Hanekawa,
    # 2026-12-30): the backend stays fully functional, but the panel only
    # appears for operators who opted into local extensions — the same
    # REMS_ALLOW_LOCAL_EXT=1 that gates installing one.
    if os.environ.get("REMS_ALLOW_LOCAL_EXT") == "1":
        page_html = page_html.replace('<head>', '<head>\n    <meta name="rems-extensions-ui" content="1">', 1)
    if access_guard.base_path:
        # nginx strips the subpath prefix before forwarding, so every URL the
        # browser uses must carry it — the frontend reads this global.
        # meta, not inline script: CSP script-src has no 'unsafe-inline'
        import html as _html
        page_html = page_html.replace('<head>', '<head>\n    <meta name="rems-base" content="' +
                            _html.escape(access_guard.base_path, quote=True) + '">', 1)
    page_html = page_html.replace('<html lang="en">', '<html lang="en" data-effects="' + mode + '" data-surface="' + surface + '">', 1)
    label = "Full effects" if mode == "full" else "Lightweight (recommended)"
    option = '<option value="' + mode + '">'
    page_html = page_html.replace(option + label, option[:-1] + ' selected>' + label, 1)
    for name in (
        "css/style.css", "css/shell.css", "css/jxl.css",
        "js/appearance.js", "js/script.js", "js/gpu-lanczos.js", "js/viewer.js", "js/contextmenu.js", "js/selection.js",
        "js/planning.js", "js/ux.js", "js/jxl.js",
    ):
        asset_path = os.path.join(STATIC_FOLDER, *name.split("/"))
        if not os.path.isfile(asset_path):
            continue
        st = os.stat(asset_path)
        v = f"{st.st_mtime_ns}-{st.st_size}"
        page_html = page_html.replace(name + '"', f"{name}?v={v}\"")
    return Response(page_html, mimetype="text/html")

def _contained_file(base, joined):
    """Real path of `joined` iff it is a file inside `base` (symlinks
    resolved), else None. safe_join rejects traversal lexically; this
    recheck stops a symlinked entry inside the tree from serving files
    outside it."""
    if joined is None:
        return None
    candidate = os.path.realpath(joined)
    if candidate.startswith(os.path.realpath(base) + os.sep) \
            and os.path.isfile(candidate):
        return candidate
    return None


@app.route("/user_wallpapers/<path:filename>")
def custom_wallpaper(filename):
    custom_dir = os.path.join(BASE_DIR, "user_wallpapers")
    # safe_join is the containment sanitizer CodeQL recognises; the bare
    # startswith recheck in _contained_file keeps the resolved candidate
    # inside the served dir (symlinks included) before any file sink.
    candidate = _contained_file(custom_dir, safe_join(custom_dir, filename))
    if candidate is not None:
        return send_file(candidate, conditional=True)
    wallpaper_dir = os.path.join(STATIC_FOLDER, "wallpaper")
    fallback = _contained_file(wallpaper_dir,
                               safe_join(wallpaper_dir, filename))
    if fallback is None:
        return "Not Found", 404
    return send_file(fallback, conditional=True)

# Paths the user actually returned from the native picker (KDE kdialog/zenity),
# with an expiry. upload_wallpaper's path mode accepts only these — without this
# gate a same-origin script could POST any absolute path and have the server read
# and re-serve an arbitrary local image.
_WP_PICK_TTL = 300
# path -> (kind, timestamp); kind-scoped so an image pick can never be
# replayed as a cookie-file pick (or vice versa), single-use so a picked
# path cannot be re-read for the whole TTL window.
_wp_recent_picks: dict[str, tuple] = {}


def _remember_wp_pick(path: str, kind: str = "images") -> None:
    now = time.time()
    for p, entry in list(_wp_recent_picks.items()):
        ts = entry[1] if isinstance(entry, tuple) else 0
        if now - ts > _WP_PICK_TTL:
            _wp_recent_picks.pop(p, None)
    _wp_recent_picks[path] = (kind, now)


def _consume_wp_pick(picked, kind: str) -> bool:
    """Validate + burn a recorded pick: right kind, fresh, exactly once."""
    if not picked:
        return False
    entry = _wp_recent_picks.pop(picked, None)
    if not isinstance(entry, tuple) or len(entry) != 2:
        return False
    pick_kind, ts = entry
    return pick_kind == kind and time.time() - ts <= _WP_PICK_TTL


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
            # Allowlist: only a path the native picker returned (recorded
            # server-side) may be read. Use the recorded key itself, never
            # the request string, so user input never reaches the file sink.
            picked = next((k for k in _wp_recent_picks if k == src_path), None)
            if not _consume_wp_pick(picked, "images"):
                return jsonify({"success": False,
                                "error": "Pick an image with the file dialog first"}), 403
            src_path = os.path.realpath(picked)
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
def static_files(path):
    # safe_join (CodeQL-recognised containment) instead of handing the raw
    # user path to send_from_directory; missing/dir paths 404 as before.
    joined = _contained_file(STATIC_FOLDER, safe_join(STATIC_FOLDER, path))
    if joined is None:
        return "Not Found", 404
    return send_file(joined, conditional=True)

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
        cfg = settings.update(data)
        settings.save_config()
        if cfg.get("use_proxy"):
            os.environ["HTTP_PROXY"] = str(cfg.get("proxy_url") or "")
            os.environ["HTTPS_PROXY"] = str(cfg.get("proxy_url") or "")
            # ponytail: broken proxy must never blackhole localhost UI — always bypass
            _np = {h.strip() for h in os.environ.get("no_proxy", "").split(",") if h.strip()}
            os.environ["no_proxy"] = ",".join(sorted(_np | {"127.0.0.1", "localhost"}))
            os.environ["NO_PROXY"] = os.environ["no_proxy"]
        else:
            os.environ["HTTP_PROXY"] = ""
            os.environ["HTTPS_PROXY"] = ""
            os.environ["no_proxy"] = "*"
        return jsonify({"success": True})
    return jsonify(settings.snapshot())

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
        folder = (_json_dict() or {}).get("folder", "")
        if isinstance(folder, str):
            folder = folder.strip()
        if not isinstance(folder, str) or not folder or "\x00" in folder:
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
    if sys.platform == "win32":
        try:
            # Literal script; the start path travels via the environment,
            # never interpolated into -Command (command-line injection sink).
            ps_script = (
                "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
                "$ErrorActionPreference = 'Stop'; "
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$owner = New-Object System.Windows.Forms.Form; "
                "$owner.TopMost = $true; "
                "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
                "$f.SelectedPath = $env:REMS_PICK_START; "
                "$f.Description = 'Select folder'; "
                "try { if ($f.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $f.SelectedPath } } "
                "finally { $f.Dispose(); $owner.Dispose() }"
            )
            r = subprocess.run(["powershell", "-STA", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False,
                               env={**os.environ, "REMS_PICK_START": safe_start},
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if r.returncode == 0:
                out = (r.stdout or "").strip()
                return out or None
        except Exception:
            pass
    elif sys.platform == "darwin":
        try:
            # Literal script; start path via env (system attribute), never
            # interpolated into the AppleScript source.
            osa = ('POSIX path of (choose folder with prompt "Select download folder:" '
                   'default location POSIX file (system attribute "REMS_PICK_START"))')
            r = subprocess.run(["osascript", "-e", osa], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False,
                               env={**os.environ, "REMS_PICK_START": safe_start})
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
                r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, check=False)
                if r.returncode == 0:
                    out = (r.stdout or "").strip().split("\n")[0].strip()
                    return out or None
                if r.returncode == 1:
                    return None  # cancelled: never pop a second dialog
                continue  # dialog itself failed; try the next one
            except FileNotFoundError:
                continue
            except subprocess.TimeoutExpired:
                return None  # dialog hung; a second one would too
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
        path = os.path.realpath(picked)
        if not os.path.isdir(path):
            return jsonify({"error": "picked folder does not exist"}), 400
    except Exception as e:
        print_redacted("Folder browse error:", e)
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
        path = os.path.realpath(picked)
        if not os.path.isdir(path):
            return jsonify({"error": "picked folder does not exist"}), 400
        return jsonify({"path": path})
    except Exception as e:
        print_redacted("Gallery root browse error:", e)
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
    kdialog_filter, zenity_filter = _PICK_FILTERS.get(kind, _PICK_FILTERS["images"])
    dialog_home = os.path.expanduser("~")
    for cmd in (
        ["kdialog", "--getopenfilename", dialog_home, kdialog_filter],
        ["zenity", "--file-selection", zenity_filter,
         f"--filename={dialog_home}/"],
    ):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, check=False)
            if r.returncode == 0:
                out = (r.stdout or "").strip().split("\n")[0].strip()
                return out or None
            if r.returncode == 1:
                return None  # cancelled: never pop a second dialog
            continue
        except subprocess.TimeoutExpired:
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
    kind = (_json_dict() or {}).get("kind", "images")
    if not isinstance(kind, str) or kind not in _PICK_FILTERS:
        return jsonify({"error": "unknown kind"}), 400
    if not (sys.platform.startswith("linux") and
            "kde" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower()):
        return jsonify({"error": "no native picker"}), 501
    try:
        picked = _pick_image_file_desktop(kind)
    except Exception as e:
        print_redacted("File browse error:", e)
        return jsonify({"error": "file browse failed"}), 500
    if picked is None:
        return jsonify({"cancelled": True})
    if picked is False:
        return jsonify({"error": "No file picker available"}), 500
    _remember_wp_pick(picked, kind)
    return jsonify({"path": picked})


def _pick_jxl_image():
    # ponytail: kdialog first — KDE expects Dolphin's own dialog here (same
    # order as /api/file/browse); the pywebview chooser surfaces a generic
    # toolkit file browser instead, which is what users reported seeing
    if sys.platform.startswith('linux'):
        for command in (['kdialog', '--getopenfilename', os.path.expanduser('~'), 'Images|*.png *.jpg *.jpeg *.webp *.jxl'],
                        ['zenity', '--file-selection', '--file-filter=Images | *.png *.jpg *.jpeg *.webp *.jxl']):
            try:
                result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, check=False)
                if result.returncode == 0:
                    return result.stdout.strip() or None
                if result.returncode == 1:
                    return None  # user cancelled: no second dialog
                continue
            except FileNotFoundError:
                continue
            except subprocess.TimeoutExpired:
                return None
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
    old, new = os.path.realpath(str(source)), os.path.realpath(str(target))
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
                    shared._reindex_gallery_locked(cache['data'])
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
    # hold BEFORE enqueue: the idle consumer can convert+release before a
    # late mark lands, leaving the card held unpublished forever
    shared.mark_download_held(target)
    _auto_jxl_queue.put((target, max(1, min(9, effort))))


def _auto_jxl_spawn_worker(request_path, response_path):
    return subprocess.Popen(jxl_service.command(request_path, response_path),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=os.name != 'nt',
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def _auto_jxl_convert_one(path, effort):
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
            log_msg("jxl-auto", "JPEG XL codec missing (install pillow-jxl-plugin); keeping original")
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
                    # Kill the whole tree, not just the worker: its
                    # encoder grandchild (ffmpeg/cjxl) survived a
                    # plain terminate/kill and kept the staged output
                    # and CPU. POSIX: the worker is a session leader,
                    # so its pid is the process group.
                    if os.name != 'nt':
                        import signal as _signal
                        try:
                            os.killpg(process.pid, _signal.SIGTERM)
                        except (ProcessLookupError, PermissionError):
                            process.terminate()
                    else:
                        process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        if os.name != 'nt':
                            import signal as _signal
                            try:
                                os.killpg(process.pid, _signal.SIGKILL)
                            except (ProcessLookupError, PermissionError):
                                process.kill()
                        else:
                            subprocess.run(
                                ['taskkill', '/PID', str(process.pid),
                                 '/T', '/F'],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, check=False)
                            if process.poll() is None:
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
    if not _local_desktop_request():
        # writes the SERVER's clipboard: a remote/headless client must not
        # clobber (or probe) the host desktop clipboard
        return jsonify({"error": "The clipboard runs on the server machine"}), 501
    import shutil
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
                    for root, dirs, files in os.walk(base):
                        dirs[:] = [d for d in dirs if d not in (".trash", ".dedup-trash")]
                        for f in files:
                            fallback_index.setdefault(f, []).append(root)
                found = ""
                for hit in (name, (stem + ".jxl") if stem else ""):
                    roots = fallback_index.get(hit) if hit else None
                    if not roots or len(roots) != 1:
                        continue  # ambiguous basename: never copy a twin
                    root = roots[0]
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
                # Literal script; paths as JSON in the environment, never
                # interpolated into -Command (command-line injection sink).
                ps_cmd = ("$paths = @($env:REMS_CLIP_PATHS | ConvertFrom-Json); "
                          "Set-Clipboard -LiteralPath $paths")
                r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False,
                                   env={**os.environ,
                                        "REMS_CLIP_PATHS": json.dumps(resolved_paths)})
                if r.returncode == 0:
                    return jsonify({"ok": True})
            except Exception as e:
                print_redacted("Clipboard error:", e)
                return jsonify({"error": "internal clipboard error"}), 500
        return jsonify({"error": "no clipboard tool"}), 501

    # macOS native file clipboard
    if sys.platform == "darwin":
        if resolved_paths:
            try:
                # Literal script; one env var per path (any filename byte
                # except NUL survives), never interpolated into AppleScript.
                osa_cmd = (
                    'set n to (system attribute "REMS_CLIP_COUNT") as integer\n'
                    'set items to {}\n'
                    'repeat with i from 0 to n - 1\n'
                    'set end of items to POSIX file (system attribute ("REMS_CLIP_PATH_" & i))\n'
                    'end repeat\n'
                    'set the clipboard to items'
                )
                clip_env = {**os.environ, "REMS_CLIP_COUNT": str(len(resolved_paths))}
                clip_env.update({f"REMS_CLIP_PATH_{i}": p
                                 for i, p in enumerate(resolved_paths)})
                r = subprocess.run(["osascript", "-e", osa_cmd], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False,
                                   env=clip_env)
                if r.returncode == 0:
                    return jsonify({"ok": True})
            except Exception as e:
                print_redacted("Clipboard error:", e)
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
        print_redacted("Clipboard error:", e)
        return jsonify({"error": "internal clipboard error"}), 500

# Secrets GET /api/api-settings must not return in plaintext; logins and the
# cookie-file PATH field (x_cookies) stay readable
_SECRET_SETTING_KEYS = frozenset({
    "rule34_api_key", "gelbooru_api_key", "danbooru_api_key", "gsbooru_api_key",
    "konachan_password", "sanka_password", "zerochan_password",
    "pixiv_refresh_token", "pixiv_cookie",
})
_SETTINGS_MASK = "\u2022\u2022\u2022\u2022"
_API_SETTINGS_LOCK = threading.Lock()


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
        data = _json_dict()
        if data is None:  # malformed/non-dict JSON: never report false success
            return jsonify({"error": "invalid payload"}), 400
        # Only fields actually posted are written. load_api_settings()
        # merges runtime env over the .env file, so re-saving the merged
        # dict would persist env-only secrets (shell/systemd-injected)
        # into .env on disk. A field posted as the exact mask sentinel
        # means "keep what is stored" and is dropped from the save
        # entirely — wherever the stored value lives, it stays there.
        # The load->save span is locked so two concurrent saves cannot
        # interleave and resurrect a cleared credential.
        with _API_SETTINGS_LOCK:
            stored = settings.load_api_settings()
            to_save = {}
            for k, v in data.items():
                if k not in stored or not isinstance(v, str):
                    continue
                if v == _SETTINGS_MASK and (k in _SECRET_SETTING_KEYS
                                             or k == "x_cookies"):
                    continue
                to_save[k] = v
            if to_save:
                settings.save_api_settings(to_save)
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
            # Allowlist: read the server-recorded picker key, never the
            # request string (same gate as upload_wallpaper).
            picked = next((k for k in _wp_recent_picks if k == src_path), None)
            if not _consume_wp_pick(picked, "cookies"):
                return jsonify({"success": False,
                                "error": "Pick the file with the file dialog first"}), 403
            src_path = os.path.realpath(picked)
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
        # Windows has no O_NOFOLLOW: refuse a planted symlink explicitly
        # or the open below would write the session cookies through it
        # onto an arbitrary file.
        if os.path.islink(staged):
            return jsonify({"success": False,
                            "error": "could not stage the cookie file"}), 400
        # live session cookies — owner-only read, like the staged access token
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                     | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            # stage only the two X cookies, never the whole export:
            # other sites' sessions must not persist on disk
            f.write(converted + "\n")
        os.chmod(staged, 0o600)  # pre-existing files keep their old mode
        return jsonify({"success": True, "path": staged})
    except OSError as e:
        print_redacted("X cookie import error:", e)
        return jsonify({"success": False, "error": "could not stage the cookie file"}), 400

_PIXIV_OAUTH = {"verifier": "", "at": 0.0}  # pending PKCE verifier, set by /api/pixiv/oauth/start


@app.route("/api/pixiv/oauth/start", methods=["POST"])
def pixiv_oauth_start():
    """Start gallery-dl's `oauth:pixiv` flow: mint a PKCE challenge and hand
    the user the login URL to open in their browser."""
    import base64 as _base64
    import secrets as _secrets

    verifier = _base64.urlsafe_b64encode(_secrets.token_bytes(64)).rstrip(b"=").decode()
    challenge = _base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    _PIXIV_OAUTH.update(verifier=verifier, at=time.time())
    oauth_url = ("https://app-api.pixiv.net/web/v1/login?client=pixiv-android"
           f"&code_challenge_method=S256&code_challenge={challenge}")
    return jsonify({"success": True, "url": oauth_url})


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


def _pixiv_login_code(session, login_url, params):
    """Follow the pixiv login redirect chain by hand, extracting the
    auth code. The session carries a manually-set PHPSESSID Cookie
    header, which requests would re-send to ANY redirect target —
    so hops are only followed while they stay on pixiv.net hosts
    (https), and the chain stops dead at a foreign host."""
    current, hop_params = login_url, params
    for _ in range(10):
        resp = session.get(current, params=hop_params, timeout=30,
                           allow_redirects=False)
        location = resp.headers.get("Location", "") or ""
        # a code is only trusted from a pixiv-host Location (or the
        # pixiv URL we just fetched) — a foreign redirect must not be
        # able to plant its own auth code into the exchange
        _loc_host = (urllib.parse.urlsplit(
            urllib.parse.urljoin(current, location)).hostname or "").lower() \
            if location else ""
        if location and (_loc_host == "pixiv.net"
                         or _loc_host.endswith(".pixiv.net")):
            cm = re.search(r"[?&]code=([^&#]+)", location)
            if cm:
                return urllib.parse.unquote(cm.group(1))
        if resp.status_code not in (301, 302, 303, 307, 308) or not location:
            cm = re.search(r"[?&]code=([^&#]+)", resp.text or "")
            return urllib.parse.unquote(cm.group(1)) if cm else None
        target = urllib.parse.urljoin(current, location)
        parts = urllib.parse.urlsplit(target)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or not (
                host == "pixiv.net" or host.endswith(".pixiv.net")):
            return None  # never carry PHPSESSID off pixiv hosts
        current, hop_params = target, None
    return None


def _pixiv_token_post(session, code, verifier):
    resp = session.post(
        "https://oauth.secure.pixiv.net/auth/token",
        # body holds client_secret + code_verifier and the session may
        # carry the PHPSESSID cookie: a redirect must not re-post them
        allow_redirects=False,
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
    body = response_json(resp)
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
            m = re.search(r"PHPSESSID=([0-9a-fA-F_]+)", raw)
            phpsessid = m.group(1) if m else raw.split(";")[0].strip()
            if not phpsessid or "=" in phpsessid:
                return jsonify({"success": False, "error": "Could not find PHPSESSID in the provided cookie"}), 400
            session = _pixiv_session(phpsessid)
            verifier = _base64.urlsafe_b64encode(_secrets.token_bytes(64)).rstrip(b"=").decode()
            challenge = _base64.urlsafe_b64encode(
                hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            state = _secrets.token_urlsafe(16)

            login_url = "https://app-api.pixiv.net/web/v1/login"
            params = {"client": "pixiv-android", "code_challenge": challenge,
                      "code_challenge_method": "S256", "state": state}
            code = _pixiv_login_code(session, login_url, params)
            if not code:
                return jsonify({"success": False, "error": "Login with this cookie failed (no auth code returned). The cookie may be expired — log "
                    "in to pixiv.net again and copy a fresh PHPSESSID."}), 400
        else:
            cm = re.search(r"[?&]code=([^&#]+)", raw)
            if cm:
                code = urllib.parse.unquote(cm.group(1))
            elif " " in raw or raw.startswith("http"):
                return jsonify({"success": False, "error": "No code= found — paste the 'code' value (or the full callback URL) of the last "
                    "'callback?state=...' Network entry."}), 400
            else:
                code = raw
            verifier = _PIXIV_OAUTH["verifier"]
            _verifier_at = _PIXIV_OAUTH.get("at", 0.0)
            if not verifier or (_verifier_at and time.time() - _verifier_at > 600):
                return jsonify({"success": False, "error": "No login URL started — click 'Get login URL' in Settings → Pixiv first (your code must "
                    "match its code_challenge)."}), 400
            session = _pixiv_session()

        refresh_token, err = _pixiv_token_post(session, code, verifier)
        if _PIXIV_OAUTH.get("verifier") == verifier:
            _PIXIV_OAUTH.update(verifier="", at=0.0)  # one-time: consume after exchange
        if err:
            return jsonify({"success": False, "error": err}), 400
        if not refresh_token:
            return jsonify({"success": False, "error": "Token exchange returned no refresh token"}), 400

        data = {"pixiv_refresh_token": refresh_token}
        if "PHPSESSID" in raw:
            data["pixiv_cookie"] = raw
        # Same lock as the api-settings load->save span: an unlocked
        # save here could interleave with a settings save that had
        # already loaded the old token and resurrect it.
        with _API_SETTINGS_LOCK:
            settings.save_api_settings(data)
        return jsonify({"success": True, "refresh_token": _SETTINGS_MASK})
    except Exception as e:
        print_redacted("Pixiv auth error:", e)
        return jsonify({"success": False, "error": "pixiv auth failed"}), 500

@app.route("/api/tags/zerochan", methods=["POST"])
def get_zerochan_suggestions():
    data = _json_dict() or {}
    query = _suggest_query(data)
    if len(query) < 2: return jsonify(_merge_learned_and_online("zero", query, []))
    cleaned = []
    try:
        session = _suggest_session(data, "zero")
        session.headers.update({"X-Requested-With": "XMLHttpRequest", "Referer": "https://www.zerochan.net/"})
        resp = session.get("https://www.zerochan.net/suggest", params={"q": query}, timeout=5, stream=True)
        if resp.status_code == 200:
            text = _suggest_text(resp) or ""
            try:
                if "{" in text or "[" in text:
                    sugs = json.loads(text)
                else:
                    sugs = [s.strip() for s in text.splitlines() if s.strip()]
            except Exception:
                sugs = [s.strip() for s in text.splitlines() if s.strip()]
            cleaned = [c for c in dict.fromkeys(
                n.split('|')[0].strip() for n in _suggest_names(sugs)) if c]
    except Exception: pass
    return jsonify(_merge_learned_and_online("zero", query, cleaned))

@app.route("/api/tags/safe", methods=["POST"])
def get_safe_suggestions():
    data = _json_dict() or {}
    query = _suggest_query(data, lower=True, underscore=True)
    if len(query) < 2: return jsonify(_merge_learned_and_online("safe", query, []))
    names = []
    try:
        session = _suggest_session(data, "safe")
        live = _live_tag_suggest(
            session, "https://safebooru.org/autocomplete.php", params={"q": query})
        if live: return jsonify(_merge_learned_and_online("safe", query, live))
    except Exception: pass
    try:
        session = _suggest_session(data, "safe")
        resp = session.get("https://safebooru.org/index.php",
                           params={"page": "dapi", "s": "tag", "q": "index",
                                   "name_pattern": query + "%", "orderby": "count",
                                   "order": "DESC", "limit": 50, "json": 1},
                           timeout=5, stream=True)
        if resp.status_code == 200:
            try:
                payload = _suggest_json(resp)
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
                    root = _et.fromstring(_suggest_bytes(resp) or b"")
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
    data = _json_dict() or {}
    query = _suggest_query(data)
    if len(query) < 2: return jsonify(_merge_learned_and_online("rule34", query, []))
    try:
        session = _suggest_session(data, "rule34")
        resp = session.get("https://api.rule34.xxx/autocomplete.php", params={"q": query}, timeout=3, stream=True)
        if resp.status_code == 200:
            live = _suggest_names(_suggest_json(resp), keys=("value",))
            if live: return jsonify(_merge_learned_and_online("rule34", query, live))
    except Exception: pass
    try:
        session = _suggest_session(data, "rule34")
        resp = session.get("https://gelbooru.com/index.php",
                           params={"page": "autocomplete2", "term": query,
                                   "type": "tag_query", "limit": 20}, timeout=5, stream=True)
        if resp.status_code == 200:
            live = _suggest_names(_suggest_json(resp), keys=("value",))
            if live: return jsonify(_merge_learned_and_online("rule34", query, live))
    except Exception: pass
    return jsonify(_merge_learned_and_online("rule34", query, []))

@app.route("/api/tags/zerochan/subtags", methods=["POST"])
def get_zerochan_subtags():
    """Sub-tag boxes (outfits etc.) from a Zerochan tag page carousel."""
    from workers.zerochan import parse_zerochan_subtags
    data = _json_dict() or {}
    tag = _suggest_query(data, key="tag").lstrip("-")
    if not tag:
        return jsonify([])
    # The tag becomes a URL path segment on a fixed host. Reject anything
    # that could change the path structure (separators, query/fragment,
    # percent-escapes, dot segments), then verify the built URL still
    # points at exactly that host before requesting it.
    if any(c in tag for c in "/\\?#%") or tag in (".", "..") or ".." in tag.split():
        return jsonify([])
    url = "https://www.zerochan.net/" + urllib.parse.quote_plus(tag)
    # Restriction guard on the final URL string: fixed scheme/host and a
    # single encoded path segment (quote_plus output charset only).
    if not re.fullmatch(
            r"https://www\.zerochan\.net/[A-Za-z0-9+._~%-]+", url):
        return jsonify([])
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != "www.zerochan.net":
        return jsonify([])
    try:
        session = _suggest_session(data, "zero")
        session.headers.update({"X-Requested-With": "XMLHttpRequest", "Referer": "https://www.zerochan.net/"})
        resp = session.get(url, timeout=10, stream=True)
        if resp.status_code == 200:
            return jsonify(parse_zerochan_subtags(_suggest_text(resp) or "")[:30])
    except Exception: pass
    return jsonify([])

@app.route("/api/tags/anime_dl/subtags", methods=["POST"])
def get_anime_dl_subtags():
    """Child tags via api.anime-pictures.net: resolve tag id, then /children."""
    from curl_cffi import requests as curl_requests
    data = _json_dict() or {}
    tag = _suggest_query(data, key="tag", lower=True)
    if not tag:
        return jsonify([])
    try:
        net = data.get("net_config", {}) or {}
        s = curl_requests.Session(impersonate="chrome131")
        if net.get("use_proxy") and net.get("proxy_url"):
            s.proxies = {"http": net["proxy_url"], "https": net["proxy_url"]}
        s.cookies.set("sitelang", "en", domain=".anime-pictures.net")
        r = s.get("https://api.anime-pictures.net/api/v3/tags", params={"tag": tag, "lang": "en"}, timeout=20, stream=True)
        if r.status_code != 200:
            return jsonify([])
        hits = [t for t in _suggest_json(r).get("tags", []) if isinstance(t, dict) and str(t.get("tag", "")).lower() == tag]
        if not hits:
            return jsonify([])
        r2 = s.get(f"https://api.anime-pictures.net/api/v3/tags/{hits[0]['id']}/children", params={"lang": "en"}, timeout=20, stream=True)
        if r2.status_code != 200:
            return jsonify([])
        kind: dict = {1: "character", 4: "artist", 5: "copyright", 7: "metadata"}
        out = []
        for t in _suggest_json(r2).get("tags", []):
            if not isinstance(t, dict) or not t.get("tag"):
                continue
            out.append({"name": t["tag"], "count": t.get("num_pub", t.get("num", 0)),
                        "kind": kind.get(t.get("type"), "tag"), "id": t.get("id")})
        return jsonify(out)
    except Exception:
        return jsonify([])

@app.route("/api/tags/yande", methods=["POST"])
def get_yande_suggestions():
    data = _json_dict() or {}
    query = _suggest_query(data, lower=True, underscore=True)
    if len(query) < 2: return jsonify(_merge_learned_and_online("yande", query, []))
    names = []
    try:
        session = _suggest_session(data, "yande")
        resp = session.get("https://yande.re/tag.json",
                           params={"name": query + "*", "order": "count", "limit": 20},
                           timeout=5, stream=True)
        if resp.status_code == 200:
            payload = _suggest_json(resp)
            items = payload if isinstance(payload, list) else payload.get("tags", [])
            names = [n for n in _suggest_names(items, keys=("name",))
                     if n.lower().startswith(query)]
    except Exception: pass
    return jsonify(_merge_learned_and_online("yande", query, names))

@app.route("/api/tags/kona", methods=["POST"])
def get_kona_suggestions():
    data = _json_dict() or {}
    query = _suggest_query(data, lower=True, underscore=True)
    if len(query) < 2: return jsonify(_merge_learned_and_online("kona", query, []))
    live = []
    try:
        session = _suggest_session(data, "kona")
        live = _live_tag_suggest(
            session, "https://konachan.com/tag.json",
            params={"name": query + "*", "limit": 50, "order": "count"})
    except Exception: pass
    return jsonify(_merge_learned_and_online("kona", query, live))

@app.route("/api/tags/dan/subtags", methods=["POST"])
def get_dan_subtags():
    """Related + wiki-linked tags from danbooru's related_tag endpoint."""
    data = _json_dict() or {}
    tag = _suggest_query(data, key="tag").lstrip("-")
    if not tag:
        return jsonify([])
    try:
        session = _suggest_session(data, "dan")
        _login, _key = os.environ.get("DANBOORU_LOGIN", ""), os.environ.get("DANBOORU_API_KEY", "")
        auth = (_login, _key) if _login and _key else None
        resp = session.get("https://danbooru.donmai.us/related_tag.json",
                           params={"query": tag}, auth=auth, timeout=8, stream=True)
        if resp.status_code != 200:
            return jsonify([])
        payload = _suggest_json(resp)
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
    data = _json_dict() or {}
    query = _suggest_query(data, lower=True)
    if len(query) < 2: return jsonify(_merge_learned_and_online("dan", query, []))
    names = []
    try:
        session = _suggest_session(data, "dan")
        auth = None
        _login, _key = os.environ.get("DANBOORU_LOGIN", ""), os.environ.get("DANBOORU_API_KEY", "")
        if _login and _key:
            auth = (_login, _key)
        resp = session.get("https://danbooru.donmai.us/autocomplete.json",
                           params={"search[query]": query + "*", "search[type]": "tag_query"},
                           auth=auth, timeout=5, stream=True)
        if resp.status_code == 200:
            names = _suggest_names(_suggest_json(resp), keys=("value",),
                                   unescape=True)[:20]
    except Exception: pass
    return jsonify(_merge_learned_and_online("dan", query, names))

@app.route("/api/tags/sankaku", methods=["POST"])
def get_sankaku_suggestions():
    data = _json_dict() or {}
    query = _suggest_query(data, lower=True)
    if len(query) < 2: return jsonify(_merge_learned_and_online("sankaku", query, []))
    names = []
    try:
        session = _suggest_session(data, "sankaku")
        resp = session.get("https://sankakuapi.com/tags/autosuggestCreating",
                           params={"lang": "en", "tag": query, "show_meta": 1,
                                   "target": "post", "show_rating": "true"},
                           timeout=5, stream=True)
        if resp.status_code == 200:
            payload = _suggest_json(resp)
            items = payload if isinstance(payload, list) else payload.get("tags", [])
            names = [n for n in _suggest_names(items, keys=("tagName", "name"))
                     if not n.endswith(",")]
    except Exception: pass
    if not names:
        try:
            session = _suggest_session(data, "sankaku")
            names = _live_tag_suggest(
                session, "https://capi-v2.sankakucomplex.com/autocomplete",
                params={"tag": query})
        except Exception: pass
    return jsonify(_merge_learned_and_online("sankaku", query, names))

@app.route("/api/tags/gelbooru", methods=["POST"])
def get_gelbooru_suggestions():
    data = _json_dict() or {}
    query = _suggest_query(data, lower=True, underscore=True)
    if len(query) < 2: return jsonify(_merge_learned_and_online("gelbooru", query, []))
    names = []
    try:
        session = _suggest_session(data, "gelbooru")
        params = {"page": "dapi", "s": "tag", "q": "index",
                  "name_pattern": query + "%", "orderby": "count",
                  "order": "DESC", "limit": 20, "json": 1}
        api_key = os.getenv("GELBOORU_API_KEY", "")
        user_id = os.getenv("GELBOORU_USER_ID", "")
        if api_key and user_id:
            params["api_key"] = api_key
            params["user_id"] = user_id
        resp = session.get("https://gelbooru.com/index.php", params=params, timeout=5, stream=True)
        if resp.status_code == 200:
            data = _suggest_json(resp)
            tags = data.get("tag", data) if isinstance(data, dict) else data
            names = [html.unescape(t["name"]) for t in tags if isinstance(t, dict) and t.get("name")]
    except Exception: pass
    return jsonify(_merge_learned_and_online("gelbooru", query, names))

@app.route("/api/tags/anime_dl", methods=["POST"])
def get_anime_dl_suggestions():
    data = _json_dict() or {}
    query = _suggest_query(data)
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
                  params={"tag": query, "lang": "en"}, timeout=10, stream=True)
        if r.status_code == 200:
            items = _suggest_json(r).get("tags", [])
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
    data = _json_dict() or {}
    query = _suggest_query(data, lower=True)
    if len(query) < 2: return jsonify([])
    try:
        session = _suggest_session(data, "eshuushuu")
        resp = session.get("https://e-shuushuu.net/api/v1/search",
                           params={"q": query, "limit": 25}, timeout=8, stream=True)
        if resp.status_code == 200:
            payload = _suggest_json(resp)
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
    data = _json_dict() or {}
    query = _suggest_query(data, lower=True)
    live = _refresh_nekosapi_live_tags(data.get("net_config", {}))
    # no query = the tag dropdown wants the whole vocabulary (~50 tags)
    if len(query) < 2:
        return jsonify(live)
    out = [t for t in live if t.lower().startswith(query)]
    return jsonify(out[:50])

_nekosapi_live_cache = {"tags": [], "at": 0.0}
_nekosapi_refreshing = False
_nekosapi_refresh_lock = threading.Lock()

def _harvest_nekosapi_tags(now, disk):
    session = get_session("nekosapi", {})
    seen = list(disk)
    for offset in (0, 100, 200, 300, 400):
        resp = session.get("https://api.nekosapi.com/v4/images",
                           params={"limit": 100, "offset": offset}, timeout=10)
        if resp.status_code != 200:
            # a failed harvest must not stamp the stale vocabulary fresh
            # for another day — leave cache/disk timestamps untouched so
            # the next request retries
            return
        items = response_json(resp).get("items", [])
        if not items:
            break
        for im in items:
            for t in im.get("tags", []) or []:
                if t and t not in seen:
                    seen.append(t)
    if seen:
        try:
            with open(os.path.join(DATABASE_DIR, "nekosapi_live_tags.json"),
                      "w", encoding="utf-8") as f:
                json.dump({"tags": seen, "at": now}, f)
        except Exception:
            pass
        _nekosapi_live_cache.update(tags=seen, at=now)

def _refresh_nekosapi_live_tags(_net_config):
    # ponytail: no tag catalogue endpoint exists, so harvest the
    # vocabulary from browsed images instead, refreshed daily
    now = time.time()
    if _nekosapi_live_cache["tags"] and now - _nekosapi_live_cache["at"] < 86400:
        return _nekosapi_live_cache["tags"]
    try:
        with open(os.path.join(DATABASE_DIR, "nekosapi_live_tags.json"),
                  "r", encoding="utf-8") as f:
            saved = json.load(f)
        disk = saved.get("tags", []) or []
        if disk and now - float(saved.get("at", 0)) < 86400:
            # preserve the saved stamp — resetting to now on every
            # startup would keep a day-old vocabulary "fresh" forever
            _nekosapi_live_cache.update(tags=disk, at=float(saved.get("at", 0)))
            return disk
    except Exception:
        disk = []
    # the harvest is 5 blocking HTTP pages — never hold the request thread
    # for that; serve yesterday's vocabulary and refresh in the background
    global _nekosapi_refreshing
    with _nekosapi_refresh_lock:
        claim = not _nekosapi_refreshing
        if claim: _nekosapi_refreshing = True
    if claim:

        def _bg():
            global _nekosapi_refreshing
            try:
                _harvest_nekosapi_tags(now, disk)
            finally:
                _nekosapi_refreshing = False

        try:
            threading.Thread(target=_bg, daemon=True).start()
        except Exception:
            _nekosapi_refreshing = False
            raise
    return disk

@app.route("/api/tags/nekosbest", methods=["POST"])
def get_nekosbest_endpoints():
    data = _json_dict() or {}
    return jsonify(_refresh_nekosbest_endpoints(data.get("net_config", {})))

_nekosbest_eps_cache = {"eps": {}, "at": 0.0}

def _refresh_nekosbest_endpoints(net_config):
    # /endpoints is the API's own category catalogue — daily refresh like nekosapi
    now = time.time()
    if _nekosbest_eps_cache["eps"] and now - _nekosbest_eps_cache["at"] < 86400:
        return _nekosbest_eps_cache["eps"]
    eps_file = os.path.join(DATABASE_DIR, "nekosbest_endpoints.json")
    disk = {}
    try:
        with open(eps_file, "r", encoding="utf-8") as f:
            saved = json.load(f)
        disk = saved.get("eps", {}) or {}
        if disk and now - float(saved.get("at", 0)) < 86400:
            _nekosbest_eps_cache.update(eps=disk, at=float(saved.get("at", 0)))
            return disk
    except Exception:
        pass
    try:
        session = get_session("neko", net_config or {})
        # nekos.best Cloudflare-blocks bare Mozilla — same UA the worker sends
        session.headers.update({"User-Agent": "Rems_Dl/6.0 (by RemLover on GitHub)"})
        resp = session.get("https://nekos.best/api/v2/endpoints", timeout=10, stream=True)
        if resp.status_code == 200:
            raw = _suggest_json(resp) or {}
            eps = {k: str((v or {}).get("format", "png")).lower()
                   for k, v in raw.items() if isinstance(k, str)}
            if eps:
                try:
                    with open(eps_file, "w", encoding="utf-8") as f:
                        json.dump({"eps": eps, "at": now}, f)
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
    data = _json_dict() or {}
    query = _suggest_query(data, lower=True)
    if len(query) < 2: return jsonify([])
    # ponytail: /tags has no search param — fetch all once/hour, filter here
    if not _nekosia_tags_cache["tags"] or time.time() - _nekosia_tags_cache["at"] > 3600:
        try:
            session = _suggest_session(data, "nekosia")
            resp = session.get("https://api.nekosia.cat/api/v1/tags", timeout=10, stream=True)
            if resp.status_code == 200:
                tags = _suggest_json(resp).get("tags", [])
                _nekosia_tags_cache["tags"] = [t for t in tags if isinstance(t, str)]
                _nekosia_tags_cache["at"] = time.time()
        except Exception: pass
    live = [t for t in _nekosia_tags_cache["tags"] if t.lower().startswith(query)][:50]
    return jsonify(live)

@app.route("/api/tags/gsbooru", methods=["POST"])
def get_gsbooru_suggestions():
    data = _json_dict() or {}
    query = _suggest_query(data, lower=True)
    if len(query) < 2: return jsonify(_merge_learned_and_online("gsbooru", query, []))
    names = []
    try:
        session = _suggest_session(data, "gsbooru")
        resp = session.get(
            "https://gsbooru.org/api/tags",
            # prefix match, not substring: "*ram*" matches "frame"/"scaramouche"
            params={"tag_string": f"{query}*", "limit": 10, "sort": "post_count"},
            headers={"Authorization": f"Bearer {os.getenv('GSBOORU_API_KEY', '')}"},
            timeout=8, stream=True)
        if resp.status_code == 200:
            items = _suggest_json(resp).get("tags", [])
            names = _suggest_names(items, keys=("name",))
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
    data = _json_dict() or {}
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
    data = _json_dict() or {}
    site = str(data.get("site") or "").strip().lower()
    tags = str(data.get("tags") or "").strip()
    if not site:
        return jsonify({"error": "site required"}), 400
    if not tags:
        return jsonify({"error": "tags required"}), 400
    if site not in SITE_ALIASES:
        return jsonify({"error": f"unknown site '{site}'"}), 400
    if len(tags) > 500 or len(str(data.get("note") or "")) > 500:
        return jsonify({"error": "tags/note too long (max 500)"}), 400
    entry = DatabaseManager.add_planning_entry(
        site, tags, str(data.get("rating") or "").strip(), str(data.get("note") or ""))
    if entry is None:
        return jsonify({"error": "an identical entry is already in the list", "duplicate": True}), 409
    return jsonify({"success": True, "entry": entry})

@app.route("/api/planning/update", methods=["POST"])
def update_planning_entry():
    data = _json_dict() or {}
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
        if not isinstance(data["completed"], bool):
            return jsonify({"error": "completed must be a boolean"}), 400
        patch["completed"] = data["completed"]
    entry = DatabaseManager.update_planning_entry(entry_id, patch)
    if entry is None:
        return jsonify({"error": "entry not found or empty fields"}), 404
    return jsonify({"success": True, "entry": entry})

@app.route("/api/planning/remove", methods=["POST"])
def remove_planning_entry():
    data = _json_dict() or {}
    if not data.get("id"):
        return jsonify({"error": "id required"}), 400
    if not DatabaseManager.remove_planning_entry(data["id"]):
        return jsonify({"error": "entry not found"}), 404
    return jsonify({"success": True})

@app.route("/api/planning/clear", methods=["POST"])
def clear_planning_entries():
    mode = ((_json_dict() or {}).get("mode") or "all")
    if mode not in ("all", "completed", "duplicates"):
        return jsonify({"error": "mode must be 'all', 'completed' or 'duplicates'"}), 400
    removed = DatabaseManager.clear_planning_list(mode)
    return jsonify({"success": True, "removed": removed})

@app.route("/api/planning/normalize", methods=["POST"])
def normalize_planning_text():
    text = (_json_dict() or {}).get("text")
    text = "" if text is None else str(text)
    if not text.strip():
        return jsonify({"error": "text required"}), 400
    if len(text) > 1_000_000:
        return jsonify({"error": "text too long (max 1000000 chars)"}), 413
    rows = normalize_bulk_text(text, existing=DatabaseManager.load_planning_list())
    return jsonify({"rows": rows, "sites": SITE_ORDER, "default_site": DEFAULT_SITE})

@app.route("/api/planning/import", methods=["POST"])
def import_planning_rows():
    data = _json_dict() or {}
    rows = data.get("rows") or []
    if not isinstance(rows, list) or not rows:
        return jsonify({"error": "rows required"}), 400
    skipped = 0
    items = []
    # when the sort is by row index, the app displays newest entries first,
    # so the paste order becomes the display order
    for row in reversed(rows[:10000]):
        if not isinstance(row, dict):
            skipped += 1
            continue
        site = str(row.get("site") or "").strip().lower()
        tags = str(row.get("tags") or "").strip()
        rating = str(row.get("rating") or "").strip()
        note = str(row.get("note") or "")
        if (site not in SITE_ALIASES or not tags or len(tags) > 500
                or len(note) > 500 or len(rating) > 100):
            skipped += 1
            continue
        items.append((site, tags, rating, note))
    added_entries, dup_skipped = DatabaseManager.add_planning_entries(items)
    return jsonify({"success": True, "added": len(added_entries),
                    "skipped": skipped + dup_skipped,
                    "truncated": len(rows) > 10000})

@app.route("/api/image_history", methods=["GET"])
def get_image_history():
    def _num(v, cast: type = int):
        try:
            return cast(v)
        except (TypeError, ValueError):
            return None
    limit = _num(request.args.get("limit"))
    if not limit or limit <= 0:
        limit = 300  # frontend page size; no unbounded full-archive read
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
    data = _json_dict() or {}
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

_FAVORITES_LOCK = threading.Lock()


@app.route("/api/favorites", methods=["GET", "POST"])
def manage_favorites():
    if request.method == "POST":
        data = _json_dict()
        if data is None:
            return jsonify({"success": False, "error": "invalid payload"}), 400
        site, tag, action = data.get("site"), data.get("tag"), data.get("action")
        if not isinstance(site, str) or not site.strip() or not isinstance(tag, str) or not tag.strip():
            return jsonify({"success": False, "error": "site and tag required"}), 400
        site, tag = site.strip(), tag.strip()
        if action is not None and action not in ("add", "remove"):
            return jsonify({"success": False, "error": "unknown action"}), 400
        # serialize load-check-toggle: concurrent POSTs must not both
        # observe the same state and double-toggle
        with _FAVORITES_LOCK:
            if action in ("add", "remove"):
                # Idempotent: retry/double-submit must not toggle back off.
                setter = getattr(DatabaseManager, "set_favorite", None)
                if setter is not None:
                    favs = setter(site, tag, action == "add")
                else:
                    favs = DatabaseManager.load_favorites()
                    present = {"site": site, "tag": tag} in favs
                    if present != (action == "add"):
                        favs = DatabaseManager.toggle_favorite(site, tag)
            else:
                favs = DatabaseManager.toggle_favorite(site, tag)
        return jsonify({"success": True, "favorites": favs})
    return jsonify(DatabaseManager.load_favorites())


EXTENSIONS_IMAGE = {'.jxl','.jpg','.jpeg','.png','.webp','.gif','.bmp','.tiff','.tif','.avif','.heic','.heif','.exr'}
from core.psd_raw import ALL_EXTS as _PSD_RAW_EXTS  # Lane C T5
EXTENSIONS_IMAGE = EXTENSIONS_IMAGE | set(_PSD_RAW_EXTS)
EXTENSIONS_VIDEO = {'.mp4','.webm','.mov','.avi','.mkv'}

def _walk_filepaths():
    cache = {}
    by_name = {}
    paths = set()   # exact stored strings seen this walk — see get_gallery
    # Master first; path keys are authoritative, while bare-name entries are
    # retained only as compatibility hints for old rows without a filepath.
    roots = [os.path.realpath(MASTER_FOLDER)] + _gallery_roots()
    for root_index, walk_root in enumerate(roots):
        for root, dirs, files in os.walk(walk_root):
            dirs[:] = [d for d in dirs if d not in (".trash", ".dedup-trash")]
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


def _history_iso(value):
    """History downloaded_at (epoch float or ISO str) -> ISO string."""
    if isinstance(value, (int, float)) and value:
        try:
            return datetime.fromtimestamp(value).isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    return value if isinstance(value, str) else ""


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
    if filepath:
        # known path: only the row's own path resolves, never a twin
        norm = str(filepath).replace("\\", "/")
        own = [c for c in candidates
               if str(c).replace("\\", "/").endswith("/" + norm)
               or str(c).replace("\\", "/") == norm]
        return own[0] if len(own) == 1 else None
    if len(candidates) == 1:
        return candidates[0]
    return fp_cache.get(img.get("filename", ""))

_fp_refreshing = False
_fp_refresh_lock = threading.Lock()

def _build_filepath_cache(force=False):
    global _fp_refreshing
    data = _fp_cache["data"]
    if force or data is None:
        return _walk_filepaths()          # cold start: must walk once
    # TTL expired: serve the stale copy right here — re-walking a 21k-file
    # library inside the request blocks /api/gallery behind it every 30s
    # Downloads update paths constantly; keep serving the stale cache instead
    # of re-walking the whole tree between batches.
    with _fp_refresh_lock:
        claim = (time.time() - _fp_cache["at"] >= _FP_CACHE_TTL
                 and not _fp_refreshing and not ACTIVE_JOBS)
        if claim: _fp_refreshing = True
    if claim:
        def _bg():
            global _fp_refreshing
            try:
                cache = _walk_filepaths()
                _auto_cull_gallery(cache.get("__paths__"))
            finally:
                _fp_refreshing = False
        try:
            threading.Thread(target=_bg, daemon=True).start()
        except Exception:
            _fp_refreshing = False
            raise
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
        print_redacted("Auto-cull error:", e)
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
        supported_ratings = {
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
            # per-image rating stored at download beats sniffing (and the
            # rule34 all-explicit shortcut): nekosapi lumps multi-rating
            # runs into one Safe_Sensitive_Questionable folder
            stored = str(img.get("rating") or "").strip().lower()
            if stored in ("safe", "sensitive", "questionable", "explicit"):
                return stored in rating_filters
            # ponytail: rule34 is all-explicit with no rating in path or tags
            if site == "rule34" and "explicit" in rating_filters:
                return True
            # lowered once per image — the nested rating loops reuse these
            fpl = img.get("filepath", "").lower()
            # whole path segments only: ".../Safe_Sensitive_Questionable/..."
            # must not count as Safe (nor Sensitive, nor Questionable)
            fpl_segs = frozenset(seg for seg in fpl.replace("\\", "/").split("/") if seg)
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
                if not any(exp in fpl_segs or exp in all_tags_l for exp in ("explicit", "nsfw", "rating:e", "r18", "lewd", "gasm")):
                    return True
            supported = supported_ratings.get(site or "")
            if supported is None:
                return False
            for rf in rating_filters:
                if rf not in supported:
                    continue
                for p in rating_aliases.get(rf, [rf]):
                    if p in all_tags_l or p in fpl_segs:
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
        elif exact and not neg:
            terms.append(("", neg, exact))  # "" quoted: matches nothing
    return terms


_DIM_TOKEN = re.compile(
    # adjacent \s* runs around the optional op/quote groups are polynomial
    # on space-heavy input (CodeQL) — every quantifier stays anchored to a
    # literal/op/digit, so internal spacing like "h:< 800" is no longer matched
    r'["\']?(-?)["\']?\b([hw])\s*:\s*["\']?(>?<?)?(\d+)(>?<?)?["\']?(?![\w])',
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
        # cap before int(): a 5000-digit token trips Python's int digit
        # limit (ValueError -> 500); no real dimension needs >9 digits
        conds.append((dim, op, min(int(m.group(4)[:9]) if len(m.group(4)) <= 9 else 999999999, 999999999), neg))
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
        found = set()
        aliases = {q} if exact else library_features.expand_term(q)
        for alias in aliases:
            found |= shared.search_tag_ids(alias, exact)
        keep = found if keep is None else (keep & found)
        if not keep:
            return set()
    if keep is None:
        # every term was a negation: start from the whole library
        keep = shared.all_gallery_ids()
    for q, neg, exact in terms:
        if neg:
            aliases = {q} if exact else library_features.expand_term(q)
            for alias in aliases:
                keep -= shared.search_tag_ids(alias, exact)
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
    preds, search = library_features.parse_system_terms(search)
    keep = _search_id_set(search) if search else None
    out = _apply_gallery_filters(images, keep, site_filters, fav_only,
                                  type_filters, rating_filters,
                                  ts_range=ts_range)
    if preds:
        dup_paths = ()
        if any(p[0] == "duplicate" for p in preds):
            dup_paths = _duplicate_filepaths()
        out = library_features.apply_system_predicates(
            out, preds, dup_paths=dup_paths,
            resolve=lambda fp: fp if os.path.isabs(fp or "")
            else os.path.join(MASTER_FOLDER, fp or ""))
    return out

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
    for i, img in enumerate(images):
        if walk_paths is not None and img.get("filepath") in walk_paths:
            continue
        cached = _filepath_cache_lookup(fp_cache, img)
        if cached and img.get("filepath") != cached:
            # replace the row in the local list only — img is a resident
            # dict shared with concurrent save/delete/favourite paths
            images[i] = {**img, "filepath": cached}
    images = [i for i in images if i.get("filepath")]
    images = _filter_gallery(images, search, site_filters, fav_only,
                             type_filters, rating_filters)
    if request.args.get("dedup") == "1":
        _seen, _uniq = set(), []
        for _img in images:
            _key = (_img.get("md5") or _img.get("filename") or "").lower()
            if _key and _key in _seen:
                continue
            _seen.add(_key)
            _uniq.append(_img)
        images = _uniq
    sort_gallery_images(images, sort_by, _image_timestamp)

    total = len(images)
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, total_pages)
    start = (page - 1) * per_page
    page_imgs = images[start:start + per_page]
    # warm=0: metadata-only range reads (viewer filmstrip spans the
    # whole gallery) must not queue thumbnail generation for hundreds
    # of images the user may never look at; cells reuse the gallery's
    # own cached thumbs.
    if request.args.get("warm") != "0":
        warm_page_thumbs(page_imgs)
    # tags are read for the page being returned, never for the whole gallery
    # — and onto copies, so the resident list does not slowly regrow them
    page_tags = shared.gallery_tags_for(
        [p.get("id") or p.get("filename") for p in page_imgs])
    page_imgs = [dict(p, tags=page_tags.get(p.get("id") or p.get("filename")) or {})
                 for p in page_imgs]
    # Placeholder hashes: lazy backfill from cached thumbs only,
    # never decode originals or block the page on a missing hash.
    for p in page_imgs:
        if p.get("thumbhash") or not p.get("filepath"):
            continue
        for _ext in (".jpg", ".png"):
            _tp = _thumb_cache_path(p["filepath"], _ext)
            if os.path.isfile(_tp):
                from core.thumbhash import encode_file as _th_encode
                _hash = _th_encode(_tp)
                if _hash:
                    p["thumbhash"] = _hash
                break

    return jsonify({
        "images": page_imgs,
        "total": total,
        "page": page,
        "total_pages": total_pages,
        "per_page": per_page
    })

@app.route("/api/gallery/favourite", methods=["POST"])
def toggle_gallery_fav():
    data = _json_dict() or {}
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
    # selections the old full save per toggle was the crawl. An explicit
    # boolean "favourite" is a set (idempotent — "Favourite selected" on a
    # mixed selection must not un-favourite the already-favourited ones);
    # absent, the legacy toggle contract stays for older clients.
    data = _json_dict() or {}
    raw_ids = data.get("ids")
    desired = data.get("favourite")
    if "favourite" in data and not isinstance(desired, bool):
        return jsonify({"success": False, "error": "favourite must be a boolean"}), 400
    ids = {i for i in raw_ids[:10000] if isinstance(i, (str, int))} if isinstance(raw_ids, list) else set()
    flipped = 0
    matched_ids = set()
    if ids:
        with shared._GALLERY_LOCK:
            gallery = shared.load_gallery()
            store = shared._store()
            for img in gallery["images"]:
                if img.get("id") in ids:
                    matched_ids.add(img.get("id"))
                    target = desired if desired is not None else not img.get("favourite", False)
                    if bool(img.get("favourite", False)) == target:
                        continue  # set contract: already there, no write
                    img["favourite"] = target
                    store.set_favourite(img.get("id"), target)
                    flipped += 1
    # flipped alone cannot tell "all already in the target state" from
    # "every id was stale/deleted" — matched/missing split the two
    result = {"success": True, "flipped": flipped,
              "matched": len(matched_ids), "missing": len(ids) - len(matched_ids)}
    if desired is not None:
        result["favourite"] = desired
    return jsonify(result)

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
        print_redacted("Extension catalog error:", e)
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
        print_redacted("Extension install error:", e)
        return jsonify({"success": False, "error": "extension install failed"}), 500

@app.route("/api/extensions/toggle", methods=["POST"])
def toggle_extension():
    try:
        data = _json_dict() or {}
        _id = data.get("id")
        ext_id = _id.strip() if isinstance(_id, str) else ""
        if "enabled" in data and not isinstance(data["enabled"], bool):
            return jsonify({"success": False,
                            "error": "enabled must be a boolean"}), 400
        enabled = data.get("enabled", True)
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
        print_redacted("Extension toggle error:", e)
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
        print_redacted("Extension uninstall error:", e)
        return jsonify({"success": False, "error": "extension uninstall failed"}), 500

@app.route("/api/extensions/check_update", methods=["POST"])
def check_extension_update():
    try:
        from core.extension_downloader import check_for_updates
        data = _json_dict() or {}
        ext_id = data.get("id") if isinstance(data.get("id"), str) else ""
        repo = data.get("repo") if isinstance(data.get("repo"), str) else ""
        ext_id, repo = ext_id.strip(), repo.strip()
        if not ext_id or not repo:
            return jsonify({"success": False, "error": "Missing extension ID or repository"}), 400
        # Same opt-in as install/toggle: without it this endpoint is an
        # unauthenticated-ish GitHub fetch oracle for arbitrary repos.
        if os.environ.get("REMS_ALLOW_LOCAL_EXT") != "1":
            return jsonify({"success": False,
                            "error": "Extension update checks are disabled; set REMS_ALLOW_LOCAL_EXT=1 to allow them"}), 403

        res = check_for_updates(ext_id, repo)
        return jsonify({"success": True, "update_info": res})
    except Exception as e:
        print_redacted("Extension update check error:", e)
        return jsonify({"success": False, "error": "extension update check failed"}), 500

@app.route("/api/gallery/favourite_by_name", methods=["POST"])
def toggle_gallery_fav_by_name():
    data = _json_dict() or {}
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
        for idx, img in enumerate(gallery.get("images", [])):
            if img_id is not None and img.get("id") != img_id:
                continue
            if img_id is None and fn and img.get("filename") != fn:
                continue
            if img_id is None and not fn and not wanted_path:
                continue
            if wanted_path and shared.gallery_path_key(img.get("filepath"), master_root=MASTER_FOLDER) != wanted_path:
                continue
            matches.append((idx, img))
        if not matches:
            return jsonify({"success": False, "error": "not found"}), 404
        if len(matches) > 1:
            return jsonify({"success": False,
                            "error": "filename is ambiguous; send gallery id or filepath"}), 409

        idx, img = matches[0]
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

        # Bare startswith containment BEFORE any os call on full_path:
        # CodeQL's path-injection barrier only recognises this inline shape
        # (the _allowed_image_dir helper call is not a barrier).
        root = _allowed_image_base(full_path)
        if root is None or not full_path.startswith(root + os.sep):
            # a row whose file (or whole external root) is gone is still
            # deletable; configured (possibly offline) roots count too
            root = None
            try:
                roots = [os.path.realpath(os.path.expanduser(str(r)))
                         for r in (DatabaseManager.load_ui_config().get("gallery_roots") or [])
                         if isinstance(r, str) and r.strip()]
            except Exception:
                roots = []
            for r in roots:
                if full_path.startswith(r + os.sep):
                    root = r
                    break
        if root is None or not full_path.startswith(root + os.sep):
            return jsonify({"success": False, "error": "Invalid gallery path"}), 403
        exists = os.path.exists(full_path)

        # Physical deletion must succeed (or already be absent) before the DB
        # row is removed. Previously an OSError still returned success after
        # deleting every same-basename database entry.
        if exists:
            try:
                try:
                    _st = os.stat(full_path)
                    _stat_info = (_st.st_mtime_ns, _st.st_size)
                except OSError:
                    _stat_info = None
                os.remove(full_path)
                _evict_caches(full_path, stat_info=_stat_info)
            except OSError as e:
                print_redacted("Gallery file delete error:", e)
                return jsonify({"success": False, "error": "Could not delete the file (details in server logs)"}), 500

        try:
            # Commit the exact persistent row before mutating the resident
            # list. If SQLite fails, retain the index entry so a rescan or
            # retry can reconcile the already-removed physical file.
            shared._store().delete(gid)
        except Exception as e:
            print_redacted("Gallery index delete error:", e)
            return jsonify({"success": False,
                            "error": "File removed but gallery index update failed (details in server logs)"}), 500
        gallery["images"].pop(idx)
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
        print_redacted("History delete error:", e)
    dedup_warning = False
    try:
        from core.dedup_store import get_store
        get_store().remove_by_filepath(full_path)
    except Exception as e:
        dedup_warning = True
        print_redacted("Dedup cleanup error:", e)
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
    # Junction via a literal PowerShell script with link/root in the
    # environment: cmd /c mklink re-parses its quoted arguments (%VAR%
    # expansion, embedded quotes), and user-set roots must never reach a
    # command line (py/command-line-injection).
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         "$ErrorActionPreference = 'Stop'; "
         "New-Item -ItemType Junction -Path $env:REMS_LINK_PATH "
         "-Target $env:REMS_LINK_TARGET | Out-Null"],
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        check=False,
        env={**os.environ, "REMS_LINK_PATH": link, "REMS_LINK_TARGET": root},
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0 or not os.path.isdir(link) or os.path.realpath(link) != target_real:
        raise OSError((proc.stderr or proc.stdout or "junction creation failed").strip())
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


# core.display_thumb reads Rems_Dl-owned state through these call-time
# getters so runtime folder switches and test monkeypatches apply.
_display_thumb.configure(
    master_folder=lambda: globals()["MASTER_FOLDER"],
    thumb_cache=lambda: globals()["THUMB_CACHE"],
    display_cache_dir=lambda: globals()["DISPLAY_CACHE_DIR"],
    preview_cache_dir=lambda: globals()["PREVIEW_CACHE_DIR"],
    gallery_roots=_gallery_roots,
    forget_fp_cache_path=_forget_fp_cache_path,
    ts_cache=_TS_CACHE,
    socketio=socketio,
    viewer_mute_active=lambda: _viewer_mute_active(),
    background_mute_hold=lambda *a, **k: _background_mute_hold(*a, **k),
    ext_image=EXTENSIONS_IMAGE,
    ext_video=EXTENSIONS_VIDEO,
)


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
    # Bare startswith containment BEFORE any os call on cand: CodeQL's
    # path-injection barrier only recognises this inline shape (a helper
    # call is not a barrier), and it keeps the probe inside allowed roots.
    root = _allowed_image_base(cand)
    if cand != full and root is not None and cand.startswith(root + os.sep) \
            and os.path.isfile(cand):
        return cand
    return full


def _resolve_gallery_media(filepath, jxl_sibling=False):
    """Shared prologue of file/preview/display/thumb: safe_join, allowed-
    root guard, converted-.jxl sibling (downloads convert after the
    history row was written — old card links must still resolve), then
    absolute-path recovery, guard rechecked. Returns (full, err): err
    403 = outside every allowed root, 404 = allowed but missing (full
    still set — thumb serves its stale cache from it), None = exists.
    Callers keep their own extension gate and a bare startswith recheck
    (CodeQL's containment barrier; a helper call is not)."""
    full = _safe_gallery_path(filepath)
    root = None if full is None else _allowed_image_base(full)
    if full is None or root is None or not full.startswith(root + os.sep):
        return None, 403
    if jxl_sibling and not os.path.isfile(full):
        converted = os.path.splitext(full)[0] + ".jxl"
        # bare startswith on the derived path too (CodeQL barrier shape)
        if converted != full and converted.startswith(root + os.sep) \
                and os.path.isfile(converted):
            full = converted
    full = _recover_abs_filepath(full, filepath)
    root = _allowed_image_base(full)
    if root is None or not full.startswith(root + os.sep):
        return None, 403
    return full, (None if os.path.isfile(full) else 404)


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
    payload = _json_dict() or {}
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
        protected_parent = (home_parent != os.path.dirname(home_parent)
                            and p.startswith(home_parent + os.sep)
                            and not p.startswith(home + os.sep))
        if (p == home or p == os.path.dirname(p) or home.startswith(p + os.sep)
                or protected_parent):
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
            print_redacted("Gallery root link error:", link_err)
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


def _psd_raw_render(full, max_edge=0, thumbnail=False):
    """Flattened PNG render for PSD/RAW (Lane C T5), or None when no
    optional engine can decode it. Thumbnails use the embedded RAW
    preview only — never a demosaic."""
    from core import psd_raw
    return psd_raw.render_cached(
        full, os.path.join(DATABASE_DIR, "psd_raw_cache"),
        max_edge=max_edge, thumbnail=thumbnail)

@app.route("/api/gallery/file/<path:filepath>")
def gallery_file(filepath):
    # safe_join first (traversal/absolute rejection), then realpath+guard:
    # normpath+startswith alone lets "../<prefix-sibling>" through when a
    # root's name prefixes another directory (foo vs foobar) — the guard is
    # sep-suffixed and covers master + extra gallery roots
    full, err = _resolve_gallery_media(filepath, jxl_sibling=True)
    root = None if full is None else _allowed_image_base(full)
    # bare startswith is CodeQL's containment barrier (a helper call is not)
    if err == 403 or root is None or not full.startswith(root + os.sep):
        return "Forbidden", 403
    if err == 404:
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
    if os.path.splitext(full)[1].lower() in _PSD_RAW_EXTS \
            and request.args.get('download') != '1':
        rendered = _psd_raw_render(full, max_edge=8192)
        if rendered is None:
            return ('Unable to decode PSD/RAW. Install psd-tools/rawpy '
                    '(requirements-optional.txt) and restart.'), 415
        resp = send_file(rendered, mimetype='image/png', conditional=True)
    elif full.lower().endswith('.jxl') and request.args.get('download') != '1':
        try:
            from core.jxl.routes import browser_png
            compatible = browser_png(full, os.path.join(DATABASE_DIR, 'jxl_display_cache'))
            resp = send_file(compatible, mimetype='image/png', conditional=True)
        except Exception:
            return 'Unable to decode JXL. Install pillow-jxl-plugin and restart.', 415
    else:
        resp = send_file(full, conditional=True,
                         as_attachment=request.args.get('download') == '1',
                         mimetype='image/jxl' if full.lower().endswith('.jxl') else None)
    resp.headers["Cache-Control"] = "private, no-cache"
    # a disguised payload must never be content-sniffed into HTML/JS
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return resp

@app.route("/api/gallery/pixels/<path:filepath>")
def gallery_pixels(filepath):
    # Float16 planar pixels for deep/wide/HDR stills: browsers
    # truncate 16-bit decode to 8 bits inside <img> and tone-map HDR
    # there, so the viewer fetches server-decoded Display-P3 float
    # planes instead. 204 = plain sRGB 8-bit / animated / over cap:
    # the <img> path is correct and pixel-identical there.
    full, err = _resolve_gallery_media(filepath, jxl_sibling=True)
    root = None if full is None else _allowed_image_base(full)
    # bare startswith is CodeQL's containment barrier (a helper call is not)
    if err == 403 or root is None or not full.startswith(root + os.sep):
        return "Forbidden", 403
    if err == 404:
        return "Image was deleted", 404
    if os.path.splitext(full)[1].lower() not in EXTENSIONS_IMAGE:
        return "Forbidden", 403
    try:
        long_edge = int(request.args.get("long_edge") or 0)
    except ValueError:
        return "Bad long_edge", 400
    if long_edge not in (0, VIEWER_DISPLAY_LONG_EDGE):
        return "Bad long_edge", 400
    _open_priority_enter(full)
    try:
        made = make_pixel_buffer(full, long_edge)
    finally:
        _open_priority_exit(full)
    if made is None:
        return "", 204
    cache_path, meta = made
    resp = send_file(cache_path, mimetype="application/octet-stream",
                     conditional=True)
    resp.headers["Cache-Control"] = "private, no-cache"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    resp.headers["X-Rems-Pixel-Format"] = meta["format"]
    resp.headers["X-Rems-Pixel-Width"] = str(meta["width"])
    resp.headers["X-Rems-Pixel-Height"] = str(meta["height"])
    resp.headers["X-Rems-Pixel-Natural-Width"] = str(meta["natural_width"])
    resp.headers["X-Rems-Pixel-Natural-Height"] = str(meta["natural_height"])
    resp.headers["X-Rems-Pixel-Hdr"] = "1" if meta["hdr"] else "0"
    for _key, _hdr in (("mastering_peak_nits", "X-Rems-Pixel-Mastering-Peak"),
                       ("max_cll_nits", "X-Rems-Pixel-Max-Cll"),
                       ("max_fall_nits", "X-Rems-Pixel-Max-Fall")):
        if meta.get(_key):
            resp.headers[_hdr] = str(meta[_key])
    return resp


@app.route("/api/gallery/preview/<path:filepath>")
def gallery_preview(filepath):
    # hover previews never play audio — serve an audio-free remux so WebKitGTK's
    # muted-video teardown doesn't freeze the main thread (multi-second pause()).
    # the remux is generated OFF the request: an inline ffmpeg (up to 120s) froze
    # the first hover after launch — that hover gets an empty reply instead and
    # the warm pool has the copy ready for the next one
    full, err = _resolve_gallery_media(filepath)
    root = None if full is None else _allowed_image_base(full)
    # bare startswith is CodeQL's containment barrier (a helper call is not)
    if err == 403 or root is None or not full.startswith(root + os.sep):
        return "Forbidden", 403
    if err == 404:
        return "Image was deleted", 404
    if os.path.splitext(full)[1].lower() not in EXTENSIONS_VIDEO:
        return "Forbidden", 403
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

# Curated validation messages from edit_ops/adjust_ops/batch_ops that
# are safe to show the client. Route error responses map exception
# text through this allowlist (same pattern as extension_downloader's
# _SAFE_SECURITY_MESSAGES): anything else — a path, upstream detail,
# a decoder message — collapses to the route's generic fallback and
# never reaches the response.
_SAFE_VALIDATION_MESSAGES = {
    "coordinate must be a number": "coordinate must be a number",
    "coordinate must be finite": "coordinate must be finite",
    "crop must be an object": "crop must be an object",
    "color must be #rrggbb": "color must be #rrggbb",
    "each op must be an object": "each op must be an object",
    "freehand needs 2..2000 points": "freehand needs 2..2000 points",
    "freehand point must be [x, y]": "freehand point must be [x, y]",
    "text op needs 1..200 characters": "text op needs 1..200 characters",
    "source could not be decoded": "source could not be decoded",
    "refusing to overwrite the original without explicit confirm":
        "refusing to overwrite the original without explicit confirm",
    "adjust must be an object": "adjust must be an object",
    "adjust.threshold must be a number or null":
        "adjust.threshold must be a number or null",
    "adjustments need a convert action; copy/move keep bytes identical":
        "adjustments need a convert action; copy/move keep bytes identical",
    "destination must be inside the library":
        "destination must be inside the library",
}
_SAFE_VALIDATION_PREFIXES = (
    ("ops must be a list of at most", "too many annotation ops"),
    ("unknown op type:", "unknown annotation op type"),
    ("export format must be one of", "unsupported export format"),
    ("unknown adjust keys:", "unknown adjust keys"),
    ("adjust.", "invalid adjust value"),
    ("unknown profile:", "unknown batch profile"),
    ("action must be one of", "unknown batch action"),
    ("format must be one of", "unknown batch format"),
    ("at most ", "too many sources in one batch"),
)


def _safe_validation_message(exc, fallback):
    text = str(exc)
    if text in _SAFE_VALIDATION_MESSAGES:
        return _SAFE_VALIDATION_MESSAGES[text]
    for prefix, message in _SAFE_VALIDATION_PREFIXES:
        if text.startswith(prefix):
            return message
    return fallback


@app.route("/api/gallery/edit_export", methods=["POST"])
def gallery_edit_export():
    """Crop/annotation flattened export (Lane C T3): save-as copy beside
    the original by default; overwriting the original needs the
    explicit overwrite_original flag from the confirm dialog."""
    data = _json_dict() or {}
    filepath = str(data.get("filepath") or "")
    full, err = _resolve_gallery_media(filepath, jxl_sibling=True)
    root = None if full is None else _allowed_image_base(full)
    if err == 403 or root is None or not full.startswith(root + os.sep):
        return jsonify(error="Forbidden"), 403
    if err == 404:
        return jsonify(error="Image was deleted"), 404
    if os.path.splitext(full)[1].lower() not in EXTENSIONS_IMAGE:
        return jsonify(error="not an image"), 400
    from core import edit_ops
    overwrite = data.get("overwrite_original") is True
    if overwrite:
        dst = full
    else:
        stem = os.path.splitext(full)[0]
        dst = edit_ops.unique_path(stem + "_edited.png")
    opener = None
    if os.path.splitext(full)[1].lower() in (".psd", ".psb") or \
            os.path.splitext(full)[1].lower() in _PSD_RAW_EXTS:
        from core import psd_raw
        opener = lambda path: psd_raw.decode(path)[0]  # noqa: E731
    try:
        saved = edit_ops.export_edit(
            full, dst, crop=data.get("crop"), ops=data.get("ops") or [],
            aspect=data.get("aspect"), adjust=data.get("adjust"),
            overwrite_original=overwrite, opener=opener)
    except PermissionError as e:
        return jsonify(error=_safe_validation_message(
            e, "export refused")), 409
    except FileExistsError:
        return jsonify(error="destination already exists"), 400
    except ValueError as e:
        return jsonify(error=_safe_validation_message(
            e, "invalid edit request")), 400
    except Exception as e:
        print_redacted("Edit export error:", e)
        return jsonify(error="export failed (details in server logs)"), 500
    return jsonify(success=True, saved=os.path.basename(saved),
                   filepath=os.path.relpath(saved, root))

@app.route("/api/gallery/batch", methods=["POST"])
def gallery_batch():
    """Batch convert/copy/move (Lane C T4). Dry-run by default; the
    preview log is the contract — Run re-plans and re-checks
    no-clobber, so nothing is overwritten even if files appeared
    between preview and run. No rename, no resize."""
    data = _json_dict() or {}
    filepaths = data.get("filepaths") or []
    if not isinstance(filepaths, list) or not filepaths:
        return jsonify(error="filepaths required"), 400
    sources = []
    for filepath in filepaths[:2000]:
        full, err = _resolve_gallery_media(str(filepath), jxl_sibling=True)
        root = None if full is None else _allowed_image_base(full)
        if err or root is None or not full.startswith(root + os.sep):
            return jsonify(error="Forbidden"), 403
        if os.path.splitext(full)[1].lower() not in EXTENSIONS_IMAGE:
            return jsonify(error="not an image: " + os.path.basename(full)), 400
        sources.append(full)
    dest_raw = str(data.get("dest_dir") or "batch-out").strip()
    if os.path.isabs(dest_raw):
        dest = os.path.realpath(dest_raw)
    else:
        dest = os.path.realpath(os.path.join(MASTER_FOLDER, dest_raw))
    dest_root = _allowed_image_base(dest + os.sep + ".keep")
    if dest_root is None or not (dest + os.sep).startswith(dest_root + os.sep):
        return jsonify(error="destination must be inside the library"), 403
    from core import batch_ops
    filters = data.get("filters") if isinstance(data.get("filters"), dict) else None
    # batch_ops enforces containment itself; hand it the library roots.
    roots = [os.path.realpath(MASTER_FOLDER)] + _gallery_roots()
    try:
        entries = batch_ops.plan(
            sources, dest, action=str(data.get("action") or "convert"),
            fmt=str(data.get("format") or "jpg"),
            quality=int(data.get("quality") or 90), filters=filters,
            profile=data.get("profile") or None,
            adjust=data.get("adjust"), roots=roots)
    except (ValueError, TypeError) as e:
        return jsonify(error=_safe_validation_message(
            e, "invalid batch request")), 400
    opener = None
    if any(os.path.splitext(src)[1].lower() in _PSD_RAW_EXTS
           for src in sources):
        from core import psd_raw

        def opener(path):
            if os.path.splitext(path)[1].lower() in _PSD_RAW_EXTS:
                return psd_raw.decode(path)[0]
            from PIL import Image as _Image
            with _Image.open(path) as opened:
                opened.load()
                return opened.copy()
    result = batch_ops.execute(entries, dry_run=data.get("dry_run") is not False,
                               opener=opener, roots=roots)
    result["entries"] = [{k: e[k] for k in ("src", "dst", "action", "status", "reason")}
                         for e in entries]
    return jsonify(success=True, **result)


def _resolve_sources(filepaths, limit=2000):
    """Shared gallery-source resolution for the ImageGlass-lane
    routes: (sources, error_response). Same containment contract as
    gallery_batch."""
    sources = []
    for filepath in filepaths[:limit]:
        full, err = _resolve_gallery_media(str(filepath), jxl_sibling=True)
        root = None if full is None else _allowed_image_base(full)
        if err or root is None or not full.startswith(root + os.sep):
            return None, (jsonify(error="Forbidden"), 403)
        if os.path.splitext(full)[1].lower() not in EXTENSIONS_IMAGE:
            return None, (jsonify(
                error="not an image: " + os.path.basename(full)), 400)
        sources.append(full)
    return sources, None


@app.route("/api/gallery/motion_photo", methods=["POST"])
def gallery_motion_photo():
    """Motion/live photo probe + embedded-video extraction
    (ImageGlass LivePhotoDetector, core/motion_photo.py). POST
    {filepath} -> {motion_photo, video_bytes}; POST
    {filepath, extract: true} -> the embedded MP4 itself."""
    data = _json_dict() or {}
    sources, error = _resolve_sources([data.get("filepath") or ""], limit=1)
    if error:
        return error
    from core import motion_photo
    found, offset = motion_photo.detect(sources[0])
    if data.get("extract") is True:
        if not found:
            return jsonify(error="not a motion photo"), 404
        payload = motion_photo.extract_bytes(sources[0], offset)
        if payload is None:
            return jsonify(error="embedded video unreadable"), 415
        from flask import Response
        resp = Response(payload, mimetype="video/mp4")
        resp.headers["Content-Disposition"] = (
            'inline; filename="motion.mp4"')
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp
    return jsonify(success=True, motion_photo=bool(found),
                   video_bytes=int(offset) if found else 0)


@app.route("/api/gallery/print_pdf", methods=["POST"])
def gallery_print_pdf():
    """Print-to-PDF (ImageGlass PrintLayoutEngine, core/print_pdf.py):
    {filepaths, layout:{kind:full|grid|contact|fixed,count,grid,
    size_in}, paper, orientation, margins, captions, fit} -> PDF."""
    data = _json_dict() or {}
    filepaths = data.get("filepaths") or []
    if not isinstance(filepaths, list) or not filepaths:
        return jsonify(error="filepaths required"), 400
    sources, error = _resolve_sources(filepaths, limit=500)
    if error:
        return error
    from core import print_pdf
    layout = data.get("layout") if isinstance(data.get("layout"), dict)         else {"kind": "full"}
    if layout.get("kind") not in ("full", "grid", "contact", "fixed"):
        return jsonify(error="unknown layout kind"), 400
    opener = None
    if any(os.path.splitext(src)[1].lower() in _PSD_RAW_EXTS
           for src in sources):
        from core import psd_raw

        def opener(path):
            if os.path.splitext(path)[1].lower() in _PSD_RAW_EXTS:
                return psd_raw.decode(path)[0]
            from PIL import Image as _Image
            with _Image.open(path) as opened:
                opened.load()
                return opened.copy()
    try:
        payload = print_pdf.render_pdf(
            sources, layout=layout,
            paper=str(data.get("paper") or "a4"),
            orientation=str(data.get("orientation") or "auto"),
            margins=str(data.get("margins") or "normal"),
            captions=data.get("captions") is True,
            fit=str(data.get("fit") or "fit"), opener=opener)
    except Exception as e:
        print_redacted("Print PDF error:", e)
        return jsonify(error="print failed (details in server logs)"), 500
    if not payload:
        return jsonify(error="nothing to print"), 400
    from flask import Response
    resp = Response(payload, mimetype="application/pdf")
    resp.headers["Content-Disposition"] = 'attachment; filename="prints.pdf"'
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@app.route("/api/gallery/lossless", methods=["POST"])
def gallery_lossless():
    """Lossless compression (ImageGlass LosslessCompressionTool,
    core/lossless.py): in-place, only when strictly smaller and
    pixel-identical. {filepaths} -> per-file results + saved bytes.
    Changed files get their caches evicted (external-edit rule)."""
    data = _json_dict() or {}
    filepaths = data.get("filepaths") or []
    if not isinstance(filepaths, list) or not filepaths:
        return jsonify(error="filepaths required"), 400
    sources, error = _resolve_sources(filepaths)
    if error:
        return error
    from core import lossless
    _pre_stats = {}
    for _src in sources:
        try:
            _st = os.stat(_src)
            _pre_stats[_src] = (_st.st_mtime_ns, _st.st_size)
        except OSError:
            pass
    outcome = lossless.compress_many(sources)
    for source, result in zip(sources, outcome["results"]):
        result["filepath"] = os.path.basename(result.pop("path"))
        if result["changed"]:
            _evict_caches(source, stat_info=_pre_stats.get(source))
    return jsonify(success=True, **outcome)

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
            payload = json.loads(request.get_data(as_text=True, encoding="utf-8", errors="replace"))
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
    if state != "0":
        return jsonify(ok=True, lease=None)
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
    full, err = _resolve_gallery_media(filepath, jxl_sibling=True)
    root = None if full is None else _allowed_image_base(full)
    # bare startswith is CodeQL's containment barrier (a helper call is not)
    if err == 403 or root is None or not full.startswith(root + os.sep):
        return "Forbidden", 403
    if err == 404:
        return "Image was deleted", 404
    if os.path.splitext(full)[1].lower() not in (EXTENSIONS_IMAGE | EXTENSIONS_VIDEO):
        return "Forbidden", 403
    if os.path.splitext(full)[1].lower() in _PSD_RAW_EXTS:
        rendered = _psd_raw_render(full, max_edge=VIEWER_DISPLAY_LONG_EDGE)
        if rendered is None:
            return ('Unable to decode PSD/RAW. Install psd-tools/rawpy '
                    '(requirements-optional.txt) and restart.'), 415
        resp = send_file(rendered, mimetype='image/png', conditional=True)
        resp.headers["Cache-Control"] = "private, no-cache"
        resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
        return resp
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
                    return 'Unable to decode JXL. Install pillow-jxl-plugin and restart.', 415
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
                return 'Unable to decode JXL. Install pillow-jxl-plugin and restart.', 415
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
    if _open_priority_waiters <= 0 and not _viewer_leases:
        _foreground_muted.set()
    else:
        _foreground_muted.clear()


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
        if _viewer_leases.get(lease, 0) > time.monotonic():
            _viewer_leases[lease] = time.monotonic() + _VW_LEASE_TTL
            return True
        _viewer_leases.pop(lease, None)  # expired heartbeat must not resurrect
        _refresh_mute_locked()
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


def _display_backlogged(_full):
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
        fut, created = submit_shared_info(
            _display_pool, _display_inflight,
            _display_inflight_lock, full, _make_display_copy)
        # Only the caller that created the job may jump it inline:
        # joiners used to each run their own duplicate decode, and the
        # queued job then decoded a second time after the inline one.
        # Publishing the inline result into the shared Future makes
        # the queued run() a no-op (jobs.run guards finished futures)
        # and hands joiners the same result.
        if (created and fut is not None and _display_backlogged(full)
                and _inline_display_slot.acquire(blocking=False)):
            try:
                result = _make_display_copy(full)
            except Exception:
                pass  # fall through to the queued job / None below
            else:
                try:
                    fut.set_result(result)
                except Exception:
                    pass  # pool worker already running it; same cache
                return result
            finally:
                _inline_display_slot.release()
        return fut.result(timeout=30) if fut is not None else None  # hung decode must not wedge waiters  # registry lock is released before waiting
    except Exception:
        return None
    finally:
        _open_priority_exit(full)


# viewer display decodes are the one place where patience is visible: they get
# half the cores (4 on this machine) so a single open finishes ~2x sooner.
# 2 pool workers × these threads plus the inline slot stays inside the core
# count, and the 1.1GB-per-8K decode ceiling holds (threads expand RSS <30%).
@app.route("/api/thumb_by_name/<filename>")
def thumb_by_name(filename):
    full = _safe_gallery_path(filename)
    root = None if full is None else _allowed_image_base(full)
    # bare startswith is CodeQL's containment barrier (a helper call is not)
    if full is None or root is None or not full.startswith(root + os.sep):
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
        root = _allowed_image_base(full)
        if root is None or not full.startswith(root + os.sep) \
                or not os.path.isfile(full):
            return "Image was deleted", 404
    return redirect_to_thumb(full)


@app.route("/api/gallery/thumb/<path:filepath>")
def gallery_thumb(filepath):
    full, err = _resolve_gallery_media(filepath, jxl_sibling=True)
    root = None if full is None else _allowed_image_base(full)
    # bare startswith is CodeQL's containment barrier (a helper call is not)
    if err == 403 or root is None or not full.startswith(root + os.sep):
        return "Forbidden", 403
    # ponytail: cached thumb still beats a broken icon when the source was
    # deleted outside the app, so the stale fallback runs before isfile
    if err == 404:
        return _serve_stale_thumb(full)
    if os.path.splitext(full)[1].lower() not in (EXTENSIONS_IMAGE | EXTENSIONS_VIDEO):
        return "Forbidden", 403
    if os.path.splitext(full)[1].lower() in _PSD_RAW_EXTS:
        rendered = _psd_raw_render(full, max_edge=512, thumbnail=True)
        if rendered is None:
            return "", 415
        return _send_thumb(rendered, "image/png")
    # Size bucket (?px=, Gwenview ThumbnailGroup): filmstrip cells ask
    # for their render size instead of the gallery-tile size.
    bucket = _thumb_bucket(request.args.get("px"))
    hit = _thumb_want_fast(full, bucket)  # no decode on the serving path
    if hit and os.path.exists(hit[0]):
        return _send_thumb(hit[0], hit[1])
    # never stall behind an open: a miss during a viewer session (or an
    # in-flight image load) answers 503 at once, freeing the browser's few
    # connections — including the ones the display request itself needs.
    # _viewer_mute_active sweeps expired leases first: an abandoned close
    # beacon must mute thumbs for at most the lease TTL, not forever.
    # Filmstrip cells (?strip=1) are exempt: the user explicitly
    # revealed the strip inside the viewer, its bucket is never
    # warmed, and muting it left every cell a broken-image glyph
    # (Hanekawa 2026-12-31). Generation still coalesces per
    # (path, bucket), so the strip cannot flood decodes.
    if (_viewer_mute_active() and full not in _open_priority_files
            and request.args.get("strip") != "1"):
        resp = make_response("", 503)
        resp.headers["Retry-After"] = "2"
        return resp
    try:
        want, mime = _thumb_want(full, bucket)
        # the want-path check covers reruns; a stale flattened JPEG of an alpha
        # source lives on .jpg and is bypassed here by construction
        if want and os.path.exists(want):
            return _send_thumb(want, mime)
        if bucket != THUMB_PX:
            # Non-default buckets are not warmed; generation coalesces
            # on the per-(path,bucket) lock in _cached_thumb.
            path, mime = _cached_thumb(full, bucket)
            return _send_thumb(path, mime)
        # decode is already queued by warm_page_thumbs for this page — wait on
        # that single job instead of decoding the same PNG again on this
        # request thread (a missing entry is impossible in practice, but the
        # fallback submits so a stray request still generates)
        job = _queue_thumb_warm(full)
        if job is not None:
            # bounded wait: a hung decode must not wedge this request
            # thread forever — the except below serves the original
            job.result(timeout=30)
        # generation may have produced a different suffix (.png for alpha)
        # than the pre-hint want — re-derive rather than trust the stale path
        want, mime = _thumb_want(full, bucket)
        if want and os.path.exists(want):
            return _send_thumb(want, mime)
        raise RuntimeError("thumb generation failed")
    except Exception as e:
        if os.path.splitext(full)[1].lower() in EXTENSIONS_VIDEO:
            return "", 415
        print_redacted("Thumb generation error:", e)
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
    data = _json_dict() or {}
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
        if os.path.splitext(full)[1].lower() not in (EXTENSIONS_IMAGE | EXTENSIONS_VIDEO):
            continue
        want = _thumb_want_fast(full)
        if want and os.path.isfile(want[0]):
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
    initial_id_set = {gid for gid in initial_ids if gid is not None}
    # Counts only, chunked in SQL: the rescan used to load every tag
    # string of the whole library into RAM up front, though almost
    # every row only needs "tag-poor or not". Actual tags are fetched
    # lazily for the few rows that repair/merge.
    tag_counts = shared.gallery_tag_counts(initial_ids) if initial_ids else {}
    _fetched_tags = {}

    def _stored(img):
        if img.get("tags") is not None:
            return img["tags"]
        gid = img.get("id") or img.get("filename")
        if gid is None:
            return {}
        if gid not in _fetched_tags:
            _fetched_tags[gid] = shared.gallery_tags_for([gid]).get(gid) or {}
        return _fetched_tags[gid]

    def _stored_count(img):
        if img.get("tags") is not None:
            return shared.count_tags(img["tags"])
        gid = img.get("id") or img.get("filename")
        if gid is None:
            return 0
        if gid in initial_id_set:
            return tag_counts.get(gid, 0)
        return shared.count_tags(_stored(img))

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
    _canon = set(shared.SITE_CANONICAL.values())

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

    def _adopt_orphan(fn, stored, path_key, mtime):
        # A uniquely identifiable prior row whose old file is gone may
        # follow a moved image into another root. Avoid guessing when
        # several same-name rows are present.
        nonlocal count_fixed
        candidates = _orphan_candidates(fn)
        if len(candidates) != 1:
            return False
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
        return True

    def _adopt_jxl_sibling(fn, full, stored, path_key, mtime):
        # JXL auto-conversion changes the suffix in place. Adopt only a
        # stale same-directory/same-stem image row.
        nonlocal count_fixed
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
            count_fixed += 1
            return item
        return None

    def _repair_existing(existing, full, stored, path_key, mtime, folder_site, _canon):
        nonlocal count_fixed, count_checked
        # Decide under the lock, read the file OUTSIDE it, apply under
        # it again: bounded metadata reads for every tag-poor/site-less
        # row used to run while holding _GALLERY_LOCK, stalling every
        # gallery request behind disk I/O for the whole walk.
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
                                            and ex_norm not in _canon):
                    existing["site"] = ""
                    count_fixed += 1
            have_count = _stored_count(existing)
            meta_mtime = existing.get("meta_mtime")
            need_tags = have_count <= 1 and meta_mtime != mtime
            # legacy row whose tags were imported back when folder
            # names counted as sites: its embedded site was read but
            # never written, so the row is invisible under every site
            # filter. One metadata re-read repairs attribution; a file
            # that names no site marks itself attempted (negative
            # meta_mtime) so the rescan doesn't pay for it again until
            # the file changes.
            need_site = (not need_tags and not existing.get("site")
                         and (meta_mtime is None or meta_mtime >= 0
                              or -meta_mtime != mtime))
        if need_tags:
            file_sites, file_tags = _tags_from_file(full)
            with shared._GALLERY_LOCK:
                if existing.get("meta_mtime") != meta_mtime:
                    return  # repaired concurrently; don't clobber it
                existing["meta_mtime"] = mtime
                count_checked += 1
                if shared.count_tags(file_tags) > have_count:
                    existing["tags"] = file_tags
                    if file_sites and existing.get("site") != shared.normalize_site(file_sites[0]):
                        existing["site"] = shared.normalize_site(file_sites[0])
                    count_fixed += 1
        elif need_site:
            file_sites, _ftags = _tags_from_file(full)
            with shared._GALLERY_LOCK:
                if existing.get("site") or existing.get("meta_mtime") != meta_mtime:
                    return
                for site_name in file_sites:
                    norm = shared.normalize_site(site_name)
                    if norm in _canon:
                        existing["site"] = norm
                        count_fixed += 1
                        break
                if not existing.get("site"):
                    existing["meta_mtime"] = -mtime

    def _create_entry(full, fn, stored, path_key, mtime, folder_site, _canon, parts):
        nonlocal count_added
        tag = parts[1] if len(parts) > 2 else ""
        sites, tags = _tags_from_file(full)
        if not shared.count_tags(tags) and tag:
            tags = {"tag": [tag]}
        attributed = shared.normalize_site(sites[0]) if sites else folder_site
        if attributed not in _canon:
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

    def _collapse_duplicates():
        nonlocal count_fixed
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
                    if _stored_count(img) > _stored_count(prev):
                        prev["tags"] = _stored(img)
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
                if _stored_count(img) > _stored_count(prev):
                    prev["tags"] = _stored(img)
                if img.get("favourite"):
                    prev["favourite"] = True
                count_fixed += 1
            gallery["images"] = unique
        return gallery["images"]

    for walk_root, is_master in scan_roots:
        for root, dirs, files in os.walk(walk_root):
            # Internal cache directories (and trash folders left by the
            # brief move-to-trash period) are not gallery content.
            dirs[:] = [d for d in dirs if d not in (".remsdl", "__pycache__", ".trash", ".dedup-trash")]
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

                if existing is None and _adopt_orphan(fn, stored, path_key, mtime):
                    continue

                if existing is None and ext == ".jxl":
                    existing = _adopt_jxl_sibling(fn, full, stored, path_key, mtime)

                if existing is not None:
                    _repair_existing(existing, full, stored, path_key, mtime, folder_site, _canon)
                    continue

                _create_entry(full, fn, stored, path_key, mtime, folder_site, _canon, parts)

    images = _collapse_duplicates()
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
        from core.dedup_store import get_store
        entries = []
        for img in gallery["images"]:
            rel = img.get("filepath") or ""
            if not rel or os.path.splitext(rel)[1].lower() not in EXTENSIONS_IMAGE:
                continue
            full = os.path.join(MASTER_FOLDER, rel)
            if os.path.isfile(full):
                entries.append((full, img.get("site")))
        # the signature jobs decode every unhashed file; building the thumb
        # from that same decode halves the cold-cache work for new files.
        # Passed explicitly: a module-global hook leaked into
        # concurrent downloads' decodes and could be cleared under us.
        n = get_store().add_missing(
            entries, thumb_hook=_dedup_shared_decode_thumb)
        if n:
            print_redacted(f"Backfilled {n} dedup records for unhashed images")
        get_store().backfill_source_hashes()
        return n
    except Exception as e:
        print_redacted("Dedup backfill error:", e)
        return 0

# one scan at a time: a manual rescan racing the deferred startup scan runs
# two unlocked walkers over the same resident list
_rescan_gate = threading.Lock()

def _start_rescan():
    """Run the library rescan on a thread (gate-deduped). Shared by
    the rescan route and the folder watcher."""
    threading.Thread(target=_rescan_worker, daemon=True).start()


def _rescan_worker():
    # os.walk the whole library + dedup hashing takes seconds — a sync
    # request holds the connection the whole time; run it in a thread and
    # announce completion over the existing socket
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
            print_redacted("Dedup sweep error:", e)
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
        print_redacted("Rescan error:", e)
        socketio.emit("gallery_rescan_done", {"success": False})
    finally:
        _rescan_gate.release()
@app.route("/api/gallery/rescan", methods=["POST"])
def rescan_gallery():
    _start_rescan()
    return jsonify({"success": True, "started": True})


_folder_watcher = None


def _start_folder_watch():
    """Live folder watch (ImageGlass PhotoManager_FileWatcher policy,
    core/folder_watch.py): external adds/removes/edits/renames in the
    library invalidate caches and trigger one coalesced rescan
    instead of waiting for a manual rescan. Poll interval via
    REMS_FOLDER_WATCH_SECONDS (default 30; 0 disables)."""
    global _folder_watcher
    try:
        interval = float(os.environ.get("REMS_FOLDER_WATCH_SECONDS", "30"))
    except ValueError:
        interval = 30.0
    if interval <= 0 or _folder_watcher is not None:
        return None
    from core.folder_watch import FolderWatcher

    def _on_events(events, root):
        # An external edit invalidates cached thumbs/display copies
        # (upstream rule); membership changes go through the rescan.
        _old_stats = events.get("stats") or {}
        for rel in events["changed"] + events["removed"] + \
                [old for old, _new in events["renamed"]]:
            try:
                _evict_caches(os.path.join(root, rel),
                              stat_info=_old_stats.get(rel))
            except Exception:
                pass
        print_redacted(
            "Folder watch: "
            f"+{len(events['added'])} -{len(events['removed'])} "
            f"~{len(events['changed'])} renamed {len(events['renamed'])}"
            " — rescanning")
        _start_rescan()

    _folder_watcher = FolderWatcher(
        MASTER_FOLDER, _on_events, interval=interval,
        extensions=EXTENSIONS_IMAGE | EXTENSIONS_VIDEO)
    _folder_watcher.start()
    return _folder_watcher

@app.route("/test/emit_startup_rescan", methods=["POST"])
def _test_emit_startup_rescan():  # pragma: no cover — headless E2E only
    if not os.environ.get("REMS_E2E_SIGNALS"):
        from flask import abort
        abort(404)
    payload = _json_dict() or {}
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
                    "downloaded_at": _history_iso(entry.get("downloaded_at"))
                })
                existing_paths.add(path_key)
                count += 1
        shared.save_gallery(gallery)
    return jsonify({"success": True, "imported": count})

def _wallpaper_refs(config):
    refs = set()
    wallpapers = config.get("wallpapers") if isinstance(config, dict) else None
    if isinstance(wallpapers, dict):
        for modes in wallpapers.values():
            if isinstance(modes, dict):
                refs.update(v for v in modes.values() if isinstance(v, str))
    return refs


def _cleanup_orphan_wallpapers(before_refs, after_refs):
    """Best-effort delete of user_wallpapers files the saved config no
    longer references (replaced uploads used to accumulate forever).
    A file referenced before this save is orphaned now; a never-
    referenced file is only swept once an hour old, so an upload whose
    config save has not happened yet is never deleted under the user."""
    custom_dir = os.path.join(BASE_DIR, "user_wallpapers")
    try:
        names = os.listdir(custom_dir)
    except OSError:
        return
    now = time.time()
    for name in names:
        if name in after_refs:
            continue
        path = os.path.join(custom_dir, name)
        try:
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            if name not in before_refs and now - os.path.getmtime(path) < 3600:
                continue
            os.remove(path)
        except OSError:
            pass


# --- Theme packs & plugin protocol (T2) ---
# Themes are data-only JSON (core/theme_packs.py); plugins are
# trust-by-hash and out-of-process (core/plugins.py). Legacy in-process
# extensions above keep their REMS_ALLOW_LOCAL_EXT gate untouched.

@app.route("/api/themes", methods=["GET"])
def get_themes():
    from core.theme_packs import (public_theme, removed_theme_ids,
                                  resolve_assignment, visible_builtins)
    config = DatabaseManager.load_ui_config()
    resolved, custom = resolve_assignment(config)
    return jsonify({
        "success": True,
        "themes": [public_theme(t) for t in visible_builtins(config)]
                  + [public_theme(t) for t in custom.values()],
        "assignment": {v: t["id"] for v, t in resolved.items()},
        "removed": removed_theme_ids(config),
    })


@app.route("/api/themes/import", methods=["POST"])
def import_theme():
    from core.theme_packs import MAX_CUSTOM_THEMES, MAX_THEME_BYTES, \
        public_theme, validate_theme
    data = _json_dict() or {}
    raw = data.get("theme")
    if raw is not None:
        # The size cap covers the object form too, not just pasted
        # text: a huge {"theme": {...}} body is the same file.
        try:
            size = len(json.dumps(raw).encode("utf-8"))
        except (TypeError, ValueError):
            size = MAX_THEME_BYTES + 1
        if size > MAX_THEME_BYTES:
            return jsonify({"success": False,
                            "error": "theme file too large"}), 413
    if raw is None and isinstance(data.get("text"), str):
        if len(data["text"].encode("utf-8")) > MAX_THEME_BYTES:
            return jsonify({"success": False,
                            "error": "theme file too large"}), 413
        try:
            raw = json.loads(data["text"])
        except ValueError:
            return jsonify({"success": False,
                            "errors": ["not valid JSON"]}), 400
    theme, errors, warnings = validate_theme(raw)
    if errors:
        return jsonify({"success": False, "errors": errors}), 400
    config = DatabaseManager.load_ui_config()
    packs = [p for p in config.get("theme_packs", [])
             if isinstance(p, dict)]
    # Re-importing the same pack (same name + variant) replaces it
    # and keeps its id; a different pack that merely slugifies to
    # the same id gets a suffixed id instead of shadowing it.
    from core.theme_packs import BUILTIN_BY_ID, resolve_assignment, \
        unique_theme_id
    _resolved, existing = resolve_assignment(config)
    replaced = [t for t in existing.values()
                if t["variant"] == theme["variant"]
                and t["name"].strip().lower() == theme["name"].lower()]
    packs = [p for p in packs
             if not (isinstance(p.get("name"), str)
                     and p.get("variant") == theme["variant"]
                     and p["name"].strip().lower()
                     == theme["name"].lower())]
    if len(packs) >= MAX_CUSTOM_THEMES:
        return jsonify({"success": False,
                        "error": "too many custom themes"}), 400
    if replaced:
        theme["id"] = replaced[0]["id"]
    else:
        theme["id"] = unique_theme_id(
            theme["id"], set(BUILTIN_BY_ID) | set(existing))
    packs.append({k: theme[k] for k in
                  ("format", "id", "name", "author", "version", "variant",
                   "description", "colors")})
    DatabaseManager.update_ui_config({"theme_packs": packs})
    return jsonify({"success": True, "theme": public_theme(theme),
                    "warnings": warnings})


@app.route("/api/themes/assign", methods=["POST"])
def assign_theme():
    from core.theme_packs import (BUILTIN_BY_ID, removed_theme_ids,
                                  resolve_assignment)
    data = _json_dict() or {}
    variant, tid = data.get("variant"), data.get("id")
    if variant not in ("dark", "light") or not isinstance(tid, str):
        return jsonify({"success": False, "error": "bad assignment"}), 400
    config = DatabaseManager.load_ui_config()
    _resolved, custom = resolve_assignment(config)
    theme = BUILTIN_BY_ID.get(tid) or custom.get(tid)
    # Any pack may serve either slot: user picks D (dark) / L (light).
    if theme is None or tid in removed_theme_ids(config):
        return jsonify({"success": False,
                        "error": "theme not found"}), 404
    assignment = dict(config.get("theme_assignment") or {})
    assignment[variant] = tid
    DatabaseManager.update_ui_config({"theme_assignment": assignment})
    return jsonify({"success": True, "assignment": assignment})


@app.route("/api/themes/delete", methods=["POST"])
def delete_theme():
    from core.theme_packs import (BUILTIN_BY_ID, removed_theme_ids,
                                  resolve_assignment, validate_theme)
    data = _json_dict() or {}
    tid = data.get("id")
    config = DatabaseManager.load_ui_config()
    if isinstance(tid, str) and tid in BUILTIN_BY_ID:
        # Built-ins hide via the removed list (restorable); an
        # in-use pack's slot falls back to its default look.
        removed = removed_theme_ids(config)
        if tid not in removed:
            removed.append(tid)
        assignment = dict(config.get("theme_assignment") or {})
        for variant, assigned in list(assignment.items()):
            if assigned == tid:
                del assignment[variant]
        DatabaseManager.update_ui_config(
            {"theme_packs_removed": removed,
             "theme_assignment": assignment})
        return jsonify({"success": True, "removed": removed})
    # Delete by resolved (disambiguated) id, removing exactly the
    # one pack it names — slug collisions must not take both.
    _resolved, custom = resolve_assignment(config)
    target = custom.get(tid) if isinstance(tid, str) else None
    stored = [p for p in config.get("theme_packs", [])
              if isinstance(p, dict)]
    drop = None
    if target is not None:
        # Prefer the pack carrying this exact stored id; fall back to
        # field identity for legacy packs stored without one.
        for i, pack in enumerate(stored):
            if pack.get("id") == tid:
                drop = i
                break
        if drop is None:
            for i, pack in enumerate(stored):
                candidate, errors, _w = validate_theme(pack)
                if candidate and not errors and all(
                        candidate[k] == target[k] for k in
                        ("name", "author", "version", "variant",
                         "description", "colors")):
                    drop = i
                    break
    packs = [p for i, p in enumerate(stored) if i != drop]
    removed = drop is not None
    if not removed:
        return jsonify({"success": False, "error": "theme not found"}), 404
    assignment = dict(config.get("theme_assignment") or {})
    for variant, assigned in list(assignment.items()):
        if assigned == tid:
            del assignment[variant]
    DatabaseManager.update_ui_config(
        {"theme_packs": packs, "theme_assignment": assignment})
    return jsonify({"success": True})


@app.route("/api/themes/restore", methods=["POST"])
def restore_themes():
    from core.theme_packs import removed_theme_ids
    data = _json_dict() or {}
    tid = data.get("id")
    config = DatabaseManager.load_ui_config()
    removed = removed_theme_ids(config)
    removed = [r for r in removed if r != tid] \
        if isinstance(tid, str) else []
    DatabaseManager.update_ui_config({"theme_packs_removed": removed})
    return jsonify({"success": True, "removed": removed})


@app.route("/api/themes/export", methods=["GET"])
def export_theme():
    from core.theme_packs import (BUILTIN_BY_ID, removed_theme_ids,
                                  resolve_assignment)
    tid = request.args.get("id", "")
    config = DatabaseManager.load_ui_config()
    _resolved, custom = resolve_assignment(config)
    theme = BUILTIN_BY_ID.get(tid) or custom.get(tid)
    if tid in removed_theme_ids(config):
        theme = None
    if theme is None:
        return jsonify({"success": False, "error": "theme not found"}), 404
    body = json.dumps({k: theme[k] for k in
                       ("format", "id", "name", "author", "version",
                        "variant", "description", "colors")}, indent=2)
    return Response(body, mimetype="application/json", headers={
        "Content-Disposition":
            f'attachment; filename="{theme["id"]}.remtheme.json"'})


def _plugin_manager():
    from core.plugins import get_plugin_manager
    return get_plugin_manager()


@app.route("/api/plugins", methods=["GET"])
def get_plugins():
    from core.plugins import HOST_COMMANDS
    mgr = _plugin_manager()
    return jsonify({"success": True, "plugins": mgr.public_list(),
                    "host_commands": list(HOST_COMMANDS)})


@app.route("/api/plugins/approve", methods=["POST"])
def approve_plugin():
    data = _json_dict() or {}
    pid = data.get("id") if isinstance(data.get("id"), str) else ""
    expected = data.get("hash") if isinstance(data.get("hash"), str) else ""
    if data.get("confirm") is not True:
        return jsonify({"success": False,
                        "error": "approval needs explicit confirmation"}), 400
    result, error = _plugin_manager().approve(pid, expected)
    if error:
        return jsonify({"success": False, "error": error}), 400
    plugin = {k: v for k, v in result["plugin"].items() if k != "folder"}
    # Token is shown exactly once, in this response only.
    return jsonify({"success": True, "plugin": plugin,
                    "token": result["token"]})


@app.route("/api/plugins/revoke", methods=["POST"])
def revoke_plugin():
    data = _json_dict() or {}
    pid = data.get("id") if isinstance(data.get("id"), str) else ""
    return jsonify({"success": _plugin_manager().revoke(pid)})


@app.route("/api/plugins/enable", methods=["POST"])
def enable_plugin():
    data = _json_dict() or {}
    pid = data.get("id") if isinstance(data.get("id"), str) else ""
    ok, error = _plugin_manager().set_enabled(
        pid, data.get("enabled") is True)
    if not ok:
        return jsonify({"success": False, "error": error}), 400
    return jsonify({"success": True})


@app.route("/api/plugins/format_optin", methods=["POST"])
def plugin_format_optin():
    data = _json_dict() or {}
    pid = data.get("id") if isinstance(data.get("id"), str) else ""
    ok, error = _plugin_manager().set_format_optin(
        pid, data.get("format"), data.get("optin") is True)
    if not ok:
        return jsonify({"success": False, "error": error}), 400
    return jsonify({"success": True})


@app.route("/api/plugins/rotate_token", methods=["POST"])
def rotate_plugin_token():
    data = _json_dict() or {}
    pid = data.get("id") if isinstance(data.get("id"), str) else ""
    token, error = _plugin_manager().rotate_token(pid)
    if error:
        return jsonify({"success": False, "error": error}), 400
    return jsonify({"success": True, "token": token})


@app.route("/api/plugins/run", methods=["POST"])
def run_plugin_command():
    data = _json_dict() or {}
    pid = data.get("id") if isinstance(data.get("id"), str) else ""
    result, error = _plugin_manager().run_command_plugin(
        pid, data.get("request"))
    if error:
        return jsonify({"success": False, "error": error}), 400
    return jsonify({"success": True, "result": result})


def _sanitize_published_item(item):
    if not isinstance(item, dict):
        return None
    out = {}
    for key in ("id", "filename", "filepath", "site"):
        value = item.get(key)
        if isinstance(value, (str, int)) and len(str(value)) <= 512:
            out[key] = value
    for key in ("width", "height"):
        value = item.get(key)
        if isinstance(value, int) and not isinstance(value, bool) \
                and 0 <= value <= 1000000:
            out[key] = value
    return out or None


@app.route("/api/plugins/state", methods=["POST"])
def publish_plugin_state():
    """The UI publishes current photo/list/selection for external tools."""
    data = _json_dict() or {}
    current = _sanitize_published_item(data.get("current"))
    items = [i for i in (_sanitize_published_item(x)
                         for x in (data.get("list") or [])[:500]) if i]
    selection = [s for s in (data.get("selection") or [])[:500]
                 if isinstance(s, (str, int)) and len(str(s)) <= 128]
    seq = _plugin_manager().publish_state(current, items, selection)
    return jsonify({"success": True, "seq": seq})


@app.route("/api/plugins/commands/pending", methods=["GET"])
def pending_plugin_commands():
    return jsonify({"success": True,
                    "commands": _plugin_manager().drain_host_commands()})


def _external_plugin():
    return _plugin_manager().authenticate_external(
        request.headers.get("X-Rems-Plugin-Token", ""), request.remote_addr)


@app.route("/api/plugins/external/state", methods=["GET"])
def external_plugin_state():
    plugin = _external_plugin()
    if plugin is None:
        return jsonify({"success": False, "error": "unauthorized"}), 401
    if "read-state" not in plugin["manifest"]["capabilities"]:
        return jsonify({"success": False,
                        "error": "read-state not declared"}), 403
    return jsonify({"success": True,
                    "state": _plugin_manager().external_state()})


@app.route("/api/plugins/external/events", methods=["GET"])
def external_plugin_events():
    plugin = _external_plugin()
    if plugin is None:
        return jsonify({"success": False, "error": "unauthorized"}), 401
    if "read-state" not in plugin["manifest"]["capabilities"]:
        return jsonify({"success": False,
                        "error": "read-state not declared"}), 403
    try:
        since = int(request.args.get("since", "0"))
    except ValueError:
        since = 0
    return jsonify({"success": True,
                    "events": _plugin_manager().external_events(since)})


@app.route("/api/plugins/external/command", methods=["POST"])
def external_plugin_command():
    plugin = _external_plugin()
    if plugin is None:
        return jsonify({"success": False, "error": "unauthorized"}), 401
    data = _json_dict() or {}
    if set(data) - {"command"}:
        return jsonify({"success": False,
                        "error": "host commands take no arguments"}), 400
    seq, error = _plugin_manager().queue_host_command(
        plugin, data.get("command"))
    if error:
        return jsonify({"success": False, "error": error}), 400
    return jsonify({"success": True, "seq": seq})


@app.route("/api/ui_config", methods=["GET", "POST"])
def manage_ui_config():
    if request.method == "POST":
        changes = request.get_json(silent=True)
        error = validate_ui_config_changes(changes)
        if error:
            return jsonify({"error": error}), 400
        filtered = filter_ui_config_changes(changes)
        before_refs = (_wallpaper_refs(DatabaseManager.load_ui_config())
                       if "wallpapers" in filtered else None)
        config = DatabaseManager.update_ui_config(filtered)
        if before_refs is not None:
            _cleanup_orphan_wallpapers(before_refs, _wallpaper_refs(config))
        return jsonify({"success": True})
    return jsonify(DatabaseManager.load_ui_config())



# ==========================================
# === LIBRARY FEATURES (Hydrus/Grabber-inspired) ===
# ==========================================
def _duplicate_filepaths():
    """Filepaths sharing a perceptual hash with another image."""
    try:
        from core.dedup_store import get_store
        rows = get_store()._conn.execute(
            "SELECT phash, filepath FROM image_hashes").fetchall()
    except Exception:
        return ()
    by_hash = {}
    for phash, fp in rows:
        by_hash.setdefault(phash, []).append(fp)
    return tuple(fp for fps in by_hash.values() if len(fps) > 1 for fp in fps)


@app.route("/api/library/relations", methods=["GET", "POST"])
def library_relations():
    if request.method == "POST":
        data = _json_dict() or {}
        if not library_features.set_relation(
                data.get("kind"), data.get("tag"), data.get("values") or []):
            return jsonify({"error": "kind must be siblings|parents"}), 400
    return jsonify(library_features.get_relations())


@app.route("/api/library/source-filter", methods=["POST"])
def library_source_filter():
    data = _json_dict() or {}
    library_features.set_source_filter(
        data.get("source") or "", data.get("whitelist") or [],
        data.get("blacklist") or [])
    return jsonify({"success": True})


@app.route("/api/subscriptions", methods=["GET", "POST"])
def subscriptions():
    """Saved-search subscriptions = tag watchers (schedule + download)."""
    if request.method == "POST":
        w, err = watchers.create(request.get_json(silent=True))
        if err:
            return jsonify({"error": err}), 400
        return jsonify({"subscription": w})
    return jsonify({"subscriptions": watchers.list_watchers()})


@app.route("/api/library/backup", methods=["GET", "POST"])
def library_backup():
    if request.method == "POST":
        data = _json_dict() or {}
        if isinstance(data.get("ui_config"), dict):
            filtered = filter_ui_config_changes(data["ui_config"])
            if filtered:
                DatabaseManager.update_ui_config(filtered)
        rel = data.get("relations") or {}
        for kind in ("siblings", "parents"):
            for tag, vals in (rel.get(kind) or {}).items():
                library_features.set_relation(kind, tag, vals)
        return jsonify({"success": True})
    gallery = shared.load_gallery()
    favs = [i.get("id") for i in gallery.get("images", [])
            if i.get("favourite")]
    return jsonify(library_features.backup_payload(
        DatabaseManager.load_ui_config(), favs, watchers.list_watchers()))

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
    data = _json_dict() or {}
    ids = data.get("ids")
    unread = pixiv_notify.mark_read(ids if isinstance(ids, list) else None)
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
    data = _json_dict() or {}
    source = data.get("source") or ""
    if not source:
        return jsonify({"error": "source required"}), 400
    keys = data.get("keys") or data.get("ids")
    unread = notifications.mark_read(source, keys if isinstance(keys, list) else None)
    return jsonify({"unread": unread,
                    "unread_by_source": notifications.unread_by_source()})


@app.route("/api/notifications/clear", methods=["POST"])
def notifications_clear():
    data = _json_dict() or {}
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
    data = _json_dict() or {}
    return jsonify({"started": watchers.check_now(data.get("source"))})


# ==========================================
# === PER-SITE TAG EXCLUDES ===
# ==========================================
@app.route("/api/tag-excludes", methods=["GET"])
def tag_excludes_list():
    return jsonify({"sites": list(tag_excludes.SITES),
                    "tags": tag_excludes.get(request.args.get("site")),
                    "all": tag_excludes.all_tags()})


@app.route("/api/tag-excludes", methods=["POST"])
def tag_excludes_save():
    data = _json_dict() or {}
    if not isinstance(data.get("tags"), list) or not all(isinstance(t, str) for t in data["tags"]):
        return jsonify({"error": "tags must be a list of strings"}), 400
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


def _notif_thumb(target_url, source):
    """Fetch a hotlink-protected thumbnail server-side (shared by sources)."""
    from urllib.parse import urlsplit, urlunsplit
    referer, suffixes = _THUMB_SOURCES[source]
    try:
        parsed = urlsplit(target_url)
        thumb_host = parsed.hostname or ""
        if (parsed.scheme != "https" or parsed.username or parsed.password
                or parsed.port not in (None, 443)
                or not any(thumb_host == s or thumb_host.endswith("." + s) for s in suffixes)):
            return jsonify({"error": "bad thumbnail URL"}), 400
        # Rebuild the request URL from validated parts only: https scheme,
        # the allowlisted host, and the original path/query — userinfo,
        # fragment and any ambient authority never reach the fetch.
        safe_url = urlunsplit(("https", thumb_host, parsed.path, parsed.query, ""))
    except ValueError:
        return jsonify({"error": "bad thumbnail URL"}), 400
    with _NOTIF_THUMB_LOCK:
        cached = _NOTIF_THUMB_CACHE.get(safe_url)
    if cached:
        return Response(cached[0], mimetype=cached[1])
    try:
        # Proxy resolves remotely — local DNS answers (incl. fake-IP
        # ranges) must not gate the fetch (mirrors the download path).
        if not settings.get("use_proxy"):
            shared.validate_public_url(safe_url)
        # Never follow a provider redirect to an arbitrary local/network service.
        # codeql[py/full-ssrf] safe_url rebuilt above from allowlisted host,
        # https-only, no credentials/nonstandard port; redirects not followed
        # curl_cffi impersonation: donmai's CDN sits behind a Cloudflare JS
        # challenge that plain requests can never pass (403 HTML), while
        # downloads already work via browser-impersonating stacks.
        from curl_cffi import requests as curl_requests
        _purl = str(settings.get("proxy_url") or "")
        _proxy = _purl if settings.get("use_proxy") and _purl else None
        r = curl_requests.get(safe_url, timeout=15, impersonate="chrome",
                          headers={"Referer": referer}, stream=True, allow_redirects=False,
                          proxy=_proxy, verify=settings.get("verify_tls", True))
        try:
            if r.status_code != 200:
                raise ValueError("Unexpected thumbnail response")
            ctype = (r.headers.get("Content-Type") or "").lower().split(";")[0]
            if ctype not in ("image/jpeg", "image/png", "image/gif", "image/webp", "image/avif"):
                raise ValueError("Unexpected thumbnail type")
            payload = bytearray()
            for chunk in r.iter_content(65536):
                payload.extend(chunk)
                if len(payload) > 1024 * 1024:
                    raise ValueError("Thumbnail too large")
        finally:
            r.close()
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
    try:
        jxl_service.close()
    except Exception:
        pass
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


_CONNECTED_SIDS = set()
_CONNECTED_LOCK = threading.Lock()
_shutdown_claimed = False
# sid -> AccessGuard session key (hash) it authenticated under, or None
# for bearer-authenticated sockets. A new login rotates sessions and
# logout revokes one; the guard notifies us so established sockets of
# a dead session are disconnected instead of living on past revocation
# (the WSGI guard only gates new HTTP requests).
_SID_SESSION_KEYS = {}
# sids we disconnected for revocation: their disconnect must not arm
# the desktop no-tabs shutdown — the owner just logged in elsewhere,
# the app must not kill itself 3s later
_REVOKED_SIDS = set()


def _request_sid():
    try:
        return request.sid
    except Exception:
        return None  # direct call outside a socket context (tests)


def _disconnect_revoked_sockets(revoked_keys):
    with _CONNECTED_LOCK:
        doomed = [sid for sid, key in _SID_SESSION_KEYS.items()
                  if key is not None and key in revoked_keys]
        for sid in doomed:
            _REVOKED_SIDS.add(sid)
            _SID_SESSION_KEYS.pop(sid, None)
            _CONNECTED_SIDS.discard(sid)
    for sid in doomed:
        try:
            socketio.server.disconnect(sid)
        except Exception:
            pass


access_guard.add_revocation_listener(_disconnect_revoked_sockets)


@socketio.on("connect")
def handle_connect():
    global shutdown_timer
    cookie = None
    try:
        cookie = request.cookies.get(access_guard.cookie_name)
    except Exception:
        pass
    # Validate + register atomically against revocation: the
    # revocation listener takes _CONNECTED_LOCK to find doomed
    # sids, so holding it across session_valid() means a revoke
    # either lands first (validation fails) or waits and then
    # finds this sid registered and disconnects it. Validating
    # before the lock left a window where the revoker scanned
    # an empty registry and the dead session connected anyway.
    with _CONNECTED_LOCK:
        if cookie and not access_guard.session_valid(cookie):
            # session rotated/revoked between handshake auth and connect;
            # a valid bearer header still authenticates the socket
            _auth = ""
            try:
                _auth = request.headers.get("Authorization", "")
            except Exception:
                pass
            if not (_auth.startswith("Bearer ")
                    and access_guard.token_valid(_auth[7:])):
                return False
            cookie = None
        sid = _request_sid()
        _CONNECTED_SIDS.add(sid)
        _SID_SESSION_KEYS[sid] = access_guard.session_key(cookie)
        if shutdown_timer:
            shutdown_timer.cancel()
            shutdown_timer = None
    print_redacted("Browser Tab Connected!")
    _emit_queue_state()

@socketio.on("disconnect")
def handle_disconnect():
    global shutdown_timer
    sid = _request_sid()
    with _CONNECTED_LOCK:
        _CONNECTED_SIDS.discard(sid)
        _SID_SESSION_KEYS.pop(sid, None)
        was_revoked = sid in _REVOKED_SIDS
        _REVOKED_SIDS.discard(sid)
        if _CONNECTED_SIDS:
            return  # other tabs still open — one closed tab kills nothing
    if was_revoked:
        # we dropped this socket because its session was rotated/
        # revoked (owner logged in elsewhere or logged out) — that is
        # not "the user closed the app", so no shutdown timer
        return
    if is_headless_mode() or _BROWSER_FALLBACK:
        # Headless, server, or Docker instances must stay running across tab
        # disconnects — and browser-fallback mode may be accessed remotely,
        # where one closed tab must not kill the server for everyone
        return
    print_redacted("Browser Tab Closed! Shutting down in 3 seconds if not reconnected...")

    def shutdown_server():
        global _shutdown_claimed
        with _CONNECTED_LOCK:
            if _CONNECTED_SIDS or _shutdown_claimed:
                return  # a tab reconnected after the timer was armed
            _shutdown_claimed = True  # claim before closing: a tab joining
            # during _close_stores must not cancel a kill already firing
        print_redacted(">>> No active tabs. Killing Rems Dl Server... <<<")
        _close_stores()
        os._exit(0)

    # cancel the previous timer under the same lock connect() uses:
    # without this a quick reconnect+disconnect leaves two timers, and
    # the stale one kills a live tab
    with _CONNECTED_LOCK:
        if _CONNECTED_SIDS:
            return
        if shutdown_timer:
            shutdown_timer.cancel()
        shutdown_timer = threading.Timer(3.0, shutdown_server)
        shutdown_timer.start()

def _flush_before_sigterm(signum, _frame):
    # SIGTERM (systemctl stop, kill): flush history/learned tags and close
    # the SQLite stores so their WALs are checkpointed.
    try:
        _close_stores()
    finally:
        os._exit(128 + signum)  # never swallow SIGTERM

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
_MAX_QUEUE_PER_SITE = 1000  # junk-flood bound; real queues stay far under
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
    # total: a malformed job must never crash queue emission — one poisoned
    # entry used to break every later connect/queue op until restart
    tag = job.get("tag") or job.get("category") or ""
    return {"site": job.get("worker") if isinstance(job.get("worker"), str) else "?",
            "tag": tag.strip() if isinstance(tag, str) and tag.strip() else "?"}


def _normalize_job(data):
    """Socket-boundary type guard; False = drop the job entirely.

    queue_add/start_worker append before _queue_entry runs, so a non-str
    worker/tag/category used to poison the queue (crash on append, then
    crash again on every _emit_queue_state). Workers downstream also
    .strip() tag and treat net_config as a dict."""
    if not isinstance(data.get("worker"), str) or not data["worker"]:
        return False
    # unknown worker: reject at the boundary instead of queueing a job
    # dispatch silently drops (and that blocks the site's queue slot)
    from workers.contract import get_spec
    spec = get_spec(data["worker"])
    if spec is None:
        return False
    if "limit" in data:
        # negative/junk -> worker default, never 0 (= unlimited); a
        # valid limit keeps the client's exact form (queue snapshots)
        clamped = shared.clamp_limit(data["limit"], spec.default_limit)
        try:
            valid = int(str(data["limit"]).strip()) == clamped
        except (ValueError, TypeError):
            valid = False
        if not valid:
            data["limit"] = clamped
    for key in ("tag", "category", "user_id", "rating", "method",
                "sort_type", "sort_order", "format"):
        if key in data and not isinstance(data[key], str):
            return False
    if "net_config" in data and not isinstance(data["net_config"], dict):
        data["net_config"] = {}
    if isinstance(data.get("net_config"), dict):
        shared.clamp_net_config(data["net_config"])
    if "exclusions" in data:
        exc = data["exclusions"]
        data["exclusions"] = [e for e in exc if isinstance(e, str)] \
            if isinstance(exc, list) else []
    return True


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
    job.pop("_finished", None)  # a held job resuming is unfinished again
    threading.Thread(target=_run_job, args=(job,), daemon=True).start()

def _run_job(job):
    site = job.get("worker")
    try:
        _dispatch_worker(job)
    except Exception as e:
        print_redacted(f"Worker error ({job.get('worker')}): {e}", flush=True)
    finally:
        job["_finished"] = True  # bump during teardown must not requeue a done job
        # heal old images: this run may have fetched categories the earlier
        # download-time lookup failed (or the v1 cap skipped) — re-sort their tags
        try:
            g, h = shared.recategorize_all()
            if g or h:
                print_redacted(f"Tag recategorize: {g} gallery, {h} history entries fixed", flush=True)
        except Exception as e:
            print_redacted(f"Tag recategorize failed: {e}", flush=True)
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
    if not isinstance(net_config, dict):
        net_config = {}
    _tag = data.get("tag", data.get("category", ""))
    tag = _tag.strip() if isinstance(_tag, str) else ""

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
            print_redacted("History Save Error:", e)

    # permanent per-site excludes ride along as '-' tokens, after the user's
    # query was recorded in history/learned tags
    if tag and worker in tag_excludes.SITES:
        if worker in ("anime_dl", "eshuushuu"):
            # copy: dispatch must not mutate the held job dict, or each
            # hold/resume cycle appends the permanent excludes again
            data = {**data, "exclusions": list(data.get("exclusions") or [])
                    + tag_excludes.get(worker)}
        else:
            data["tag"] = tag_excludes.apply(worker, tag)

    # Unified worker contract (workers/contract.py): one registry
    # declares each site's entry point and job fields; dispatch only
    # injects env credentials, then the adapter builds the call.
    from workers.contract import build_call_args, get_spec
    spec = get_spec(worker)
    if spec is None:
        return
    if worker == "zero":
        net_config["zerochan_login"] = os.getenv("ZEROCHAN_LOGIN") or os.getenv("ZEROCHAN_USERNAME", "")
        net_config["zerochan_password"] = os.getenv("ZEROCHAN_PASSWORD", "")
    elif worker == "pixiv":
        net_config["pixiv_refresh_token"] = os.getenv("PIXIV_REFRESH_TOKEN", "")
    elif worker == "x":
        net_config["x_cookies"] = os.getenv("X_COOKIES", "")
        net_config["x_username"] = os.getenv("X_USERNAME", "")
    try:
        module = __import__(f"workers.{spec.module}", fromlist=[spec.entry])
        entry = getattr(module, spec.entry)
    except ImportError:
        if worker != "nekosia":
            raise
        # the job slot was already taken — dying silently here hands an
        # occupied slot to the queue with zero user feedback
        shared.log_msg("nekosia", "worker module missing — install it to use this source")
        shared.socketio_emit("worker_finished", shared.finish_report("nekosia", 0, 0, 0, False, lambda *_: None))
        return
    amount = shared.clamp_limit(data.get("limit", spec.default_limit),
                                spec.default_limit)
    entry(*build_call_args(spec, data, amount, net_config))

@socketio.on("get_queue")
def handle_get_queue():
    # ponytail: the connect-time emit can race the client's handler
    # registration on page load — pull again once listeners exist
    _emit_queue_state()

def _socket_dict(data):
    return data if isinstance(data, dict) else {}


@socketio.on("start_worker")
def handle_start_worker(data):
    # return value = Socket.IO ack: the client clears staged tags only on
    # {"success": True}, so a rejected/offline START never loses the form
    data = _socket_dict(data)
    if not _normalize_job(data):
        return {"success": False, "error": "invalid job"}
    had_payload = any(data.get(k) for k in ("tag", "category", "user_id"))
    if had_payload and not _drop_excluded_tags(data) and not data.get("settings_only"):
        return {"success": False, "error": "nothing to run"}
    if not had_payload:
        _drop_excluded_tags(data)
    site = data.get("worker")
    has_payload = any(data.get(k) for k in ("tag", "category", "user_id"))
    # settings_only: client's START with a waiting queue carries only the
    # form's settings — stamp them, kick the head, append nothing
    settings_only = bool(data.get("settings_only"))
    accepted = False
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
                    if len(q) >= _MAX_QUEUE_PER_SITE:
                        return {"success": False, "error": "queue full"}
                    q.append(data)
                    entry = _queue_entry(data)
                    # count only jobs that stay behind — this one starts now
                    shared.log_msg(
                        entry["site"],
                        f">>> Enqueued {entry['tag']} <<<" if len(q) == 1
                        else f">>> Enqueued {entry['tag']} ({len(q) - 1} waiting) <<<")
                job = q.pop(0)
                ACTIVE_JOBS[site] = job
                accepted = True
                _start_job_thread(job)
            elif has_payload and not settings_only:
                # settings_only never starts its own payload: the client's
                # queuedCounts was stale (queue drained since its last
                # dl_queue), and it sent this with clearTags off — running
                # it would leave the staged tags to be re-run as a dupe
                entry = _queue_entry(data)
                shared.log_msg(entry["site"], f">>> Enqueued {entry['tag']} <<<")
                ACTIVE_JOBS[site] = data
                accepted = True
                _start_job_thread(data)
        elif settings_only:
            # already running: settings were stamped onto any waiting jobs
            # above — that is what this START asked for
            accepted = True
        elif has_payload:
            q = DOWNLOAD_QUEUES.setdefault(site, [])
            if len(q) >= _MAX_QUEUE_PER_SITE:
                return {"success": False, "error": "queue full"}
            q.append(data)
            entry = _queue_entry(data)
            shared.log_msg(entry["site"], f">>> Enqueued {entry['tag']} ({len(q)} waiting) <<<")
            accepted = True
    _emit_queue_state()
    return {"success": accepted} if accepted else {"success": False, "error": "nothing to run"}


@socketio.on("queue_add")
def handle_queue_add(data):
    # ack contract as start_worker: staged tags clear only on success
    data = _socket_dict(data)
    if not _normalize_job(data):
        return {"success": False, "error": "invalid job"}
    site = data.get("worker")
    if not site or not any(data.get(k) for k in ("tag", "category", "user_id")):
        return {"success": False, "error": "nothing to queue"}
    if not _drop_excluded_tags(data):
        return {"success": False, "error": "nothing to queue"}
    with QUEUE_LOCK:
        q = DOWNLOAD_QUEUES.setdefault(site, [])
        if len(q) >= _MAX_QUEUE_PER_SITE:
            return {"success": False, "error": "queue full"}
        q.append(data)
        entry = _queue_entry(data)
        # nothing running: this job is the queue, not a waiter — a count of
        # itself reads as "1 waiting" beside its own download
        if ACTIVE_JOBS.get(site) is not None:
            shared.log_msg(entry["site"], f">>> Enqueued {entry['tag']} ({len(q)} waiting) <<<")
        else:
            shared.log_msg(entry["site"], f">>> Enqueued {entry['tag']} <<<")
    _emit_queue_state()
    return {"success": True}

@socketio.on("stop_worker")
def handle_stop_worker(data):
    data = _socket_dict(data)
    name = data.get("worker")
    if not isinstance(name, str) or not name:
        return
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
    data = _socket_dict(data)
    if not isinstance(data.get("site"), str):
        return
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
    data = _socket_dict(data)
    if not isinstance(data.get("site"), str):
        return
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
    data = _socket_dict(data)
    if not isinstance(data.get("site"), str):
        return
    # double-click / drop-on-running: hold this site's running job (back to
    # the front of its queue), start the picked one immediately
    site = data.get("site")
    promoted = None
    with QUEUE_LOCK:
        q = DOWNLOAD_QUEUES.get(site) or []
        idx = _safe_int(data.get("index"), -1)
        if 0 <= idx < len(q):
            target = q.pop(idx)
            # same dict enqueued twice would run the job twice
            q[:] = [j for j in q if j is not target]
            held = ACTIVE_JOBS.get(site)
            if held is target:
                q.insert(idx, target)  # bumping the held job itself: no-op
            elif held is not None and not held.get("_finished") \
                    and not any(j is held for j in q):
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
            elif held is not None:
                # held already queued (earlier bump) or already finished:
                # target goes front, held is never duplicated/re-run; the
                # running thread's exit handoff starts target
                q.insert(0, target)
            else:
                ACTIVE_JOBS[site] = target
                promoted = target
    if promoted is not None:
        entry = _queue_entry(promoted)
        shared.log_msg(entry["site"], f">>> Initializing queued job: {entry['tag']} <<<")
        _start_job_thread(promoted)
    _emit_queue_state()

_heal_lock = threading.Lock()
_heal_state = {"running": False, "pending": False}


def _heal_bare_gallery_tags():
    # Single runner with a pending-rerun flag. Every rescan used to
    # re-run the whole preparation (mutating resident entries via
    # clear_stale_md5_misses) and spawn a thread whose refetch then
    # bounced off md5_refetch's single-flight lock — so bare entries
    # found by a rescan during a heal were never healed until some
    # later rescan happened to run. Now a call during a heal just
    # marks pending and the runner re-prepares once it finishes.
    with _heal_lock:
        if _heal_state["running"]:
            _heal_state["pending"] = True
            return
        _heal_state["running"] = True
    try:
        threading.Thread(target=_heal_loop, daemon=True).start()
    except BaseException:
        with _heal_lock:
            _heal_state["running"] = False
            _heal_state["pending"] = False
        raise


def _heal_loop():
    while True:
        try:
            _heal_bare_gallery_tags_once()
        except Exception as e:
            print_redacted("md5 tag recovery error:", e)
        with _heal_lock:
            if _heal_state["pending"]:
                _heal_state["pending"] = False
                continue
            _heal_state["running"] = False
            return


def _heal_bare_gallery_tags_once():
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
    print_redacted(f"Recovering tags for {len(todo)} gallery images that only know their folder "
          f"({len(bare)} bare: {no_api} no md5 API, {checked} checked absent)")

    stats = md5_refetch.refetch_gallery_bare(entries=todo, progress=print)
    if stats.get("refetched"):
        _invalidate_fp_cache()
    print_redacted(f"Recovered tags for {stats.get('refetched', 0)} images "
          f"(not found: {stats.get('not_found', 0)}, "
          f"unsupported site: {stats.get('unsupported', 0)}, "
          f"failed: {stats.get('failed', 0)})")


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
                and not os.path.isdir(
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
            print_redacted(f"Rescanned {count} new images into gallery")

        # the rebind + save must not interleave with add_to_gallery's insert
        # or the download's row gets pruned with it
        with shared._GALLERY_LOCK:
            removed_names = _prune_dead_gallery_entries(gallery)
            if removed_names:
                print_redacted(f"Pruned {len(removed_names)} dead gallery entries")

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
            print_redacted(f"Retained {swept} dedup records for moved/deleted images")
    except Exception as e:
        print_redacted(f"Dedup sweep error: {e}")

    # the startup scan can GROW the library (files dropped in manually) —
    # tell the frontend so a page jump made against the pre-scan count can
    # retry its (client-kept) target page. Marked startup: silent refresh.
    try:
        socketio.emit("gallery_rescan_done", {
            "success": True, "startup": True, "added": count,
            "removed_entries": len(removed_names), "removed_records": 0})
    except Exception as e:
        print_redacted("startup rescan emit failed:", e)

    _hash_missing_dedup(gallery)
    _heal_bare_gallery_tags()
def _persist_generated_access_token():
    """Save an auto-generated token without exposing its value in logs."""
    if not getattr(access_guard, "token_generated", False):
        return None
    os.makedirs(DATABASE_DIR, exist_ok=True)
    access_token_path = os.path.join(DATABASE_DIR, "rems_access_token")
    # Windows has no O_NOFOLLOW: drop a planted symlink first (target
    # never touched) or the token would be written through it.
    if os.path.islink(access_token_path):
        os.unlink(access_token_path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(access_token_path, flags, 0o600)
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
        os.chmod(access_token_path, 0o600)
    except OSError:
        pass
    return access_token_path


def _acquire_instance_lock(lock_path):
    """Hold the one-instance lock for this process's lifetime.

    Returns the open lock file (keep the reference), or None on an OS with
    neither fcntl nor msvcrt. Raises BlockingIOError when another copy of
    the app already holds it. The OS releases the lock when the process
    dies or the file is closed, so no stale-lock cleanup is needed.
    """
    parent = os.path.dirname(os.path.abspath(lock_path))
    os.makedirs(parent, exist_ok=True)
    lock_file = open(lock_path, "a+", encoding="utf-8")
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
        except OSError as exc:
            lock_file.close()
            raise BlockingIOError("instance lock held") from exc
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
    except BlockingIOError as exc:
        # Terminal=false desktop launches hide the print — surface via
        # notification when possible, otherwise it's "nothing happened"
        print_redacted("Rems Dl is already running — refusing to start a second "
              "instance (close the other window first)", flush=True)
        try:
            subprocess.run(
                ["notify-send", "Rems Dl",
                 "Already running — a second instance is refusing to start"],
                timeout=5, check=False)
        except Exception:
            pass
        raise SystemExit(1) from exc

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
                    print_redacted(f"Preview cache: removed {pruned} stale remuxes", flush=True)
            except Exception as e:
                print_redacted(f"Preview cache prune failed: {e}", flush=True)
            _cleanup_legacy_thumbs()
            try:
                pruned = _prune_generated_caches(force=True)
                if pruned:
                    print_redacted(f"Image caches: removed {pruned} stale display/thumb files", flush=True)
            except Exception as e:
                print_redacted(f"Image cache prune failed: {e}", flush=True)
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
                newest = sort_gallery_images(
                    list(shared.load_gallery().get("images", [])),
                    "newest", _image_timestamp)
                warm_page_thumbs(newest[:16])
            except Exception:
                pass

        threading.Thread(target=_warm_caches, args=(_rescan_thread,), daemon=True).start()
        try:
            _start_folder_watch()
        except Exception as e:
            print_redacted(f"Folder watch failed to start: {e}", flush=True)
        pixiv_notify.start_watcher(
            get_config=lambda: {
                "use_proxy": settings.get("use_proxy"),
                "proxy_url": settings.get("proxy_url"),
                "verify_tls": settings.get("verify_tls", True),
                "refresh_token": (settings.load_api_settings().get("pixiv_refresh_token")
                                  or os.getenv("PIXIV_REFRESH_TOKEN", "")),
            },
            emit_fn=_emit_notifications,
            log_fn=lambda msg: log_msg("pixiv", msg),
        )
        watchers.start_scheduler(
            emit_fn=_emit_notifications,
            log_fn=lambda msg: log_msg("watcher", msg),
        )

    is_headless = is_headless_mode()

    try:
        port = int(os.environ.get("PORT", 0))
        if not 0 <= port <= 65535:
            port = 0  # out-of-range PORT must not brick startup
    except (TypeError, ValueError):
        port = 0  # malformed PORT must not brick startup
    host = os.environ.get("REMS_HOST", "127.0.0.1") if is_headless else "127.0.0.1"
    if host not in ("localhost", "127.0.0.1", "::1") and (not os.environ.get("REMS_ACCESS_TOKEN") or not os.environ.get("REMS_ALLOWED_HOSTS")):
        raise SystemExit("Network mode requires REMS_ACCESS_TOKEN (32+ characters) and REMS_ALLOWED_HOSTS.")
    # Bind and HOLD the listening socket before any token URL exists:
    # the old pick-release-rebind left a window where a local process
    # could squat the port and receive the launch token. If the port
    # is taken we exit here — the token URL is never opened anywhere.
    bind_host = "127.0.0.1" if host == "localhost" else host
    try:
        _listen_sock = _bind_listen_socket(bind_host, port)
    except OSError as _bind_err:
        raise SystemExit(
            f"Cannot bind {bind_host}:{port} ({_bind_err}). "
            "Another program is using that port; refusing to start "
            "rather than open the access-token URL at it.")
    port = int(_listen_sock.getsockname()[1])
    url_host = "localhost" if host == "0.0.0.0" else "[::1]" if host in ("::", "::1") else host
    url = f"http://{url_host}:{port}"

    launch_url = access_guard.launch_url(url)

    if is_headless:
        token_path = _persist_generated_access_token()
        if token_path:
            print_redacted(f"Generated access token saved to {token_path} (permissions 0600).", flush=True)
        else:
            print_redacted("Using configured REMS_ACCESS_TOKEN (value is not logged).", flush=True)
        _start_background()
        print_redacted(f"Starting Rems Dl in headless/server mode on {url} ...")
        if host == "0.0.0.0":
            # the operator needs the LAN address to actually connect remotely
            print_redacted(f"Listening on all interfaces — reachable as http://<server-ip>:{port}", flush=True)
        _serve_held(bind_host, port, _listen_sock)
        sys.exit(0)

    try:
        import webview as _pywebview
    except ImportError:
        _BROWSER_FALLBACK = True
        print_redacted("NOTE: pywebview is not installed or GUI libraries are missing.")
        print_redacted(f"Starting Rems Dl in web browser mode on {url} ...")
        token_path = _persist_generated_access_token()
        if token_path:
            print_redacted(f"Generated access token saved to {token_path} (permissions 0600).", flush=True)
        else:
            print_redacted("Using configured REMS_ACCESS_TOKEN (value is not logged).", flush=True)
        _start_background()
        threading.Timer(1.0, lambda: webbrowser.open(launch_url)).start()
        _serve_held(bind_host, port, _listen_sock)
        sys.exit(0)

    print_redacted(f"Starting Rems Dl desktop app ({url} on internal loopback) ...")

    def start_server():
        _serve_held(bind_host, port, _listen_sock)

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
        print_redacted(f"Desktop window could not be opened ({e}). Falling back to browser...")
        _BROWSER_FALLBACK = True
        _start_background()
        webbrowser.open(launch_url)
        try:
            server_thread.join()
        except KeyboardInterrupt:
            _shutdown_now()
