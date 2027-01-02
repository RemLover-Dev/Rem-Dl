# Folder-watch policy adapted/ported from ImageGlass (commit
# 14efc11), source/ImageGlass.Lib/Common/Photoing/Manager/
# PhotoManager_FileWatcher.cs. https://github.com/d2phap/ImageGlass
# Copyright (C) 2010-2027 DUONG DIEU PHAP
# Copyright (C) 2026 Hanekawa and Lord AM (RemLover-Dev) (modifications)
#
# This file is free software under the GNU General Public License
# v3.0 only. See LICENSE / THIRD_PARTY_NOTICES.md.
# SPDX-License-Identifier: GPL-3.0-only
#
# Modifications: ported from C# to Python, 2026-12-31. ImageGlass
# hooks OS filesystem notifications; Rem-Dl is headless/Docker too,
# so the same policy (300 ms debounce/coalesce, rename = delete+add
# with old paths reported, external edit invalidates cached thumbs,
# excluded subtrees never re-added) runs over polling snapshots —
# no watchdog dependency, works on network mounts where inotify/
# ReadDirectoryChanges silently drop events.
"""Polling folder watcher with ImageGlass coalescing policy.

snapshot(root) -> {relpath: (size, mtime_ns, inode)} for supported
files; diff(old, new) -> events; FolderWatcher polls on a thread,
debounces bursts (a download writing 200 files is one event batch,
not 200 rescans), and calls on_events(events) once per batch.
Events: {"added": [...], "removed": [...], "changed": [...],
"renamed": [(old, new), ...]} with paths relative to root. A rename
is also reported through removed/added semantics by callers that
only care about membership; `renamed` pairs are matched by
(size, mtime_ns) identity (inode when available) so cache entries
can move instead of regenerating."""
import os
import threading
import time

DEBOUNCE_MS = 300  # ImageGlass ScheduleBatch debounce


def snapshot(root, extensions=None, excluded=None):
    """{relpath: (size, mtime_ns, inode)} under root, recursively.
    `excluded(relpath)` mirrors ImageGlass IsExcludedFile: a file in
    an excluded subfolder is never reported, so the watcher cannot
    re-add what the library scan deliberately skipped."""
    out = {}
    root = os.fspath(root)
    if extensions is not None:
        extensions = {"." + str(e).lower().lstrip(".") for e in extensions}
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root)
        if excluded is not None:
            dirnames[:] = [d for d in dirnames if not excluded(
                d if rel_dir == "." else os.path.join(rel_dir, d))]
        for name in filenames:
            if extensions is not None and os.path.splitext(
                    name)[1].lower() not in extensions:
                continue
            rel = name if rel_dir == "." else os.path.join(rel_dir, name)
            if excluded is not None and excluded(rel):
                continue
            try:
                st = os.stat(os.path.join(dirpath, name))
            except OSError:
                continue  # vanished mid-walk; next poll settles it
            out[rel] = (st.st_size, st.st_mtime_ns, st.st_ino)
    return out


def diff(old, new):
    """Coalesced change set between two snapshots."""
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    changed = sorted(p for p in set(old) & set(new) if old[p] != new[p])
    # Rename pairing: a removed and an added file with the same
    # identity are one rename, not a delete plus a fresh download.
    # Inode is exact where the filesystem provides it; (size,
    # mtime_ns) is the fallback and must be unambiguous on both sides.
    renamed = []
    by_inode = {}
    for path in removed:
        if old[path][2]:
            by_inode.setdefault(old[path][2], []).append(path)
    added_by_inode = {}
    for path in added:
        if new[path][2]:
            added_by_inode.setdefault(new[path][2], []).append(path)
    still_added, still_removed = [], list(removed)
    for path in added:
        inode = new[path][2]
        # Pair only when the inode is unique on BOTH sides: one
        # removed file plus two added hardlinks sharing its inode is
        # ambiguous (which link is the rename?) and pairing the
        # first then re-pairing the second crashed on remove().
        if inode and len(by_inode.get(inode, ())) == 1 \
                and len(added_by_inode.get(inode, ())) == 1:
            old_path = by_inode[inode][0]
            renamed.append((old_path, path))
            still_removed.remove(old_path)
        else:
            still_added.append(path)
    if still_added and still_removed:
        def identity(snap, p):
            return snap[p][0], snap[p][1]
        removed_ids = {}
        for p in still_removed:
            removed_ids.setdefault(identity(old, p), []).append(p)
        added_ids = {}
        for p in still_added:
            added_ids.setdefault(identity(new, p), []).append(p)
        paired_added, paired_removed = set(), set()
        for key, olds in removed_ids.items():
            news = added_ids.get(key, [])
            if len(olds) == 1 and len(news) == 1:
                renamed.append((olds[0], news[0]))
                paired_removed.add(olds[0])
                paired_added.add(news[0])
        still_added = [p for p in still_added if p not in paired_added]
        still_removed = [p for p in still_removed
                         if p not in paired_removed]
    # Old identity (mtime_ns, size) per changed/removed/renamed-old
    # path so cache eviction works after the file is gone/changed.
    stats = {p: (old[p][1], old[p][0])
             for p in changed + still_removed +
             [o for o, _n in renamed] if p in old}
    return {"added": still_added, "removed": still_removed,
            "changed": changed, "renamed": sorted(renamed),
            "stats": stats}


