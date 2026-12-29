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
import signal
import subprocess
import sys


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
    code = (
        "import resource,os,sys\n"
        f"resource.setrlimit(resource.RLIMIT_CPU, ({int(cpu_s)}, {int(cpu_s)}))\n"
        f"resource.setrlimit(resource.RLIMIT_AS, ({int(mem_bytes)}, {int(mem_bytes)}))\n"
    )
    if fsize_bytes:
        code += f"resource.setrlimit(resource.RLIMIT_FSIZE, ({int(fsize_bytes)}, {int(fsize_bytes)}))\n"
    code += "os.execvp(sys.argv[1], sys.argv[1:])\n"
    return [sys.executable, "-c", code, *argv]


def _validate_argv(argv):
    for a in argv:
        if isinstance(a, str) and ("\x00" in a or "\n" in a or "\r" in a):
            raise ValueError("media argv element contains NUL/newline")


def kill_media_tree(proc):
    """Kill a media child and every descendant it spawned.

    POSIX children start in their own session, so killpg reaches
    grandchildren (ffmpeg helpers, gallery-dl subprocesses) that a
    plain proc.kill() would orphan. Windows children start in a new
    process group; taskkill /T walks the tree."""
    if proc.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        elif os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, timeout=10,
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
    if os.name == "posix":
        kwargs.setdefault("start_new_session", True)
    elif os.name == "nt":
        kwargs.setdefault(
            "creationflags",
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return kwargs


def run_media(argv, timeout=120, mem_mb=3072, fsize_mb=None, cpu_s=None, **kwargs):
    """subprocess.run with sandbox limits. Same return type/params.

    Callers pass fixed binaries (ffmpeg/ffprobe/gallery-dl/worker exe)
    plus _decode_gate-validated paths; execution is list-form execvp,
    never a shell. On timeout the whole process group/tree is killed
    before TimeoutExpired propagates, so grandchildren are not
    orphaned."""
    _validate_argv(argv)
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
    except subprocess.TimeoutExpired:
        kill_media_tree(proc)
        try:
            stdout, stderr = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            stdout, stderr = None, None
        raise subprocess.TimeoutExpired(
            proc.args, timeout, output=stdout, stderr=stderr)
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
    _validate_argv(argv)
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
    try:
        out = json.loads((proc.stdout or "").strip().splitlines()[-1])
    except Exception:
        return None
    return out if isinstance(out, dict) else None
