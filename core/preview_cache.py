import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
import weakref

from pathlib import Path

from werkzeug.security import safe_join

from core import media_sandbox

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_locks = weakref.WeakValueDictionary()
_no_audio: dict[str, bool] = {}
_guard = threading.Lock()
_original_fallback = {}


def _contained_file(path):
    """safe_join containment for subprocess input files: the resolved
    path iff it round-trips through safe_join(parent, name), else None."""
    resolved = Path(path).resolve()
    return safe_join(str(resolved.parent), resolved.name)


def _lock(key):
    with _guard:
        return _locks.setdefault(key, threading.Lock())


def _has_audio(src: str) -> bool:
    try:
        key = _key(src)
    except OSError:
        return True
    cached = _no_audio.get(key)
    if cached is not None:
        return not cached
    contained = _contained_file(src)
    if contained is None:
        return True  # unknown: be safe and strip
    try:
        with open(contained, "rb") as fh:
            out = media_sandbox.run_media(
                ["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe", "-select_streams", "a",
                 "-show_entries", "stream=index", "-of", "json", "pipe:0"],
                stdin=fh, capture_output=True, text=True, timeout=15, check=True,
                creationflags=_NO_WINDOW).stdout
        audio = bool(json.loads(out).get("streams"))
    except Exception:
        audio = True  # unknown: be safe and strip
    with _guard:
        # a no-audio video is never remuxed, so unmemoized it re-probed on
        # every hover forever; bound the dict the same way as _locks
        if len(_no_audio) > 4096:
            _no_audio.pop(next(iter(_no_audio)))
        _no_audio[key] = not audio
    return audio


def _key(src: str, stat_info=None) -> str:
    if stat_info is None:
        st = os.stat(src)
        mtime_ns, size = st.st_mtime_ns, st.st_size
    else:
        mtime_ns, size = stat_info
    return hashlib.sha1(
        f"{os.path.abspath(src)}:{mtime_ns}:{size}".encode()).hexdigest()


def _cache_path(src: str, cache_dir: str, stat_info=None) -> str:
    return os.path.join(cache_dir, f"{_key(src, stat_info)}.mp4")


def _touch(path: str) -> None:
    """Stamp a served cache file so prune_older_than sees real last use.

    The remux is created once and only read after that — without this, mtime
    means 'created', and a preview the user opens daily would be pruned."""
    try:
        os.utime(path)
    except OSError:
        pass


def touch(src: str, cache_dir: str) -> None:
    """Refresh the remux's last-use stamp when the original is played."""
    try:
        _touch(_cache_path(src, cache_dir))
    except OSError:
        pass


def prune_older_than(cache_dir: str, days: int = 30) -> int:
    """Delete remux copies not served for `days`.

    Last use is max(mtime, atime): serving stamps mtime, and where utime
    cannot write it the read still bumps atime, so a viewed preview survives.
    """
    cutoff = time.time() - days * 86400
    try:
        names = os.listdir(cache_dir)
    except OSError:
        return 0
    removed = 0
    for name in names:
        if not name.endswith(".mp4"):
            continue
        path = os.path.join(cache_dir, name)
        try:
            if max(os.path.getmtime(path), os.path.getatime(path)) < cutoff:
                os.remove(path)
                removed += 1
        except OSError:
            pass
    return removed


def evict(src: str, cache_dir: str, stat_info=None) -> bool:
    """Drop the cached remux for src.

    Normally call before unlink. A dedup keep-larger hook may call after the
    old file was removed and supply its pre-unlink ``(mtime_ns, size)`` pair.
    """
    try:
        os.remove(_cache_path(src, cache_dir, stat_info))
        return True
    except OSError:
        return False


def ready_for(src: str, cache_dir: str):
    """Path to serve NOW: the cached no-audio copy, or src itself when it has
    no audio. None when the remux is not generated yet (side-effect-free —
    generation is the caller's business, on a thread that isn't a request)."""
    dst = _cache_path(src, cache_dir)
    if os.path.exists(dst):
        _touch(dst)
        return dst
    key = _key(src)
    with _guard:
        # No probing subprocess on a request thread: an unknown source is
        # prepared by the preview pool. Failed remuxes serve the original.
        if _no_audio.get(key) or key in _original_fallback:
            return src
    return None


def preview_path(src: str, cache_dir: str) -> str:
    """Return a path to a video-only copy of src (or src itself if it has no audio)."""
    dst = _cache_path(src, cache_dir)
    if os.path.exists(dst):
        _touch(dst)
        return dst
    with _lock(dst):
        if os.path.exists(dst):
            _touch(dst)
            return dst
        key = _key(src)
        with _guard:
            if key in _original_fallback:
                return src
        if not _has_audio(src):
            return src
        os.makedirs(cache_dir, exist_ok=True)
        contained = _contained_file(src)
        if contained is None:
            return src
        fd, tmp = tempfile.mkstemp(dir=cache_dir, suffix=".mp4")
        os.close(fd)
        try:
            with open(contained, "rb") as fh:
                media_sandbox.run_media(
                    ["ffmpeg", "-nostdin", "-protocol_whitelist", "file,pipe", "-y", "-v", "error", "-threads", "1", "-i", "pipe:0",
                     "-map", "0:v:0", "-an", "-c:v", "copy",
                     "-movflags", "+faststart", tmp],
                    stdin=fh, check=True, timeout=120, creationflags=_NO_WINDOW)
            os.replace(tmp, dst)
        except Exception:
            with _guard:
                if len(_original_fallback) >= 4096:
                    _original_fallback.pop(next(iter(_original_fallback)))
                _original_fallback[key] = True
            return src  # make the route's ready_for() fallback effective too
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    return dst
