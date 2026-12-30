"""Deduplicate bounded background work without waiting under a registry lock."""

import time
from concurrent.futures import Future


def submit_shared(pool, pending, lock, key, function, *, max_pending=None,
                  max_age=600):
    """Return the shared Future, or None when optional background work is full.

    The registry slot is reserved with a placeholder Future under ``lock``;
    ``pool.submit`` itself runs *outside* the lock, so an inline/synchronous
    executor (or a pool whose submit blocks when full) never executes
    ``function`` while the registry lock is held, and ``function`` may safely
    re-enter ``submit_shared`` for the same key (it gets the in-flight
    placeholder back). Foreground work omits the cap.

    A non-positive cap rejects optional work, as before. If ``pool.submit``
    raises, the reservation is removed and the exception propagates, so the
    key is never wedged by a job that never started. A job still
    unfinished after ``max_age`` seconds is treated as hung: its slot
    is evicted on the next submit for the same key.
    """
    with lock:
        future = pending.get(key)
        if future is not None:
            if future.done():
                return future  # result ready; callback cleans the slot
            started = getattr(future, "_rems_started", None)
            if started is None:
                # Foreign future without a stamp: start its clock now
                # rather than treating it as young forever.
                future._rems_started = time.monotonic()
                return future
            if max_age is None or time.monotonic() - started < max_age:
                return future
            # Hung (or finished-but-not-cleaned) job: evict the slot so
            # the key and the pending cap are not wedged forever. The
            # old job cannot be killed, but its done-callback is
            # identity-checked and will not pop the replacement.
            pending.pop(key, None)
            future.cancel()
        if max_pending is not None and len(pending) >= max_pending:
            return None
        future = Future()
        future._rems_started = time.monotonic()
        pending[key] = future

    def finished(completed):
        with lock:
            if pending.get(key) is completed:
                pending.pop(key, None)

    future.add_done_callback(finished)

    def run():
        if not future.set_running_or_notify_cancel():
            return
        try:
            result = function(key)
        except BaseException as exc:  # noqa: BLE001 - mirror Future semantics
            future.set_exception(exc)
        else:
            future.set_result(result)

    try:
        pool.submit(run)
    except BaseException:
        with lock:
            if pending.get(key) is future:
                pending.pop(key, None)
        if not future.done():
            future.cancel()
        raise
    return future
