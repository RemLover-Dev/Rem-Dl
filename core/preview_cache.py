import hashlib
import json
import os
import subprocess
import threading
import time
import weakref

from pathlib import Path

from werkzeug.security import safe_join

from core import media_sandbox

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _fd_input_args():
    """Seekable fd input for ffmpeg/ffprobe (stdin is fd 0).

    pipe:0 cannot seek: a moov-at-end MP4 larger than the input
    buffer remuxed to an empty husk with exit 0. fd: keeps the
    no-path-in-argv property and seeks. Windows CRT fd semantics
    differ, so keep pipe there (output validation still guards)."""
    if os.name == "nt":
        return ["-protocol_whitelist", "file,pipe", "-i", "pipe:0"]
    return ["-protocol_whitelist", "file,fd", "-fd", "0", "-i", "fd:"]
_locks = weakref.WeakValueDictionary()
_no_audio: dict[str, bool] = {}
_guard = threading.Lock()
_original_fallback = {}  # key -> failure ts; retried after _FALLBACK_TTL
_FALLBACK_TTL = 3600
# Eviction generations, keyed by cache path: evict() stamps a fresh,
# globally unique sequence number here, and a generator that captured an
# older stamp must not publish (or pin fallback state) afterwards.
# Without this, evicting during a remux was silently undone by the
# generator's later os.replace — a resurrected cache for a deleted
# source. A counter (not the per-dst lock) so evict never blocks for
# the length of a remux. Bounded like the other memo dicts, but an
# entry whose generator is still in flight is never dropped: dropping
# it let a generator that captured stamp 0 publish after eviction.
# Dropping a stamp with no generator in flight is safe — a later
# generator captures the then-current stamp either way.
_evict_seq = 0
_evicted_at: dict[str, int] = {}
_inflight: dict[str, int] = {}  # dst -> generators holding a stamp
_EVICTED_MAX = 4096


def _prune_evicted_locked():
    """Bound _evicted_at; caller holds _guard. In-flight dsts keep
    their stamp however old it is."""
    while len(_evicted_at) > _EVICTED_MAX:
        for key in list(_evicted_at):
            if key not in _inflight:
                del _evicted_at[key]
                break
        else:
            return  # everything left is in flight; keep it all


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
    try:
        contained = _contained_file(src)
    except Exception:
        return True
    if contained is None:
        return True  # unknown: be safe and strip (not cached — may resolve)
    try:
        with open(contained, "rb") as fh:
            out = media_sandbox.run_media(
                ["ffprobe", "-v", "error", "-select_streams", "a",
                 "-show_entries", "stream=index", "-of", "json"]
                + _fd_input_args(),
                stdin=fh, capture_output=True, text=True, timeout=15, check=True,
                creationflags=_NO_WINDOW).stdout
        audio = bool(json.loads(out).get("streams"))
    except Exception:
        # unknown: be safe and strip, but do NOT cache — a transient
        # ffprobe failure must not brand a silent video "has audio" for
        # the whole process lifetime
        return True
    with _guard:
        # a no-audio video is never remuxed, so unmemoized it re-probed on
        # every hover forever; bound the dict the same way as _locks
        if len(_no_audio) >= 4096 and key not in _no_audio:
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
        f"{os.path.abspath(src)}:{mtime_ns}:{size}".encode(
            "utf-8", "surrogateescape")).hexdigest()


def _cache_path(src: str, cache_dir: str, stat_info=None) -> str:
    return os.path.join(cache_dir, f"{_key(src, stat_info)}.mp4")


def _valid_cache(path: str) -> bool:
    """A cache hit must be a plausible MP4: ftyp + moov + mdat boxes
    whose declared sizes lie within the file. An ftyp-only husk (the
    old pipe-remux empty output) was served and touch-renewed
    forever; requiring moov/mdat makes such entries regenerate."""
    try:
        if os.path.islink(path):
            return False
        size = os.path.getsize(path)
        if size < 16:
            return False
        seen = set()
        with open(path, "rb") as fh:
            offset = 0
            boxes = 0
            while offset + 8 <= size and boxes < 10000:
                boxes += 1
                fh.seek(offset)
                header = fh.read(8)
                if len(header) < 8:
                    return False
                box_size = int.from_bytes(header[:4], "big")
                kind = header[4:8]
                header_len = 8
                if box_size == 1:
                    ext = fh.read(8)
                    if len(ext) < 8:
                        return False
                    box_size = int.from_bytes(ext, "big")
                    header_len = 16
                elif box_size == 0:
                    box_size = size - offset
                if box_size < header_len or offset + box_size > size:
                    return False
                seen.add(kind)
                offset += box_size
        return b"ftyp" in seen and b"moov" in seen and b"mdat" in seen
    except OSError:
        return False

