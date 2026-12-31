"""Atomic local state writes; preserve the previous file on serialization failure."""
import errno
from core import fastjson as json
import os
import secrets
import shutil
import stat
import tempfile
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
            with os.fdopen(fd, 'w', encoding='utf-8', newline='') as stream:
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
    # and a one-shot iterable in `data` would be exhausted by attempt 1
    text = json.dumps(data)
    _write(path, lambda stream: stream.write(text))
    if backup:
        _backup(path)


def write_lines(path, lines):
    lines = list(lines)  # materialise: retry must not see an empty generator
    _write(path, lambda stream: stream.writelines(lines))
    _backup(path)


def _backup(path):
    """Last-known-good copy beside the store, for load paths to recover a
    truncated or wrecked main file from. Cleaners rarely target '.bak'; the
    rename-race row above already covers the targeted '.tmp' pattern."""
    if _is_env(path):
        return  # secrets keep a single on-disk location
    try:
        with open(path, 'rb') as source:
            data = source.read()
        # same temp+replace path as the store itself: in-place copyfile
        # wrote THROUGH a planted .bak symlink, left a torn backup on
        # crash, and gave it umask-default (often wider) permissions
        _write(path + '.bak', lambda stream: stream.write(data.decode('utf-8')))
    except (OSError, UnicodeDecodeError):
        pass  # backup is best-effort; the main write already succeeded
