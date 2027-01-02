"""Reusable media sandbox: every decode/re-encode of untrusted files
(ffmpeg/ffprobe, gallery-dl, and PIL jobs via --media-worker) runs in a
disposable child process with OS resource limits, never in this server
process. A native decoder bug then crashes the child, not the app.

Limits are applied by a tiny launcher that sets rlimits and execs the
real command (same PID, so timeout/kill semantics are unchanged):
RLIMIT_CPU caps CPU-seconds, RLIMIT_AS caps virtual memory, RLIMIT_FSIZE
caps any single output file. POSIX only; on Windows the child still runs
separate (no rlimits available without Job Objects).
"""
import atexit
import itertools
import json
import os
import queue as _queue
import threading
import time
import shutil
import signal
import subprocess
import sys


# Children decode untrusted files / fetch with gallery-dl: they must
# not inherit the server's environment, which holds REMS_ACCESS_TOKEN,
# site API keys and proxy credentials. Allowlist only what the tools
# need to run (paths, temp, locale, TLS trust store, Windows system
# dirs). Proxy variables are NOT inherited — a caller that needs a
# proxy passes it explicitly (zerochan puts it in gallery-dl's config
# file instead of argv/env).
_CHILD_ENV_KEYS = frozenset({
    "PATH", "HOME", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL",
    "LC_CTYPE", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE", "PYTHONHOME", "PYTHONUTF8",
    "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LOCALAPPDATA",
    "APPDATA", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
})


def child_env(extra=None):
    """Allowlisted environment for a sandbox/JXL child process.

    ``extra`` is an explicit overlay for the rare caller that must add
    a variable; it never re-adds the full parent environment."""
    env = {k: v for k, v in os.environ.items()
           if k.upper() in _CHILD_ENV_KEYS}
    if extra:
        for k, v in dict(extra).items():
            if isinstance(k, str) and isinstance(v, str) \
                    and "\x00" not in k and "\x00" not in v and "=" not in k:
                env[k] = v
    return env


def inprocess_decode_allowed():
    """Explicit operator opt-in for decoding untrusted media in the
    server process when the sandbox child fails/times out. Same env
    as the cycle-10 pixel-cap gate; default is refuse, because a
    child killed by a hostile file must not hand that file to PIL
    in-process."""
    return os.environ.get("REM_DL_ALLOW_INPROCESS_DECODE", "").strip().lower() in (
        "1", "true", "yes", "on")


def _rlimit_wrap(argv, cpu_s, mem_bytes, fsize_bytes):
    if os.name != "posix" or not argv:
        return argv
    if getattr(sys, "frozen", False):
        # sys.executable is the frozen app binary, not a Python
        # interpreter: [app, "-c", code] would relaunch the app (or
        # fail), never set rlimits. Run the child unwrapped instead
        # of broken; it is still a separate process.
        return argv
    cpu_s = max(1, int(cpu_s))
    code = (
        "import resource,os,sys\n"
        # no core dumps: a hostile-file crash must not write a multi-GB
        # core (with inherited env secrets) to disk
        "resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n"
        f"resource.setrlimit(resource.RLIMIT_CPU, ({cpu_s}, {cpu_s}))\n"
        f"resource.setrlimit(resource.RLIMIT_AS, ({int(mem_bytes)}, {int(mem_bytes)}))\n"
    )
    if fsize_bytes:
        code += f"resource.setrlimit(resource.RLIMIT_FSIZE, ({int(fsize_bytes)}, {int(fsize_bytes)}))\n"
    code += "os.execvp(sys.argv[1], sys.argv[1:])\n"
    return [sys.executable, "-c", code, *argv]


_ALLOWED_EXECUTABLES = {"ffmpeg", "ffprobe", "gallery-dl"}


def _validate_argv(argv):
    """Validate argv and return it with argv[0] rebuilt from the
    allowlist: only ffmpeg/ffprobe/gallery-dl (bare name or a path
    whose basename matches, .exe tolerated) or this interpreter/app
    binary itself may be executed. The returned executable token is
    a fixed string from the allowlist (or sys.executable), never the
    caller's raw string."""
    if isinstance(argv, (str, bytes)) or not argv:
        raise ValueError("media argv must be a non-empty list")
    for a in argv:
        if not isinstance(a, (str, os.PathLike)):
            raise ValueError("media argv elements must be strings/paths")
        if isinstance(a, str) and "\x00" in a:
            raise ValueError("media argv element contains NUL")
        # newline in a filename is legal and list-form exec makes it safe
    exe = os.fspath(argv[0])
    if exe == sys.executable:
        return [sys.executable, *argv[1:]]
    base = os.path.basename(exe).lower()
    if base.endswith(".exe"):
        base = base[:-4]
    for allowed in _ALLOWED_EXECUTABLES:
        if base == allowed:
            # Rebuild from the allowlisted name resolved on PATH, so
            # the executed token is never caller-controlled text.
            return [shutil.which(allowed) or allowed, *argv[1:]]
    raise ValueError("media executable not in allowlist: %r" % (base,))


