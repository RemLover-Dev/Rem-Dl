"""Authenticated JXL tools and browser-compatible comparison/gallery images."""
import hashlib
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

from flask import jsonify, request, send_file

from core import media_sandbox
from core.jxl.service import JxlService

_view_lock = threading.Lock()
# path -> in-flight response count. browser_png(leased=True) takes a
# lease before releasing _view_lock and the route releases it when
# the response closes, so a later comparison's cache prune cannot
# unlink a PNG that is still being served.
_png_leases = {}


def _release_png_lease(path):
    with _view_lock:
        count = _png_leases.get(str(path), 0) - 1
        if count > 0:
            _png_leases[str(path)] = count
        else:
            _png_leases.pop(str(path), None)
_log = logging.getLogger("RemsDl.Jxl")

# Curated user-facing messages raised by JxlService.start()'s synchronous
# validation (core/jxl/service.py), mapped to themselves: the response
# value always comes from this literal dict, never from the exception
# object, so unlisted errors (e.g. OSError paths) become the generic
# fallback and are only logged server-side.
_KNOWN_JXL_ERRORS = {
    'Choose an image or folder first': 'Choose an image or folder first',
    'Choose a path in the gallery, or use the desktop picker to select another '
        'location': 'Choose a path in the gallery, or use the desktop picker to select another location',
    'A JPEG XL job is already running': 'A JPEG XL job is already running',
    'JPEG XL codec is missing. Install pillow-jxl-plugin in the environment running Rems-Dl, then '
        'restart.': 'JPEG XL codec is missing. Install pillow-jxl-plugin in the environment running Rems-Dl, then restart.',
    'Unknown conversion mode': 'Unknown conversion mode',
    'Quality must be 1–99 and effort 1–9': 'Quality must be 1–99 and effort 1–9',
    'Subfolder selection must be true or false': 'Subfolder selection must be true or false',
    'Choose a regular image file or folder': 'Choose a regular image file or folder',
}


def _jxl_error_message(exc, fallback):
    msg = _KNOWN_JXL_ERRORS.get(str(exc))
    if msg is None:
        _log.warning("JXL start failed: %r", exc)
        return fallback
    return msg


def _prune_browser_png_cache(cache, keep):
    """Bound optional disk copies. A large original pair is allowed, but old
    comparisons are discarded. No image is regenerated in an idle loop."""
    def _stat(p):
        try:
            st = p.stat()
            return st.st_mtime, st.st_size
        except OSError:
            return 0, 0
    files = sorted(cache.glob('*.png'), key=lambda p: _stat(p)[0], reverse=True)
    total = 0
    for index, p in enumerate(files):
        total += _stat(p)[1]
        if p != keep and not _png_leases.get(str(p)) and \
                (index >= 3 and (index >= 12 or total > 256 * 1024 * 1024)):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass  # still open elsewhere (Windows): prune next time


def browser_png(path, cache, difference_with=None, leased=False):
    """One decode at a time, on-demand; persist normalized pixels for old WebViews."""
    source = Path(path)
    identity = []
    for p in (source, Path(difference_with) if difference_with else None):
        if p is not None:
            st = p.stat()
            identity.append(f'{p.resolve()}:{st.st_mtime_ns}:{st.st_size}')
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / (hashlib.sha256('|'.join(identity).encode()).hexdigest() + '.png')
    with _view_lock:
        if target.exists():
            if leased:
                _png_leases[str(target)] = _png_leases.get(str(target), 0) + 1
            return target
        from core.jxl.resources import estimate_memory, memory_budget
        budget = memory_budget()
        cost = estimate_memory(source, 'display', budget)
        if difference_with:
            cost += estimate_memory(difference_with, 'display', budget)
        if cost > budget:
            raise ValueError('Comparison exceeds the current available-memory budget; converted image is unchanged')
        if not difference_with:
            # Isolated decode: an ffmpeg child converts the untrusted file,
            # so a hostile JXL/PNG crashes a disposable process, not this
            # server. (Wide-gamut ICC sources keep raw pixels on this path;
            # normalize() below would convert — booru downloads are
            # overwhelmingly sRGB.) Any failure falls through to PIL.
            # ffmpeg infers the muxer from the suffix: '.tmp' can never
            # succeed, '.tmp.png' can
            temporary = target.with_suffix('.tmp.png')
            try:
                proc = media_sandbox.run_media(
                    ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
                     "-y", "-i", str(source), "-frames:v", "1", str(temporary)],
                    capture_output=True, timeout=180, check=False,
                    fsize_mb=700)
                if proc.returncode == 0 and temporary.is_file() and temporary.stat().st_size > 0:
                    os.replace(temporary, target)
                    _prune_browser_png_cache(cache, target)
                    if leased:
                        _png_leases[str(target)] = _png_leases.get(str(target), 0) + 1
                    return target
            except Exception:
                pass
            finally:
                temporary.unlink(missing_ok=True)
            # Sandboxed PIL worker before in-process normalize (ffmpeg
            # absent/failing): the decode still happens in a child.
            res = media_sandbox.run_media_python(
                "normalize_png", {"src": str(source), "out": str(temporary)}, timeout=300)
            if res and res.get("ok") and temporary.is_file():
                os.replace(temporary, target)
                _prune_browser_png_cache(cache, target)
                if leased:
                    _png_leases[str(target)] = _png_leases.get(str(target), 0) + 1
                return target
            temporary.unlink(missing_ok=True)
        # In-process decode is the last resort (sandboxed paths failed,
        # or the difference view has none): a file that killed the
        # child must not be handed to PIL here without explicit opt-in.
        if not media_sandbox.inprocess_decode_allowed():
            raise ValueError(
                'Comparison decode failed in the sandbox and in-process '
                'decode is not enabled '
                '(set REM_DL_ALLOW_INPROCESS_DECODE=1 to opt in)')
        from PIL import Image, ImageChops

        from core.jxl.codec import normalize
        image = normalize(source)
        if difference_with:
            other = normalize(difference_with)
            if image.size != other.size:
                raise ValueError('Images have different normalized dimensions')
            diff = ImageChops.difference(image.convert('RGBA'), other.convert('RGBA'))
            alpha = diff.getchannel('A')
            image = ImageChops.lighter(diff.convert('RGB'), Image.merge('RGB', (alpha, alpha, alpha)))
        temporary = target.with_suffix('.tmp')
        try:
            image.save(temporary, format='PNG', compress_level=1)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        _prune_browser_png_cache(cache, target)
        if leased:
            _png_leases[str(target)] = _png_leases.get(str(target), 0) + 1
    return target


