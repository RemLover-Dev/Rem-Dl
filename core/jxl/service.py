"""Bounded parallel conversion queue; cancellation owns staging and native process."""
import atexit
import copy
import hashlib
import importlib.util
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

from werkzeug.security import safe_join

from core.atomic_io import install_no_clobber
from core.jxl import progress as jxl_progress
from core.media_sandbox import child_env
from core.runtime_paths import resource_root

ENCODE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp'}
MAX_FILES = 100000


def _kill_tree(process):
    """Kill the worker and any encoder child it spawned (same process group)."""
    if os.name != 'nt':
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            process.kill()
    else:
        subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       env=child_env(),
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=False)
        if process.poll() is None:
            process.kill()
    process.wait()



def file_hash(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def file_version(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _copy_windows_creation_time(source, target):
    """Copy the native creation timestamp without treating Unix ctime as birth."""
    if sys.platform != 'win32':
        return
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    pointer = ctypes.POINTER(wintypes.FILETIME)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.GetFileTime.argtypes = [wintypes.HANDLE, pointer, pointer, pointer]
    kernel.GetFileTime.restype = wintypes.BOOL
    kernel.SetFileTime.argtypes = [wintypes.HANDLE, pointer, pointer, pointer]
    kernel.SetFileTime.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    invalid = ctypes.c_void_p(-1).value
    handles = []
    try:
        for path, access in ((source, 0x80), (target, 0x100)):
            handle = kernel.CreateFileW(str(path), access, 7, None, 3, 0x80, None)
            if handle == invalid:
                raise ctypes.WinError(ctypes.get_last_error())
            handles.append(handle)
        created = wintypes.FILETIME()
        if not kernel.GetFileTime(handles[0], ctypes.byref(created), None, None):
            raise ctypes.WinError(ctypes.get_last_error())
        if not kernel.SetFileTime(handles[1], ctypes.byref(created), None, None):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        for handle in reversed(handles):
            kernel.CloseHandle(handle)


def preserve_file_dates(source, target, original_stat):
    # Gallery rescans and entries without downloaded_at use mtime. Capture it
    # before hashing/decoding, and apply only after all output metadata writes.
    os.utime(target, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    if os.name == 'nt':
        _copy_windows_creation_time(source, target)


_file_locks = {}
_file_locks_guard = threading.Lock()


class _FileLock:
    """Refcounted per-path lock. Auto-convert (download hook) and a
    manual Lab job can encode the same file at once; without this
    their commits interleaved — install, verify, unlink — and one
    could unlink/verify against the other's half-swapped state.
    Serializing the commit makes the loser re-check the source
    version afterwards and keep the winner's output."""

    def __init__(self, path):
        self.key = os.path.normcase(os.path.abspath(str(path)))
        self.lock = None

    def __enter__(self):
        with _file_locks_guard:
            entry = _file_locks.get(self.key)
            if entry is None:
                entry = _file_locks[self.key] = [threading.RLock(), 0]
            entry[1] += 1
            self.lock = entry[0]
        self.lock.acquire()
        return self

    def __exit__(self, *exc):
        self.lock.release()
        with _file_locks_guard:
            entry = _file_locks.get(self.key)
            if entry is not None:
                entry[1] -= 1
                if entry[1] <= 0:
                    del _file_locks[self.key]
        return False


def commit_replacement(source, staged, name, source_hash, preview_directory, relocate=None):
    """Publish verified bytes before unlinking input; undo index/file on failure."""
    with _FileLock(source):
        return _commit_replacement_locked(
            source, staged, name, source_hash, preview_directory, relocate)


def _commit_replacement_locked(source, staged, name, source_hash, preview_directory, relocate=None):
    from core import shared
    if source.is_symlink():
        raise ValueError('Source became a symbolic link; original retained')
    original_stat = source.stat()
    version = file_version(source)
    if file_hash(source) != source_hash:
        raise ValueError('Source changed during conversion; original retained')
    if file_version(source) != version:
        raise ValueError('Source changed during conversion; original retained')
    metadata = shared.read_image_metadata(str(source))
    target = None
    undo = None
    snapshot = Path(preview_directory) / ('original' + source.suffix)
    try:
        target = install_no_clobber(staged, source.parent, name)
        if os.path.getsize(target) != os.path.getsize(staged):
            raise ValueError('Installed file verification failed; original retained')
        if not os.path.samefile(target, staged) and file_hash(target) != file_hash(staged):
            raise ValueError('Installed file verification failed; original retained')
        if shared.read_image_metadata(str(target)) != metadata:
            raise ValueError('Installed tag/category verification failed; original retained')
        preserve_file_dates(source, target, original_stat)
        with target.open('r+b') as stream:
            os.fsync(stream.fileno())
        if os.name != 'nt':
            descriptor = None
            try:
                descriptor = os.open(source.parent, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
                os.fsync(descriptor)
            except OSError:
                pass
            finally:
                if descriptor is not None:
                    os.close(descriptor)
        if source.is_symlink() or file_version(source) != version:
            raise ValueError('Source changed before replacement; original retained')
        # A bounded, temporary comparison snapshot, never an output directory.
        try:
            os.link(source, snapshot)
        except OSError:
            shutil.copy2(source, snapshot)
        if not os.path.samefile(source, snapshot) and file_hash(snapshot) != source_hash:
            raise ValueError('Comparison snapshot differs; original retained')
        # Hard-linking the snapshot bumps source ctime; re-read the version
        # before relocate and rely on stat identity for the final check.
        version = file_version(source)
        if relocate:
            undo = relocate(source, target)
        if source.is_symlink() or file_version(source) != version:
            raise ValueError('Source changed before replacement; original retained')
        source.unlink()
        return target, snapshot
    except BaseException:
        if undo:
            undo()
        if target is not None:
            target.unlink(missing_ok=True)
        snapshot.unlink(missing_ok=True)
        raise


class JxlService:
    def __init__(self, master_folder, changed=None, replaced=None):
        self.master_folder, self.changed, self.replaced = master_folder, changed, replaced
        self.preview_work = None
        self.lock = threading.RLock()
        self.cancel_event = threading.Event()
        self.job: dict[str, Any] = {}
        self.thread = None
        # picker grants, least-recently-used first: a set evicted an
        # arbitrary grant at the cap, possibly the one just picked
        self.grants = OrderedDict()
        self.walk_errors = []
        atexit.register(self.close)

    def available(self):
        try:
            return importlib.util.find_spec('pillow_jxl') is not None
        except (ImportError, ValueError):
            return False

    def allow_selection(self, path):
        with self.lock:
            grant = str(Path(path).resolve())
            self.grants[grant] = None
            self.grants.move_to_end(grant)
            while len(self.grants) > 32:
                self.grants.popitem(last=False)  # evict LRU, not arbitrary

    def allowed_path(self, value):
        if not isinstance(value, str) or not value.strip() or '\x00' in value:
            raise ValueError('Choose an image or folder first')
        roots = [Path(self.master_folder()).resolve()]
        with self.lock:
            roots += [Path(p) for p in self.grants]
        # Lexical containment barrier BEFORE any filesystem call on the
        # user-supplied path (bare startswith is CodeQL's barrier; a
        # helper call is not). Symlink escapes are caught by the
        # resolved-path recheck below.
        lexical = os.path.abspath(os.path.expanduser(value))
        # safe_join rebuild from a trusted root: the resolved path
        # is constructed, never the raw user string.
        joined = None
        for root in roots:
            root_str = str(root).rstrip(os.sep)
            if os.path.normcase(lexical) == os.path.normcase(root_str) or \
                    os.path.normcase(lexical).startswith(
                        os.path.normcase(root_str) + os.sep):
                rel = os.path.relpath(lexical, root_str)
                candidate = safe_join(root_str, *rel.split(os.sep))
                if candidate is not None:
                    joined = candidate
                    break
        if joined is None:
            raise ValueError('Choose a path in the gallery, or use the desktop picker to select another location')
        path = Path(joined).resolve(strict=True)
        # bare startswith is CodeQL's containment barrier (a helper call is not);
        # negative-guard form mirroring the gallery routes in Rems_Dl.py
        matched = None
        for root in roots:
            if path == root or str(path).startswith(str(root).rstrip(os.sep) + os.sep):
                matched = root
                break
        if matched is None:
            raise ValueError('Choose a path in the gallery, or use the desktop picker to select another location')
        with self.lock:  # using a grant keeps it alive at the cap
            if str(matched) in self.grants:
                self.grants.move_to_end(str(matched))
        return path

    def snapshot(self):
        with self.lock:
            if not self.job:
                return {'state': 'idle', 'results': []}
            job = copy.deepcopy(self.job)
        now = time.monotonic()
        job['progress'] = sum(jxl_progress.fraction(item['started'], item['eta'], now)
                              for item in job.get('active_progress', []))
        return job

    def start(self, data):
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                raise RuntimeError('A JPEG XL job is already running')
            if not self.available():
                raise ValueError('JPEG XL codec is missing. Install pillow-jxl-plugin in the environment running Rems-Dl, then restart.')
            mode = data.get('mode', 'auto')
            if mode not in ('auto', 'lossless', 'lossy', 'restore'):
                raise ValueError('Unknown conversion mode')
            quality, effort = data.get('quality', 90), data.get('effort', 5)
            if type(quality) is not int or not 1 <= quality <= 99 or type(effort) is not int or not 1 <= effort <= 9:
                raise ValueError('Quality must be 1–99 and effort 1–9')
            if type(data.get('recursive', False)) is not bool:
                raise ValueError('Subfolder selection must be true or false')
            source = self.allowed_path(data.get('path'))
            if not (source.is_file() or source.is_dir()):
                raise ValueError('Choose a regular image file or folder')
            self.clear_preview()
            self.cancel_event.clear()
            self.job = {'id': secrets.token_hex(12), 'state': 'scanning', 'mode': mode,
                        'total': 0, 'completed': 0, 'failed': 0, 'current': '',
                        'input_bytes': 0, 'output_bytes': 0, 'results': [], 'error': None,
                        'path': str(source), 'output': str(source if source.is_dir() else source.parent)}
            self.thread = threading.Thread(target=self.run, args=(source, mode, quality, effort, data.get('recursive', False)), name='rems-jxl', daemon=True)
            self.thread.start()
            return copy.deepcopy(self.job)

    def cancel(self):
        self.cancel_event.set()
        with self.lock:
            if self.job and self.job['state'] in ('scanning', 'running'):
                self.job['state'] = 'cancelling'
        return self.snapshot()

    def discover(self, source, mode, recursive):
        extensions = {'.jxl'} if mode == 'restore' else ENCODE_EXTENSIONS
        if source.is_file():
            if source.suffix.lower() not in extensions:
                raise ValueError('Choose a JXL file to restore' if mode == 'restore' else 'Choose a still PNG, JPG/JPEG or WebP image')
            return [source]
        files = []
        walk_errors = []
        for root, dirs, names in os.walk(
                source, followlinks=False,
                onerror=lambda e: walk_errors.append(str(e))):
            if self.cancel_event.is_set():
                break
            dirs[:] = (sorted(d for d in dirs
                              if not d.startswith('.')
                              and d not in ('JXL output', 'Restored images')
                              and not Path(root, d).is_symlink())
                       if recursive else [])
            for name in sorted(names):
                path = Path(root, name)
                if path.suffix.lower() in extensions and not path.is_symlink() and path.is_file():
                    files.append(path)
                    if len(files) > MAX_FILES:
                        raise ValueError('Select a smaller folder: maximum 100,000 images per job')
        # unreadable subfolders are surfaced on the job, not fatal:
        # converting the readable rest beats converting nothing
        self.walk_errors = walk_errors
        return files

    def command(self, request, response):
        if getattr(sys, 'frozen', False):
            return [sys.executable, '--rems-jxl-worker', str(request), str(response)]
        return [sys.executable, str(Path(resource_root()) / 'Rems_Dl.py'), '--rems-jxl-worker', str(request), str(response)]

    def update_active(self, active):
        with self.lock:
            self.job['active'] = [str(item['path']) for item in active]
            self.job['current'] = self.job['active'][0] if active else ''
            self.job['active_progress'] = [{'started': item['started'], 'eta': item['eta']}
                                           for item in active]

    def record_result(self, path, result):
        with self.lock:
            row = {'source': str(path), **(result['value'] if result['ok'] else {'error': result['error']})}
            self.job['results'].append(row)
            self.job['results'] = self.job['results'][-100:]
            self.job['completed' if result['ok'] else 'failed'] += 1
            if result['ok']:
                self.job['input_bytes'] += row['input_bytes']
                self.job['output_bytes'] += row['output_bytes']

    def launch(self, path, mode, quality, effort, threads, cost, slot, pixels=0, kind='lossless'):
        work = tempfile.TemporaryDirectory(prefix='rems-jxl-')
        try:
            directory = Path(work.name)
            request, response = directory / 'request.json', directory / 'response.json'
            request.write_text(json.dumps({'source': str(path), 'mode': mode, 'quality': quality,
                                          'effort': effort, 'threads': threads}), encoding='utf-8')
            # scrubbed env: the worker decodes untrusted images and must
            # not inherit REMS_ACCESS_TOKEN / API keys from the server
            process = subprocess.Popen(self.command(request, response), stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, env=child_env(),
                                       start_new_session=os.name != 'nt',
                                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            return {'path': path, 'work': work, 'response': response, 'process': process,
                    'started': time.monotonic(), 'cost': cost, 'threads': threads, 'slot': slot,
                    'pixels': pixels, 'kind': kind, 'effort': effort,
                    'eta': jxl_progress.eta_seconds(pixels, kind, effort)}
        except BaseException:
            work.cleanup()
            raise

    def finish(self, item):
        path, process = item['path'], item['process']
        try:
            if process.returncode != 0 or not item['response'].is_file():
                result = {'ok': False, 'error': 'Codec worker stopped or timed out; original kept'}
            else:
                result = json.loads(item['response'].read_text(encoding='utf-8'))
            if result['ok']:
                value = result['value']
                staged = Path(value['output']).resolve()
                if staged.parent != Path(item['work'].name).resolve() or not staged.is_file():
                    raise ValueError('Invalid staged conversion output')
                # Encoding overlaps; final file/index replacement remains serialized.
                with self.lock:
                    if self.cancel_event.is_set():
                        return
                    preview_work = tempfile.TemporaryDirectory(prefix='rems-jxl-compare-', ignore_cleanup_errors=True)
                    try:
                        target, snapshot = commit_replacement(path, staged,
                            value.get('output_name', path.with_suffix('.jxl').name),
                            value['source_sha256'], preview_work.name, self.replaced)
                    except BaseException:
                        preview_work.cleanup()
                        raise
                    self.clear_preview()
                    self.preview_work = preview_work
                    value.update(comparison_source=str(snapshot), comparison_available=True,
                                 replaced=True, output=str(target), token=secrets.token_hex(12))
                    value.pop('source_sha256', None)
                jxl_progress.observe(item.get('kind', 'lossless'), item.get('effort', 5),
                                     time.monotonic() - item['started'], item.get('pixels', 0))
            if not self.cancel_event.is_set() or (result['ok'] and result['value'].get('replaced')):
                self.record_result(path, result)
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.record_result(path, {'ok': False, 'error': str(exc)})
        finally:
            item['work'].cleanup()

    @staticmethod
    def stop_all(active):
        # High-bit-depth workers own FFmpeg children. Stop their process trees,
        # so cancelling never leaves a detached encoder using CPU or temp files.
        for item in active:
            process = item['process']
            if os.name != 'nt':
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            elif process.poll() is None:
                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               env=child_env(),
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=False)
                if process.poll() is None:
                    process.terminate()
        deadline = time.monotonic() + 3
        for item in active:
            try:
                item['process'].wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
        for item in active:
            _kill_tree(item['process'])
            item['work'].cleanup()

    def run(self, source, mode, quality, effort, recursive):
        from core.jxl.cpu import parallel_threads
        from core.jxl.resources import MIB, memory_budget, plan
        active = []
        try:
            files = self.discover(source, mode, recursive)
            if self.walk_errors:
                with self.lock:
                    self.job['error'] = (
                        f"{len(self.walk_errors)} folder(s) could not be read "
                        f"and were skipped: {self.walk_errors[0]}")
            budget = memory_budget()
            allocations = parallel_threads(len(files), budget)
            cpu_total = sum(allocations)
            with self.lock:
                self.job.update(total=len(files), parallel_workers=len(allocations),
                                cpu_threads=cpu_total, memory_budget_bytes=budget, active=[])
                self.job['state'] = 'cancelling' if self.cancel_event.is_set() else 'running'
            if not files and not self.cancel_event.is_set():
                raise ValueError('No supported images found in the selected folder')
            index, waiting = 0, None
            while (index < len(files) or active) and not self.cancel_event.is_set():
                while index < len(files) and len(active) < len(allocations) and not self.cancel_event.is_set():
                    path = files[index]
                    try:
                        if waiting is None:
                            waiting = plan(path, mode, budget)
                        cost, pixels, kind = waiting
                        if cost > budget:
                            raise ValueError(f'Image estimated to need {cost // MIB} MiB exceeds the {budget // MIB} MiB batch memory budget; original kept')
                        # Big rasters, and legacy JXLs with no stored dimensions,
                        # get the whole CPU budget and run alone.
                        exclusive = cost > budget // 2
                        if (exclusive and active) or sum(item['cost'] for item in active) + cost > budget:
                            break
                        used = {item['slot'] for item in active}
                        if any(item['slot'] is None for item in active):
                            break
                        if exclusive:
                            slot = None
                            threads = cpu_total
                        else:
                            slot = next(slot for slot in range(len(allocations)) if slot not in used)
                            threads = allocations[slot]
                        active.append(self.launch(path, mode, quality, effort, threads, cost, slot, pixels, kind))
                        self.update_active(active)
                    except Exception as exc:
                        self.record_result(path, {'ok': False, 'error': str(exc)})
                    index += 1
                    waiting = None
                    if active and active[-1]['slot'] is None:
                        break
                for item in list(active):
                    process = item['process']
                    if process.poll() is None and time.monotonic() - item['started'] > 1800:
                        # kill the whole tree: a hung encoder child must not
                        # outlive its worker and hold the output file open
                        _kill_tree(process)
                    if process.poll() is not None:
                        self.finish(item)
                        active.remove(item)
                        self.update_active(active)
                if active:
                    self.cancel_event.wait(.05)
            self.stop_all(active)
            active.clear()
            with self.lock:
                self.job['state'] = 'cancelled' if self.cancel_event.is_set() else 'done'
                self.job['current'], self.job['active'] = '', []
            if self.changed:
                self.changed()
        except Exception as exc:
            with self.lock:
                self.job['state'], self.job['error'] = 'error', str(exc)
                self.job['current'], self.job['active'] = '', []
        finally:
            self.stop_all(active)

    def result(self, token):
        with self.lock:
            return next((dict(r) for r in (self.job or {}).get('results', []) if r.get('token') == token), None)

    def clear_preview(self):
        if self.preview_work is not None:
            self.preview_work.cleanup()
            self.preview_work = None
        for row in (self.job or {}).get('results', []):
            row['comparison_available'] = False
            row.pop('comparison_source', None)

    def close(self):
        self.cancel_event.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=6)
        if not self.thread or not self.thread.is_alive():
            self.clear_preview()
