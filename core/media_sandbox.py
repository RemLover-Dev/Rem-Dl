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
import subprocess
import sys


def _rlimit_wrap(argv, cpu_s, mem_bytes, fsize_bytes):
    if os.name != "posix" or not argv:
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


def run_media(argv, timeout=120, mem_mb=3072, fsize_mb=None, cpu_s=None, **kwargs):
    """subprocess.run with sandbox limits. Same return type/params.

    Callers pass fixed binaries (ffmpeg/ffprobe/gallery-dl/worker exe)
    plus _decode_gate-validated paths; execution is list-form execvp,
    never a shell."""
    _validate_argv(argv)
    if os.name == "posix":
        kwargs.setdefault("start_new_session", True)
    check = kwargs.pop("check", False)
    # codeql[py/command-line-injection]
    return subprocess.run(
        _rlimit_wrap(argv, cpu_s or timeout, mem_mb << 20,
                     (fsize_mb << 20) if fsize_mb else None),
        timeout=timeout, check=check, **kwargs)


def popen_media(argv, timeout=600, mem_mb=3072, fsize_mb=None, cpu_s=None, **kwargs):
    """subprocess.Popen with sandbox limits (streaming callers)."""
    _validate_argv(argv)
    if os.name == "posix":
        kwargs.setdefault("start_new_session", True)
    # codeql[py/command-line-injection]
    return subprocess.Popen(
        _rlimit_wrap(argv, cpu_s or timeout, mem_mb << 20,
                     (fsize_mb << 20) if fsize_mb else None),
        **kwargs)


def _worker_argv(task):
    if getattr(sys, "frozen", False):
        return [sys.executable, "--media-worker", task]
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return [sys.executable, os.path.join(root, "Rems_Dl.py"), "--media-worker", task]


def run_media_python(task, args, timeout=180, mem_mb=3072, fsize_mb=700):
    """Run a PIL job in a --media-worker child. args must be JSON-safe.
    Returns the worker's result dict, or None on any failure (caller
    falls back to in-process behavior)."""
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
