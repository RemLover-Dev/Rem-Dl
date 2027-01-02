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
import json
import os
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


def run_media_python(task, args, timeout=180, mem_mb=3072, fsize_mb=700):
    """Run a PIL job in a --media-worker child. args must be JSON-safe.
    Returns the worker's result dict, or None on any failure.
    Callers must not decode the same untrusted file in-process on
    None unless inprocess_decode_allowed() (explicit opt-in)."""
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