def _drop_invalid(path: str) -> bool:
    """True if a valid cache file is present; removes an invalid one so
    generation can replace it instead of serving it forever.

    Serialized against generation via the per-path lock, but never
    blocks: if a remux is in flight the file is only validated, not
    dropped (ready_for runs on request threads)."""
    lock = _lock(path)
    if not lock.acquire(blocking=False):
        return _valid_cache(path)
    try:
        return _drop_invalid_locked(path)
    finally:
        lock.release()


def _drop_invalid_locked(path: str) -> bool:
    try:
        before = os.stat(path)
    except OSError:
        return False
    if _valid_cache(path):
        return True
    try:
        after = os.stat(path)
    except OSError:
        return False
    if (after.st_ino, after.st_mtime_ns, after.st_size) != (
            before.st_ino, before.st_mtime_ns, before.st_size):
        # Replaced while we were checking (a generator published): the
        # invalid verdict belongs to the old file, not this one.
        return _valid_cache(path)
    try:
        os.remove(path)
    except OSError:
        pass
    return False


def _fallback_active(key: str) -> bool:
    failed_at = _original_fallback.get(key)
    return failed_at is not None and 0 <= time.time() - failed_at < _FALLBACK_TTL


def _touch(path: str) -> None:
    """Stamp a served cache file so prune_older_than sees real last use.

    The remux is created once and only read after that — without this, mtime
    means 'created', and a preview the user opens daily would be pruned."""
    try:
        os.utime(path, follow_symlinks=False)
    except (OSError, NotImplementedError):
        pass  # never stamp a symlink target outside the cache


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
    if isinstance(days, bool) or not isinstance(days, (int, float)) \
            or days != days or days < 0:
        return 0  # a negative/NaN window would delete every preview
    cutoff = time.time() - days * 86400
    try:
        names = os.listdir(cache_dir)
    except OSError:
        return 0
    removed = 0
    for name in names:
        # "<dst>.mp4.<pid>.<ident>.part": in-flight/orphaned remux tmp,
        # aged by the same window. Legacy ".preview-*.mp4.part" orphans
        # from older builds are swept too.
        if not (name.endswith(".mp4") or name.endswith(".part")):
            continue
        path = os.path.join(cache_dir, name)
        # Never delete under an in-flight generation for this path, and
        # re-stat inside the lock so a just-served (touched) file is not
        # removed on a stale timestamp. Non-blocking: prune is house-
        # keeping, it can catch the file on the next pass. The tmp's
        # lock key must be its dst: locking the .part name itself never
        # contended with the generator's dst lock, so a zero-day prune
        # (or clock skew) deleted the remux mid-write.
        lock_key = path
        if ".mp4." in name and name.endswith(".part"):
            lock_key = os.path.join(
                cache_dir, name.split(".mp4.", 1)[0] + ".mp4")
        lock = _lock(lock_key)
        if not lock.acquire(blocking=False):
            continue
        try:
            st = os.lstat(path)  # symlink: age the link, not its target
            if max(st.st_mtime, st.st_atime) < cutoff:
                os.remove(path)
                removed += 1
        except OSError:
            pass
        finally:
            lock.release()
    return removed


def evict(src: str, cache_dir: str, stat_info=None) -> bool:
    """Drop the cached remux for src.

    Normally call before unlink. A dedup keep-larger hook may call after the
    old file was removed and supply its pre-unlink ``(mtime_ns, size)`` pair.
    """
    global _evict_seq
    removed = False
    try:
        dst = _cache_path(src, cache_dir, stat_info)
    except OSError:
        dst = None
    if dst is not None:
        # Stamp first: a generator already remuxing this path must not
        # publish after the eviction, however the remove below goes.
        with _guard:
            _evict_seq += 1
            _evicted_at.pop(dst, None)  # refresh eviction order
            _evicted_at[dst] = _evict_seq
            _prune_evicted_locked()
        try:
            os.remove(dst)
            removed = True
        except OSError:
            pass
    # Clear memoised failure/no-audio state too: otherwise a transient
    # remux failure pinned the original (with audio) until the TTL, and
    # evict gave callers no way to force a retry short of restart.
    try:
        key = _key(src, stat_info)
    except OSError:
        key = None
    if key is not None:
        with _guard:
            removed = _original_fallback.pop(key, None) is not None or removed
            removed = _no_audio.pop(key, None) is not None or removed
    return removed


