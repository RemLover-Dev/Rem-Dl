# Save staging/promotion adapted/ported from ImageGlass
# (commit 14efc11), source/ImageGlass.Lib/Common/Photoing/Codecs/
# Registry/SaveStaging.cs. https://github.com/d2phap/ImageGlass
# Copyright (C) 2010-2027 DUONG DIEU PHAP
# Copyright (C) 2026 Hanekawa and Lord AM (RemLover-Dev) (modifications)
# GPL-3.0-only. SPDX-License-Identifier: GPL-3.0-only
# Modifications: ported from C# to Python, 2026-12-31; added the
# no-clobber promote mode batch copy/move needs.
"""Atomic local state writes; preserve the previous file on serialization failure."""
import errno
from core import fastjson as json
import os
import secrets
import shutil
import stat
import tempfile
import time
from pathlib import Path


_NO_HARDLINK = {errno.EXDEV, errno.EPERM, errno.ENOTSUP,
                getattr(errno, 'EOPNOTSUPP', errno.ENOTSUP)}


def install_no_clobber(staged, directory, name):
    """Publish `staged` under `name` (or a numeric variant) without replacing
    any existing file. Hard-links when possible (atomic, no partial final
    file). Filesystems without hard links (exFAT/FAT, some shares) fall back
    to O_CREAT|O_EXCL + copy: still never clobbers — the old os.replace
    fallback overwrote an existing output there — though a crash mid-copy
    can leave a partial file under the final name."""
    if not name or name in ('.', '..') or '/' in name or '\\' in name:
        raise ValueError(f'Unsafe output name: {name!r}')
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stem, extension = os.path.splitext(name)
    for index in range(10000):
        target = directory / (name if index == 0 else f'{stem} ({index}){extension}')
        try:
            os.link(staged, target)
            _fsync_dir(directory)
            return target
        except FileExistsError:
            continue
        except OSError as e:
            if e.errno not in _NO_HARDLINK:
                raise
            try:
                fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                continue
            try:
                with os.fdopen(fd, 'wb') as stream, open(staged, 'rb') as source:
                    shutil.copyfileobj(source, stream, 1024 * 1024)
                    stream.flush()
                    os.fsync(stream.fileno())
            except BaseException:
                try:
                    os.unlink(target)
                except OSError:
                    pass
                raise
            _fsync_dir(directory)
            return target
    raise ValueError('Too many files with this output name')


def _fsync_dir(directory):
    """Make a just-created directory entry survive a crash (the file
    fsync alone can resurrect a directory without the new name).
    Best-effort: Windows cannot open/fsync directories this way."""
    if os.name == 'nt':
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write(path, writer):
    path = os.path.abspath(path)
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    # Pin the parent directory where the platform allows it: creating
    # the temp and committing the rename relative to a dir_fd means a
    # swapped parent symlink mid-write cannot redirect the commit.
    # Windows has no dir_fd rename; it keeps the path-based flow.
    dir_fd = None
    if os.name != 'nt' and hasattr(os, 'O_DIRECTORY'):
        try:
            dir_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        except OSError:
            dir_fd = None
    try:
        _write_in(path, parent, dir_fd, writer)
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def _write_in(path, parent, dir_fd, writer):
    name = os.path.basename(path)
    # A "clean temp files" utility can delete the freshly created *.tmp in
    # the milliseconds between mkstemp and os.replace — the rename then
    # fails ENOENT and the destination keeps stale content (seen in the
    # wild as a watcher error). One retry with a fresh temp rides that out.
    for attempt in (1, 2):
        # short fixed prefix: embedding the basename made near-255-char
        # store names fail ENAMETOOLONG on every write
        if dir_fd is not None:
            temporary = f'.rems-{secrets.token_hex(8)}.tmp'
            fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                         0o600, dir_fd=dir_fd)
        else:
            fd, temporary = tempfile.mkstemp(prefix='.rems-', suffix='.tmp',
                                             dir=parent)
        try:
            try:
                # stat through the pinned dir_fd where available: the
                # unpinned path could be swapped mid-write and lend
                # the temp another file's (wider) mode
                if dir_fd is not None:
                    mode = stat.S_IMODE(os.stat(name, dir_fd=dir_fd).st_mode)
                else:
                    mode = stat.S_IMODE(os.stat(path).st_mode)
                if path.endswith('.bak'):
                    try:
                        if dir_fd is not None:
                            mode &= stat.S_IMODE(
                                os.stat(name[:-4], dir_fd=dir_fd).st_mode)
                        else:
                            mode &= stat.S_IMODE(os.stat(path[:-4]).st_mode)
                    except OSError:
                        pass
                if _is_env(path):
                    mode = 0o600
            except FileNotFoundError:
                mode = 0o600
            if hasattr(os, 'fchmod'):
                os.fchmod(fd, mode)
            else:  # Windows: no fchmod, path chmod as before
                os.chmod(temporary, mode)
            with os.fdopen(fd, 'wb') as stream:
                fd = None
                writer(stream)
                stream.flush()
                os.fsync(stream.fileno())
            if dir_fd is not None:
                os.replace(temporary, name, src_dir_fd=dir_fd,
                           dst_dir_fd=dir_fd)
                # fsync the directory so the rename itself survives a
                # crash; file fsync alone can resurrect the old name
                try:
                    os.fsync(dir_fd)
                except OSError:
                    pass
            else:
                os.replace(temporary, path)
            return
        except OSError as e:
            if e.errno != errno.ENOENT or attempt == 2:
                raise
        finally:
            if fd is not None:
                os.close(fd)
            try:
                if dir_fd is not None:
                    os.unlink(temporary, dir_fd=dir_fd)
                elif os.path.exists(temporary):
                    os.unlink(temporary)
            except FileNotFoundError:
                pass