def has_events(events):
    return any(events[k] for k in ("added", "removed", "changed", "renamed"))


class FolderWatcher:
    """Poll `root` every `interval` seconds; after a change, wait for
    a DEBOUNCE_MS quiet window (burst coalescing) before delivering
    one batch. `on_events(events, root)` runs on the watcher thread;
    exceptions are swallowed so a bad callback cannot kill watching.
    The first snapshot is the baseline and fires nothing."""

    def __init__(self, root, on_events, interval=5.0, extensions=None,
                 excluded=None, debounce_ms=DEBOUNCE_MS):
        self.root = os.fspath(root)
        self.on_events = on_events
        try:
            _iv = float(interval)
        except (TypeError, ValueError):
            _iv = 5.0
        self.interval = max(0.05, min(3600.0, _iv)) \
            if _iv == _iv else 5.0
        self.extensions = extensions
        self.excluded = excluded
        self.debounce = max(0, debounce_ms) / 1000.0
        self._stop = threading.Event()
        self._thread = None
        self._snap = None
        # _lifecycle serializes start/stop decisions; _poll_lock
        # serializes snapshot/diff/baseline updates so a manual
        # poll_once cannot interleave with the watcher thread and
        # double-deliver (or swallow) a batch. Callbacks always run
        # outside _poll_lock.
        self._lifecycle = threading.Lock()
        self._poll_lock = threading.Lock()

    def poll_once(self):
        """One poll; returns the delivered events or None. Split out
        so tests (and a manual "check now") need no thread/timing."""
        with self._poll_lock:
            snap = snapshot(self.root, self.extensions, self.excluded)
            if self._snap is None:
                self._snap = snap
                return None
            events = diff(self._snap, snap)
            self._snap = snap
        if not has_events(events):
            return None
        try:
            self.on_events(events, self.root)
        except Exception:
            pass
        return events

    def _run(self, stop):
        self.poll_once()  # baseline
        pending_since = None
        while not stop.wait(self.interval):
            with self._poll_lock:
                snap = snapshot(self.root, self.extensions, self.excluded)
                if self._snap is None:
                    self._snap = snap
                    continue
                if snap == self._snap:
                    deliver = pending_since is not None and \
                        time.monotonic() - pending_since >= self.debounce
                    events = None
                else:
                    if pending_since is None:
                        pending_since = time.monotonic()
                    deliver = time.monotonic() - pending_since >= self.debounce
                    events = diff(self._snap, snap) if deliver else None
                    if deliver:
                        self._snap = snap
            if not deliver:
                continue
            pending_since = None
            if events is None:
                # Quiet again with a pending burst: the snapshot
                # settled back to baseline, nothing to deliver.
                continue
            if has_events(events):
                try:
                    self.on_events(events, self.root)
                except Exception:
                    pass

    def start(self):
        """Start (or restart) polling. Idempotent while running; a
        restart first joins the stopping thread — _stop was never
        cleared, so a restarted watcher exited immediately, and
        clearing it under a still-live old thread would double-poll."""
        while True:
            with self._lifecycle:
                thread = self._thread
                if thread is not None and thread.is_alive():
                    if not self._stop.is_set():
                        return self  # already running
                    stopping = thread
                else:
                    stopping = None
                    self._stop = threading.Event()
                    with self._poll_lock:
                        self._snap = None  # fresh baseline on (re)start
                    self._thread = threading.Thread(
                        target=self._run, args=(self._stop,),
                        name="folder-watch", daemon=True)
                    self._thread.start()
                    return self
            # A stop is in flight but its thread has not exited (slow
            # snapshot/callback): wait it out rather than polling
            # twice. Join outside the lock so stop() can proceed.
            stopping.join()

    def stop(self):
        with self._lifecycle:
            self._stop.set()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=self.interval + 1)
        with self._lifecycle:
            if self._thread is thread and \
                    (thread is None or not thread.is_alive()):
                self._thread = None
        return self