def ready_for(src: str, cache_dir: str):
    """Path to serve NOW: the cached no-audio copy, or src itself when it has
    no audio. None when the remux is not generated yet (side-effect-free —
    generation is the caller's business, on a thread that isn't a request)."""
    try:
        dst = _cache_path(src, cache_dir)
        key = _key(src)
    except OSError:
        return None  # source vanished between listing and serving
    if _drop_invalid(dst):
        _touch(dst)
        return dst if os.path.exists(dst) else None
    with _guard:
        # No probing subprocess on a request thread: an unknown source is
        # prepared by the preview pool. Failed remuxes serve the original
        # until the failure ages out and the pool may retry.
        if _no_audio.get(key) or _fallback_active(key):
            return src
    return None


def preview_path(src: str, cache_dir: str) -> str:
    """Return a path to a video-only copy of src (or src itself if it has no audio)."""
    try:
        dst = _cache_path(src, cache_dir)
    except OSError:
        return src  # source vanished; let the route 404 on the original
    if _drop_invalid(dst):
        _touch(dst)
        return dst
    with _lock(dst):
        if _drop_invalid_locked(dst):
            _touch(dst)
            return dst
        # Register in-flight before capturing the stamp so the bounded
        # stamp table can never drop this dst's entry mid-remux.
        with _guard:
            _inflight[dst] = _inflight.get(dst, 0) + 1
            evict_stamp = _evicted_at.get(dst, 0)
        try:
            return _preview_generate_locked(src, cache_dir, dst, evict_stamp)
        finally:
            with _guard:
                left = _inflight.get(dst, 0) - 1
                if left > 0:
                    _inflight[dst] = left
                else:
                    _inflight.pop(dst, None)
                _prune_evicted_locked()


def _preview_generate_locked(src, cache_dir, dst, evict_stamp):
    """Remux body; caller holds _lock(dst) and the in-flight slot."""
    try:
        key = _key(src)
    except OSError:
        return src
    with _guard:
        if _fallback_active(key):
            return src
    if not _has_audio(src):
        return src
    os.makedirs(cache_dir, exist_ok=True)
    contained = _contained_file(src)
    if contained is None:
        return src
    # Tmp name derives from dst ("<dst>.<pid>.<ident>.part") so prune
    # can lock the same key the generator holds; the old random
    # ".preview-*.mp4.part" name locked a key nobody else used, and a
    # zero-day prune deleted the remux mid-write. Not ".mp4" itself:
    # prune only ages *.mp4/*.part, and "-f mp4" because ffmpeg can
    # no longer infer the muxer from the extension.
    tmp = f"{dst}.{os.getpid()}.{threading.get_ident()}.part"
    try:
        with open(contained, "rb") as fh:
            media_sandbox.run_media(
                ["ffmpeg", "-y", "-v", "error", "-threads", "1"]  # no -nostdin: fd input is stdin
                + _fd_input_args() + [
                 "-map", "0:v:0", "-an", "-c:v", "copy",
                 "-movflags", "+faststart", "-f", "mp4", tmp],
                stdin=fh, check=True, timeout=120, creationflags=_NO_WINDOW)
        if not _valid_cache(tmp):
            raise OSError("ffmpeg produced an invalid preview")
        # Hold _guard across check+replace: evict stamps under
        # _guard and removes after, so either the stamp is seen
        # here (discard) or the evict removes the published file.
        with _guard:
            if _evicted_at.get(dst, 0) != evict_stamp:
                # Evicted while remuxing (source deleted / cache
                # cleared): publishing would resurrect the entry.
                return src
            os.replace(tmp, dst)
    except Exception:
        with _guard:
            # An eviction during the remux also cleared the memo
            # state; a failure from before it must not re-pin the
            # original (with audio) after the caller asked to retry.
            if _evicted_at.get(dst, 0) == evict_stamp:
                if len(_original_fallback) >= 4096 and key not in _original_fallback:
                    _original_fallback.pop(next(iter(_original_fallback)))
                _original_fallback[key] = time.time()
        return src  # make the route's ready_for() fallback effective too
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return dst