def _is_env(path):
    # '.env' and '.env.*' (.env.local, .env.production, ...) all carry
    # secrets: 0o600 and no .bak copy. '.envrc' is a different file.
    # Case-insensitive: on Windows '.ENV' IS '.env'; trailing dot/space
    # are stripped by Win32 too.
    name = os.path.basename(str(path)).rstrip('. ').lower()
    return name == ".env" or name.startswith(".env.")


def write_json(path, data, backup=True):
    # serialise first: the ENOENT retry in _write re-invokes the writer,
    # and a one-shot iterable in `data` would be exhausted by attempt 1.
    # Bytes end to end: dumps() decoded orjson's bytes to str and the
    # text stream re-encoded them — two full copies of a 100k-tag cache
    # per save for nothing.
    payload = json.dumps_bytes(data)
    _write(path, lambda stream: stream.write(payload))
    if backup:
        _backup(path)


def write_lines(path, lines):
    lines = list(lines)  # materialise: retry must not see an empty generator
    payload = b"".join(
        line if isinstance(line, bytes) else line.encode("utf-8")
        for line in lines)
    _write(path, lambda stream: stream.write(payload))
    _backup(path)


def _backup(path):
    """Last-known-good copy beside the store, for load paths to recover a
    truncated or wrecked main file from. Cleaners rarely target '.bak'; the
    rename-race row above already covers the targeted '.tmp' pattern."""
    if _is_env(path):
        return  # secrets keep a single on-disk location
    try:
        if os.path.getsize(path) > 64 * 1024 * 1024:
            return  # backup is best-effort; never RAM-copy a huge store
        with open(path, 'rb') as source:
            data = source.read()
        # same temp+replace path as the store itself: in-place copyfile
        # wrote THROUGH a planted .bak symlink, left a torn backup on
        # crash, and gave it umask-default (often wider) permissions
        _write(path + '.bak', lambda stream: stream.write(data))
    except OSError:
        pass  # backup is best-effort; the main write already succeeded


# --- Save staging (ImageGlass SaveStaging) -------------------------------
# Every image save lands in a sibling staging file first (same folder, so
# the rename is cheap and atomic; the real extension stays last because
# encoders read it to pick a container) and is promoted only when complete:
# a cancelled/failed/killed write leaves the original intact, never 0 KB.
STAGING_PREFIX = ".rems-save-"
STAGING_STALE_AGE = 600  # seconds; a live save is never this old
_PROMOTE_RETRIES = 4
_PROMOTE_RETRY_DELAY = 0.06


def stage_path(dest):
    """Sibling staging path for `dest` (not created)."""
    dest = os.fspath(dest)
    parent = os.path.dirname(os.path.abspath(dest))
    ext = os.path.splitext(dest)[1]
    if len(ext) > 16 or any(c in ext for c in '/\\\x00'):
        ext = ""
    return os.path.join(parent, f"{STAGING_PREFIX}{secrets.token_hex(8)}{ext}")


