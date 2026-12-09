"""Atomic local state writes; preserve the previous file on serialization failure."""
import errno
import json
import os
import shutil
import stat
import tempfile
from pathlib import Path


def install_no_clobber(staged, directory, name):
    """Publish `staged` under `name` (or a numeric variant) without replacing
    any existing file. Hard-links when possible; otherwise copies to a temp
    file in the target directory, fsyncs it, and links/renames it into place so
    the final name never holds a partial file after a crash."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stem, extension = os.path.splitext(name)
    for index in range(10000):
        target = directory / (name if index == 0 else f'{stem} ({index}){extension}')
        try:
            os.link(staged, target)
            return target
        except FileExistsError:
            continue
        except OSError:
            # Cross-filesystem (or no hard links): stage the copy first.
            fd, temporary = tempfile.mkstemp(prefix='.install-', suffix='.tmp', dir=directory)
            try:
                with os.fdopen(fd, 'wb') as stream, open(staged, 'rb') as source:
                    shutil.copyfileobj(source, stream, 1024 * 1024)
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.link(temporary, target)
                    return target
                except FileExistsError:
                    continue
                except OSError:
                    os.replace(temporary, target)
                    return target
            finally:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
    raise ValueError('Too many files with this output name')



def _write(path, writer):
    path = os.path.abspath(path)
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    # A "clean temp files" utility can delete the freshly created *.tmp in
    # the milliseconds between mkstemp and os.replace — the rename then
    # fails ENOENT and the destination keeps stale content (seen in the
    # wild as a watcher error). One retry with a fresh temp rides that out.
    for attempt in (1, 2):
        fd, temporary = tempfile.mkstemp(prefix='.' + os.path.basename(path) + '.', suffix='.tmp', dir=parent)
        try:
            try:
                mode = stat.S_IMODE(os.stat(path).st_mode)
                if os.path.basename(path) == ".env":
                    mode = 0o600
            except FileNotFoundError:
                mode = 0o600
            os.chmod(temporary, mode)
            with os.fdopen(fd, 'w', encoding='utf-8', newline='') as stream:
                fd = None
                writer(stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            return
        except OSError as e:
            if e.errno != errno.ENOENT or attempt == 2:
                raise
        finally:
            if fd is not None:
                os.close(fd)
            if os.path.exists(temporary):
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass


def write_json(path, data, backup=True):
    _write(path, lambda stream: json.dump(data, stream))
    if backup:
        _backup(path)


def write_lines(path, lines):
    _write(path, lambda stream: stream.writelines(lines))
    _backup(path)


def _backup(path):
    """Last-known-good copy beside the store, for load paths to recover a
    truncated or wrecked main file from. Cleaners rarely target '.bak'; the
    rename-race row above already covers the targeted '.tmp' pattern."""
    if os.path.basename(path) == ".env":
        return  # secrets keep a single on-disk location
    try:
        shutil.copyfile(path, path + '.bak')
    except OSError:
        pass  # backup is best-effort; the main write already succeeded