def register(app, master, folder_picker, image_picker, changed, cache, replaced=None,
             local_only=None):
    service = JxlService(master, changed, replaced)
    app.extensions['rems_jxl'] = service

    @app.route('/api/jxl/status')
    def jxl_status():
        return jsonify(codec_available=service.available(), job=service.snapshot())

    @app.route('/api/jxl/start', methods=['POST'])
    def jxl_start():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error='Expected conversion settings'), 400
        try:
            return jsonify(job=service.start(data)), 202
        except RuntimeError as exc:
            # codeql[py/stack-trace-exposure] allowlist-checked in
            # _jxl_error_message; unknowns become fixed generic messages
            return jsonify(error=_jxl_error_message(
                exc, 'A JPEG XL job is already running or unavailable')), 409
        except (ValueError, OSError) as exc:
            # codeql[py/stack-trace-exposure] allowlist-checked in
            # _jxl_error_message; unknowns become fixed generic messages
            return jsonify(error=_jxl_error_message(
                exc, 'Invalid conversion settings or path')), 400

    @app.route('/api/jxl/cancel', methods=['POST'])
    def jxl_cancel():
        return jsonify(job=service.cancel())

    @app.route('/api/jxl/browse', methods=['POST'])
    def jxl_browse():
        is_local = (local_only() if local_only is not None
                    else request.remote_addr in ('127.0.0.1', '::1'))
        if not is_local:
            return jsonify(error='The file picker runs on the server machine — paste the path instead'), 501
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict) or data.get('kind') not in ('file', 'folder'):
            return jsonify(error='Choose file or folder'), 400
        try:
            path = folder_picker(master()) if data['kind'] == 'folder' else image_picker()
            if path is None:
                return jsonify(cancelled=True)
            if path is False:
                return jsonify(error='No desktop picker is available. Paste the image/folder path instead.'), 501
            service.allow_selection(path)
            return jsonify(path=str(path))
        except Exception:
            return jsonify(error='Unable to open the desktop picker. Paste the image/folder path instead.'), 500

    @app.route('/api/jxl/reveal', methods=['POST'])
    def jxl_reveal():
        # xdg-open fires on the SERVER's desktop — a remote client gets
        # nothing visible, so tell them to copy the path instead
        is_local = (local_only() if local_only is not None
                    else request.remote_addr in ('127.0.0.1', '::1'))
        if not is_local:
            return jsonify(error='Reveal runs on the server machine — copy the folder path instead'), 501
        snapshot = service.snapshot()
        path = Path(snapshot.get('output', ''))
        if not path.is_dir() or not snapshot.get('output'):
            return jsonify(error='No completed replacement yet'), 404
        try:
            if sys.platform == 'win32':
                os.startfile(str(path))
            else:
                subprocess.Popen(
                    ['open' if sys.platform == 'darwin' else 'xdg-open', str(path)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return jsonify(success=True)
        except OSError:
            return jsonify(error='Could not open the containing folder. Copy its path from the status below.'), 500

    @app.route('/api/jxl/compare/<token>/<side>')
    def jxl_compare_image(token, side):
        result = service.result(token)
        if result is None or not result.get('comparison_available') or side not in ('original', 'converted', 'difference'):
            return jsonify(error='The temporary original is no longer available. Compare the latest completed replacement.'), 404
        path = None
        try:
            path = browser_png(result['comparison_source'] if side != 'converted' else result['output'], cache,
                               result['output'] if side == 'difference' else None,
                               leased=True)
            response = send_file(path, mimetype='image/png', conditional=True)
            # Hold the prune lease until the response is done
            # streaming; releasing at return let the next
            # comparison's prune unlink this file mid-serve.
            response.call_on_close(lambda: _release_png_lease(path))
            return response
        except Exception:
            if path is not None:
                _release_png_lease(path)
            return jsonify(error='Unable to decode comparison. Check that both files still exist.'), 400
    return service