def is_staging_file(path):
    return os.path.basename(os.fspath(path)).startswith(STAGING_PREFIX)


def _has_content(path):
    try:
        return os.path.getsize(path) > 0
    except OSError:
        return False


def _try_delete(path):
    try:
        os.unlink(path)
    except OSError:
        pass  # still locked: left for sweep_stale_staging


def sweep_stale_staging(dest_or_dir, max_age=STAGING_STALE_AGE):
    """Remove staging files a previous save could not clean up (killed
    process, locked handle). Never deletes one a concurrent save may
    still be writing: only files older than `max_age` go."""
    path = os.fspath(dest_or_dir)
    directory = path if os.path.isdir(path) else os.path.dirname(
        os.path.abspath(path))
    try:
        max_age = float(max_age)
    except (TypeError, ValueError):
        max_age = STAGING_STALE_AGE
    if max_age != max_age or max_age < 60:
        max_age = STAGING_STALE_AGE  # nan/negative swept live saves
    cutoff = time.time() - max_age
    removed = 0
    try:
        names = os.listdir(directory)
    except OSError:
        return 0
    for name in names:
        if not name.startswith(STAGING_PREFIX):
            continue
        candidate = os.path.join(directory, name)
        try:
            if os.path.getmtime(candidate) < cutoff:
                os.unlink(candidate)
                removed += 1
        except OSError:
            pass
    return removed


def promote_staged(staged, dest, overwrite=True, _sleep=time.sleep):
    """Put a staged file in place; returns (ok, error) instead of raising,
    so the caller can keep the original. Three strategies, because no
    single one works against every holder of the destination (ImageGlass
    SaveStaging.PromoteAsync): retried atomic replace (an on-access
    scanner/indexer holds a brand-new file for a few ms), unlink+rename
    (a memory-mapped destination refuses replace and truncating opens
    yet allows the unlink), overwrite in place (a handle sharing write
    but not delete). overwrite=False is the batch no-clobber mode: the
    exact name is claimed with link/O_EXCL and an existing destination
    is a failure, never a replacement. On total failure the staged file
    is kept and named in the error — it holds the finished image."""
    staged, dest = os.fspath(staged), os.fspath(dest)
    if not _has_content(staged):
        _try_delete(staged)
        return False, "No image data was written."
    if not overwrite:
        try:
            os.link(staged, dest)
        except FileExistsError:
            return False, f"destination exists (no-clobber): {dest}"
        except OSError as e:
            if e.errno not in _NO_HARDLINK:
                return False, f"link: {type(e).__name__}: {e}"
            try:
                fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                return False, f"destination exists (no-clobber): {dest}"
            except OSError as e2:
                return False, f"create: {type(e2).__name__}: {e2}"
            try:
                with os.fdopen(fd, "wb") as out, open(staged, "rb") as src:
                    shutil.copyfileobj(src, out, 1024 * 1024)
                    out.flush()
                    os.fsync(out.fileno())
            except BaseException as e2:
                _try_delete(dest)
                return False, f"copy: {type(e2).__name__}: {e2}"
        _try_delete(staged)
        _fsync_dir(os.path.dirname(os.path.abspath(dest)))
        return True, ""
    errors = []
    for attempt in range(_PROMOTE_RETRIES + 1):
        try:
            os.replace(staged, dest)
            _fsync_dir(os.path.dirname(os.path.abspath(dest)))
            return True, ""
        except OSError as e:
            if attempt == _PROMOTE_RETRIES:
                errors.append(f"replace: {type(e).__name__}: {e}")
            else:
                _sleep(_PROMOTE_RETRY_DELAY)
    # The staged file may have disappeared during the retries; never
    # unlink the original in that case.
    if not _has_content(staged):
        return False, "The staged image is missing or empty."
    try:
        os.unlink(dest)
        os.replace(staged, dest)
        return True, ""
    except OSError as e:
        errors.append(f"unlink+rename: {type(e).__name__}: {e}")
    if _has_content(staged):
        try:
            shutil.copyfile(staged, dest)
            _try_delete(staged)
            return True, ""
        except OSError as e:
            errors.append(f"overwrite: {type(e).__name__}: {e}")
    errors.append(f"the finished image is at '{staged}'")
    return False, "; ".join(errors)
