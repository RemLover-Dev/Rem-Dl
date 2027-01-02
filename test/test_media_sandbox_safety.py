"""Cycle 17: media sandbox no-fallback + group-kill + frozen launcher.

- Sandbox timeout kills the whole process group/tree, not just the
  direct child (grandchildren must not orphan).
- Frozen POSIX builds must not wrap commands in [app_binary, "-c", ...]
  (sys.executable is the app, not Python).
- In-process decode of untrusted media after sandbox failure is
  opt-in only (REM_DL_ALLOW_INPROCESS_DECODE=1, same env as cycle 10).
"""
import os
import signal
import subprocess
import sys

import pytest

from core import media_sandbox


class _FakeProc:
    def __init__(self, argv, **kwargs):
        self.args = argv
        self.kwargs = kwargs
        self.pid = 424242
        self.returncode = None
        self._calls = 0

    def poll(self):
        return self.returncode

    def communicate(self, input_data=None, timeout=None):
        self._calls += 1
        if self._calls == 1:
            raise subprocess.TimeoutExpired(self.args, timeout)
        self.returncode = -9
        return b"", b""

    def kill(self):
        self.returncode = -9

    # Windows kill path goes through subprocess.run(taskkill...), which
    # uses Popen as a context manager
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_timeout_kills_process_group(monkeypatch):
    killed = {}
    monkeypatch.setattr(media_sandbox.subprocess, "Popen", _FakeProc)
    monkeypatch.setattr(os, "getpgid", lambda pid: pid, raising=False)
    monkeypatch.setattr(
        os, "killpg", lambda pgid, sig: killed.update(pgid=pgid, sig=sig),
        raising=False)
    with pytest.raises(subprocess.TimeoutExpired):
        media_sandbox.run_media(["ffmpeg", "-i", "x"], timeout=5)
    if os.name == "posix":
        assert killed == {"pgid": 424242, "sig": signal.SIGKILL}


def test_frozen_posix_does_not_wrap_with_app_binary(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    argv = ["/app/Rems_Dl", "--media-worker", "thumb"]
    assert media_sandbox._rlimit_wrap(argv, 10, 1 << 30, None) == argv


def test_unfrozen_posix_still_wraps(monkeypatch):
    if os.name != "posix":
        pytest.skip("rlimit wrap is POSIX-only")
    monkeypatch.delattr(sys, "frozen", raising=False)
    wrapped = media_sandbox._rlimit_wrap(["ffmpeg"], 10, 1 << 30, None)
    assert wrapped[0] == sys.executable and wrapped[1] == "-c"
    assert wrapped[-1] == "ffmpeg"


def test_inprocess_decode_opt_in_only(monkeypatch):
    monkeypatch.delenv("REM_DL_ALLOW_INPROCESS_DECODE", raising=False)
    assert media_sandbox.inprocess_decode_allowed() is False
    monkeypatch.setenv("REM_DL_ALLOW_INPROCESS_DECODE", "0")
    assert media_sandbox.inprocess_decode_allowed() is False
    monkeypatch.setenv("REM_DL_ALLOW_INPROCESS_DECODE", "1")
    assert media_sandbox.inprocess_decode_allowed() is True


def test_display_thumb_fallback_gated_on_opt_in():
    # Source pin: both in-process fallbacks check the opt-in first.
    import inspect

    from core import display_thumb

    src = inspect.getsource(display_thumb)
    assert src.count("inprocess_decode_allowed()") >= 2


def test_validate_argv_executable_allowlist():
    import pytest as _pytest

    for bad in (["rm", "-rf", "/"], ["/tmp/evil/ffmpeg2"], ["sh", "-c", "id"]):
        with _pytest.raises(ValueError):
            media_sandbox._validate_argv(bad)
    ok = media_sandbox._validate_argv(["ffmpeg", "-i", "x"])
    assert ok[0].endswith("ffmpeg") or ok[0].endswith("ffmpeg.exe")
    assert media_sandbox._validate_argv([sys.executable, "-m", "gallery_dl"])[0] == sys.executable
