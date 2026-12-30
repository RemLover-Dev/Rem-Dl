"""submit_shared: dedup, cap, no submit-under-lock, no wedged keys."""
import threading
from concurrent.futures import ThreadPoolExecutor

from core.jobs import submit_shared


class InlinePool:
    """Executor that runs work synchronously inside submit()."""

    def submit(self, fn, *args):
        fn(*args)


def test_inline_executor_reentry_gets_inflight_future():
    pending, lock = {}, threading.Lock()  # plain Lock: no RLock required
    seen = []

    def work(key):
        # Re-entering for the same key must not deadlock or resubmit.
        seen.append(submit_shared(InlinePool(), pending, lock, key, work))
        return key.upper()

    future = submit_shared(InlinePool(), pending, lock, "a", work)
    assert future.result(timeout=5) == "A"
    assert seen == [future]
    assert pending == {}  # slot released on completion


def test_dedup_and_cap():
    pending, lock = {}, threading.Lock()
    gate = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = submit_shared(pool, pending, lock, "x",
                              lambda k: (gate.wait(5), k)[1], max_pending=1)
        assert submit_shared(pool, pending, lock, "x",
                             lambda k: k, max_pending=1) is first
        assert submit_shared(pool, pending, lock, "y",
                             lambda k: k, max_pending=1) is None
        gate.set()
        assert first.result(timeout=5) == "x"


def test_submit_failure_unwedges_key():
    pending, lock = {}, threading.Lock()

    class BrokenPool:
        def submit(self, fn, *args):
            raise RuntimeError("pool shut down")

    try:
        submit_shared(BrokenPool(), pending, lock, "k", lambda k: k)
    except RuntimeError:
        pass
    else:  # pragma: no cover
        raise AssertionError("submit failure must propagate")
    assert pending == {}
    # The same key can be submitted again afterwards.
    future = submit_shared(InlinePool(), pending, lock, "k", lambda k: k + "!")
    assert future.result(timeout=5) == "k!"


def test_exception_propagates_and_releases_slot():
    pending, lock = {}, threading.Lock()

    def boom(key):
        raise ValueError(key)

    future = submit_shared(InlinePool(), pending, lock, "e", boom)
    try:
        future.result(timeout=5)
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("worker exception must propagate")
    assert pending == {}


def test_hung_job_evicted_after_max_age():
    import time as _time
    from concurrent.futures import Future

    pool = InlinePool()
    pending, lock = {}, threading.Lock()
    hung = Future()
    hung._rems_started = _time.monotonic() - 10_000
    pending["k"] = hung
    fut = submit_shared(pool, pending, lock, "k", lambda key: "fresh",
                        max_age=600)
    assert fut is not hung
    assert fut.result(timeout=5) == "fresh"
    assert "k" not in pending  # replacement cleaned up after itself


def test_young_job_not_evicted():
    import time as _time
    from concurrent.futures import Future

    pool = InlinePool()
    pending, lock = {}, threading.Lock()
    young = Future()
    young._rems_started = _time.monotonic()
    pending["k"] = young
    assert submit_shared(pool, pending, lock, "k",
                         lambda key: "x", max_age=600) is young


def _hung_future():
    import time as _time
    from concurrent.futures import Future

    hung = Future()
    hung._rems_started = _time.monotonic() - 10_000
    return hung


def test_hung_other_key_swept_before_cap_check():
    """Hung jobs under other keys must not wedge the pending cap."""
    pending, lock = {}, threading.Lock()
    hung = _hung_future()
    pending["hung"] = hung
    fut = submit_shared(InlinePool(), pending, lock, "new",
                        lambda key: "fresh", max_pending=1, max_age=600)
    assert fut is not None
    assert fut.result(timeout=5) == "fresh"
    assert hung.cancelled()
    assert pending == {}


def test_queue_time_does_not_count_as_hung():
    """The hung clock starts when run() begins, not at reservation."""
    import time as _time

    pending, lock = {}, threading.Lock()
    queued = []

    class CapturingPool:
        def submit(self, fn, *args):
            queued.append(fn)

    future = submit_shared(CapturingPool(), pending, lock, "k",
                           lambda key: "done", max_age=600)
    assert future._rems_started is None  # reserved, not started
    # simulate a very long queue wait
    future._rems_reserved = _time.monotonic() - 10_000
    assert submit_shared(CapturingPool(), pending, lock, "k",
                         lambda key: "dupe", max_age=600) is future
    assert len(queued) == 1  # never resubmitted
    queued[0]()  # worker finally picks it up
    assert future.result(timeout=5) == "done"
    assert _time.monotonic() - future._rems_started < 60


def test_eviction_cancel_runs_outside_registry_lock():
    """cancel() fires done-callbacks synchronously; those take the
    registry lock, so cancelling under a plain Lock would deadlock."""
    pending, lock = {}, threading.Lock()
    hung = _hung_future()
    acquired = []

    def callback(_future):
        got = lock.acquire(timeout=2)
        acquired.append(got)
        if got:
            lock.release()

    hung.add_done_callback(callback)
    pending["hung"] = hung
    fut = submit_shared(InlinePool(), pending, lock, "new",
                        lambda key: "fresh", max_pending=1, max_age=600)
    assert fut.result(timeout=5) == "fresh"
    assert acquired == [True]


def test_thumb_route_waits_with_timeout():
    from pathlib import Path

    entry = (Path(__file__).resolve().parent.parent
             / "Rems_Dl.py").read_text(encoding="utf-8")
    thumb = entry.split("def gallery_thumb")[1].split("\n@app.route")[0]
    assert "job.result(timeout=30)" in thumb
    assert "job.result()" not in thumb
