"""Deduplicate bounded background work without waiting under a registry lock."""

import time
from concurrent.futures import Future

_MISSING = object()


def _hung(future, max_age, now):
    """True when a *running* job has exceeded max_age.

    Queue time does not count: a job still waiting for a pool worker
    (``_rems_started`` is None, stamped only when ``run()`` begins) is
    not hung no matter how long it queued — evicting it would run the
    same work twice. A foreign future with no stamps at all gets its
    clock started now rather than being treated as young forever.
    """
    if future.done() or max_age is None:
        return False
    started = getattr(future, "_rems_started", _MISSING)
    if started is _MISSING:
        if getattr(future, "_rems_reserved", _MISSING) is _MISSING:
            future._rems_started = now
        return False
    return started is not None and now - started >= max_age


def submit_shared(pool, pending, lock, key, function, *, max_pending=None,
                  max_age=600):
    future, _created = submit_shared_info(
        pool, pending, lock, key, function,
        max_pending=max_pending, max_age=max_age)
    return future


def submit_shared_info(pool, pending, lock, key, function, *,
                       max_pending=None, max_age=600):
    """(shared Future, created_by_this_call); Future is None when
    optional background work is full. `created` lets a foreground caller
    jump its own queued job inline and publish the result into the
    shared Future, so the queued copy becomes a no-op instead of a
    second decode.

    The registry slot is reserved with a placeholder Future under ``lock``;
    ``pool.submit`` itself runs *outside* the lock, so an inline/synchronous
    executor (or a pool whose submit blocks when full) never executes
    ``function`` while the registry lock is held, and ``function`` may safely
    re-enter ``submit_shared`` for the same key (it gets the in-flight
    placeholder back). Foreground work omits the cap.

    A non-positive cap rejects optional work, as before. If ``pool.submit``
    raises, the reservation is removed and the exception propagates, so the
    key is never wedged by a job that never started. A job still running
    ``max_age`` seconds after it *started* (queue time excluded) is treated
    as hung: before the cap check, every hung slot — not just this key's —
    is swept, so hung jobs under other keys cannot wedge the cap forever.
    Evicted futures are cancelled only after ``lock`` is released:
    ``cancel()`` runs done-callbacks synchronously, and those callbacks
    take ``lock``, which deadlocks a plain (non-reentrant) registry lock.
    """
    if max_age is not None:
        try:
            max_age = float(max_age)
        except (TypeError, ValueError):
            max_age = 600
        if max_age != max_age or max_age <= 0:
            max_age = 600
    if max_pending is not None:
        try:
            max_pending = int(max_pending)
        except (TypeError, ValueError):
            max_pending = 0
    evicted = []
    with lock:
        future = pending.get(key)
        if future is not None and not _hung(future, max_age,
                                            time.monotonic()):
            return future, False  # done, queued, or young: share it
        now = time.monotonic()
        for other_key, other in list(pending.items()):
            if _hung(other, max_age, now):
                # Hung job: evict the slot so the key and the pending cap
                # are not wedged forever. The old job cannot be killed,
                # but its done-callback is identity-checked and will not
                # pop the replacement.
                pending.pop(other_key, None)
                evicted.append(other)
        if max_pending is not None and len(pending) >= max_pending:
            future = None
        else:
            future = Future()
            # reservation and start are separate stamps: only the start
            # stamp (set in run()) feeds the hung check
            future._rems_reserved = now
            future._rems_started = None
            pending[key] = future

    for old in evicted:
        old.cancel()  # outside the lock: callbacks take it (see above)
    if future is None:
        return None, False

    def finished(completed):
        with lock:
            if pending.get(key) is completed:
                pending.pop(key, None)

    future.add_done_callback(finished)

    def run():
        # A creator that jumped its job inline publishes the result
        # into this Future itself; the queued copy then no-ops here
        # instead of decoding twice. set_running_or_notify_cancel
        # raises (not False) on a finished future, hence the guard.
        if future.done():
            return
        try:
            if not future.set_running_or_notify_cancel():
                return
        except RuntimeError:
            return
        future._rems_started = time.monotonic()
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
    return future, True