def kill_media_tree(proc):
    """Kill a media child and every descendant it spawned.

    POSIX children start in their own session, so killpg reaches
    grandchildren (ffmpeg helpers, gallery-dl subprocesses) that a
    plain proc.kill() would orphan. Windows children start in a new
    process group; taskkill /T walks the tree."""
    if proc.returncode is not None:
        return  # leader reaped: its pid/pgid may already be reused
    try:
        if os.name == "posix":
            # kill the group even when the leader exited unreaped: the
            # usual timeout cause is a grandchild holding the pipe, and
            # an unreaped leader's pid cannot have been reused yet
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                if proc.poll() is None:
                    proc.kill()
        elif os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, timeout=10, check=False, env=child_env(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError, OSError,
            subprocess.SubprocessError):
        try:
            proc.kill()
        except OSError:
            pass


def _spawn_kwargs(kwargs):
    kwargs.pop("shell", None)  # never: argv is list-form exec
    # executable= would bypass the argv allowlist entirely;
    # preexec_fn/pass_fds hand the child parent state/fds
    for banned in ("executable", "preexec_fn", "pass_fds"):
        kwargs.pop(banned, None)
    kwargs["close_fds"] = True
    # scrubbed environment, always: a caller-passed env is treated as
    # an explicit overlay on the allowlist, never a full replacement
    # that could smuggle the parent's secrets back in
    kwargs["env"] = child_env(kwargs.pop("env", None))
    if os.name == "posix":
        # forced, not setdefault: killpg must target the child's group,
        # never the server's own
        kwargs["start_new_session"] = True
    elif os.name == "nt":
        kwargs.setdefault(
            "creationflags",
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return kwargs


def _clamp_limits(timeout, mem_mb, fsize_mb, cpu_s):
    def _num(v, lo, hi, default):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return default
        return default if v != v else max(lo, min(hi, v))
    timeout = _num(timeout, 1, 3600, 120)
    mem_mb = int(_num(mem_mb, 64, 16384, 3072))
    fsize_mb = int(_num(fsize_mb, 1, 8192, 700)) if fsize_mb else None
    cpu_s = _num(cpu_s, 1, 3600, timeout) if cpu_s else None
    return timeout, mem_mb, fsize_mb, cpu_s


def run_media(argv, timeout=120, mem_mb=3072, fsize_mb=None, cpu_s=None, **kwargs):
    """subprocess.run with sandbox limits. Same return type/params.

    Callers pass fixed binaries (ffmpeg/ffprobe/gallery-dl/worker exe)
    plus _decode_gate-validated paths; execution is list-form execvp,
    never a shell. On timeout the whole process group/tree is killed
    before TimeoutExpired propagates, so grandchildren are not
    orphaned."""
    argv = _validate_argv(argv)
    timeout, mem_mb, fsize_mb, cpu_s = _clamp_limits(
        120 if timeout is None else timeout, mem_mb, fsize_mb, cpu_s)
    check = kwargs.pop("check", False)
    input_data = kwargs.pop("input", None)
    capture = kwargs.pop("capture_output", False)
    if capture:
        kwargs.setdefault("stdout", subprocess.PIPE)
        kwargs.setdefault("stderr", subprocess.PIPE)
    if input_data is not None:
        kwargs.setdefault("stdin", subprocess.PIPE)
    proc = subprocess.Popen(
        _rlimit_wrap(argv, cpu_s or timeout, mem_mb << 20,
                     (fsize_mb << 20) if fsize_mb else None),
        **_spawn_kwargs(kwargs))
    try:
        stdout, stderr = proc.communicate(input_data, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        kill_media_tree(proc)
        try:
            stdout, stderr = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            kill_media_tree(proc)
            proc.wait()
            stdout, stderr = None, None
        raise subprocess.TimeoutExpired(
            proc.args, timeout, output=stdout, stderr=stderr) from exc
    except BaseException:
        # KeyboardInterrupt / bad stdin type: the child is in its own
        # session, so nothing else will stop it
        kill_media_tree(proc)
        proc.wait()
        raise
    result = subprocess.CompletedProcess(
        proc.args, proc.returncode, stdout, stderr)
    if check:
        result.check_returncode()
    return result


def popen_media(argv, timeout=600, mem_mb=3072, fsize_mb=None, cpu_s=None, **kwargs):
    """subprocess.Popen with sandbox limits (streaming callers).

    The child leads its own session/process group; streaming callers
    that time out must call kill_media_tree(proc), not proc.kill(),
    so descendants are not orphaned."""
    argv = _validate_argv(argv)
    timeout, mem_mb, fsize_mb, cpu_s = _clamp_limits(
        600 if timeout is None else timeout, mem_mb, fsize_mb, cpu_s)
    return subprocess.Popen(
        _rlimit_wrap(argv, cpu_s or timeout, mem_mb << 20,
                     (fsize_mb << 20) if fsize_mb else None),
        **_spawn_kwargs(kwargs))


def _worker_argv(task):
    if getattr(sys, "frozen", False):
        return [sys.executable, "--media-worker", task]
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return [sys.executable, os.path.join(root, "Rems_Dl.py"), "--media-worker", task]


# --- persistent embed pool -------------------------------------------------
# Metadata embed for the pure byte-injection formats (jpg/png/webp/gif/
# mp4/webm/mov/avi/mkv) is pure-Python head-parse + copy-through: no
# native decoder runs. Spawning a disposable child per file cost
# ~0.5-1s of interpreter+app import for ~ms of work, so those jobs go
# to a small pool of long-lived children running the same
# write_image_metadata. Posture kept: scrubbed allowlist env (spawned
# once, never updated), same RLIMIT_AS/RLIMIT_FSIZE, same per-job wall
# timeout enforced by the parent with a process-group kill, recycle
# after N jobs (bounds cumulative state/CPU), crash/timeout discards
# the child and returns None exactly like the one-shot path (caller
# fallback decides). Deltas, stated plainly: RLIMIT_CPU is cumulative
# per process, so the pool child gets a recycle-window CPU budget
# instead of a per-job one (the wall timeout still bounds each job);
# and a child serves up to N files instead of one — acceptable only
# because no native code parses the file. JXL embed (JXL pipeline)
# and every decode task keep the disposable one-shot child. Frozen
# builds keep one-shot too (sys.executable is the app, not Python).
# REM_DL_NO_EMBED_POOL=1 disables the pool.
_EMBED_POOL_IDLE_MAX = 4
_EMBED_POOL_RECYCLE = 64
_EMBED_POOL_CPU_S = 600
_EMBED_POOL_EXTS = frozenset({
    ".jpg", ".jpeg", ".png", ".webp", ".gif",
    ".mp4", ".webm", ".mov", ".avi", ".mkv"})
_EMBED_LOOP_CODE = (
    "import sys, json\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from core.shared import write_image_metadata\n"
    "for line in sys.stdin:\n"
    "    job = None\n"
    "    try:\n"
    "        job = json.loads(line)\n"
    "        a = job['args']\n"
    "        write_image_metadata(a['filepath'], a['tags_list'], a['artists'],"
    " a['site'], a.get('characters'), a.get('copyrights'),"
    " a.get('metadata_tags'), a.get('outfits'), a.get('groups'),"
    " a.get('hair'), a.get('eyes'), extra_sites=a.get('extra_sites'))\n"
    "        out = {'ok': True, 'id': job['id']}\n"
    "    except Exception as exc:\n"
    "        out = {'ok': False, 'error': str(exc),"
    " 'id': job.get('id') if isinstance(job, dict) else None}\n"
    "    sys.stdout.write(json.dumps(out) + '\\n')\n"
    "    sys.stdout.flush()\n"
)
_embed_pool_idle = []
_embed_pool_lock = threading.Lock()
_embed_job_ids = itertools.count(1)


class _EmbedChild:
    __slots__ = ("proc", "lines", "jobs")

    def __init__(self, proc):
        self.proc = proc
        self.lines = _queue.Queue()
        self.jobs = 0

        def _reader():
            try:
                for line in proc.stdout:
                    self.lines.put(line)
            except Exception:
                pass
            self.lines.put(None)  # EOF: child died/exited

        threading.Thread(target=_reader, daemon=True,
                         name="embed-pool-reader").start()


def _spawn_embed_child(mem_mb, fsize_mb):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    argv = _validate_argv([sys.executable, "-c", _EMBED_LOOP_CODE, root])
    proc = subprocess.Popen(
        _rlimit_wrap(argv, _EMBED_POOL_CPU_S, mem_mb << 20,
                     (fsize_mb << 20) if fsize_mb else None),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, bufsize=1,
        **_spawn_kwargs({}))
    return _EmbedChild(proc)


def _close_embed_child(child):
    try:
        if child.proc.stdin:
            child.proc.stdin.close()
    except Exception:
        pass
    try:
        child.proc.wait(timeout=2)
    except Exception:
        kill_media_tree(child.proc)
        try:
            child.proc.wait(timeout=5)
        except Exception:
            pass


def _embed_pool_eligible(args):
    if getattr(sys, "frozen", False):
        return False
    if os.environ.get("REM_DL_NO_EMBED_POOL", "").strip() in ("1", "true", "yes"):
        return False
    filepath = args.get("filepath") if isinstance(args, dict) else None
    if not isinstance(filepath, str):
        return False
    return os.path.splitext(filepath)[1].lower() in _EMBED_POOL_EXTS


def _run_embed_pooled(args, timeout, mem_mb, fsize_mb):
    """(handled, result): handled=False only when no child could be
    spawned (caller falls through to the one-shot path); a job that
    ran and failed/timed out/crashed returns (True, None), matching
    run_media_python's failure contract."""
    with _embed_pool_lock:
        child = _embed_pool_idle.pop() if _embed_pool_idle else None
    if child is not None and child.proc.poll() is not None:
        child = None  # died while idle: respawn below
    if child is None:
        try:
            child = _spawn_embed_child(mem_mb, fsize_mb)
        except Exception:
            return False, None
    job_id = next(_embed_job_ids)
    result = None
    try:
        child.proc.stdin.write(
            json.dumps({"id": job_id, "args": args}) + "\n")
        child.proc.stdin.flush()
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("embed pool job timed out")
            line = child.lines.get(timeout=remaining)
            if line is None:
                raise EOFError("embed pool child exited")
            try:
                parsed = json.loads(line)
            except Exception:
                continue  # stray diagnostic print from the child
            if isinstance(parsed, dict) and parsed.get("id") == job_id \
                    and "ok" in parsed:
                result = parsed
                break
    except Exception:
        kill_media_tree(child.proc)
        try:
            child.proc.wait(timeout=5)
        except Exception:
            pass
        return True, None
    child.jobs += 1
    if child.jobs >= _EMBED_POOL_RECYCLE or child.proc.poll() is not None:
        _close_embed_child(child)
    else:
        with _embed_pool_lock:
            if len(_embed_pool_idle) < _EMBED_POOL_IDLE_MAX:
                _embed_pool_idle.append(child)
                child = None
        if child is not None:
            _close_embed_child(child)
    return True, result


@atexit.register
def _shutdown_embed_pool():
    with _embed_pool_lock:
        idle = _embed_pool_idle[:]
        _embed_pool_idle.clear()
    for child in idle:
        _close_embed_child(child)


def run_media_python(task, args, timeout=180, mem_mb=3072, fsize_mb=700):
    """Run a PIL job in a --media-worker child. args must be JSON-safe.
    Returns the worker's result dict, or None on any failure.
    Callers must not decode the same untrusted file in-process on
    None unless inprocess_decode_allowed() (explicit opt-in)."""
    if task == "embed" and _embed_pool_eligible(args):
        handled, result = _run_embed_pooled(
            args, timeout or 180, mem_mb, fsize_mb)
        if handled:
            return result if isinstance(result, dict) else None
    try:
        proc = run_media(
            _worker_argv(task), timeout=timeout, mem_mb=mem_mb, fsize_mb=fsize_mb,
            input=json.dumps(args), capture_output=True, text=True)
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    out = None
    # last JSON-object line wins: a warning printed after the result
    # must not turn a good result into a fallback
    for line in reversed((proc.stdout or "").strip().splitlines()):
        try:
            parsed = json.loads(line)
        except Exception:
            continue
        if isinstance(parsed, dict) and "ok" in parsed:
            out = parsed
            break
    return out if isinstance(out, dict) else None
