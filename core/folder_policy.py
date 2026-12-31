"""One-time migration to the folder naming policy.

New downloads already land under the policy (`folder_component` in
core.shared: underscores become spaces, and the first letter at the start of a
name or directly after a space, '-' or '(' is capitalised). Existing installs
were downloaded with the old naming, so this module retitles the tree they
already have and rewrites the stored paths to match, otherwise every gallery
thumbnail would point at a folder that no longer exists.

It runs automatically at startup so a user receiving this update needs no
manual step, and it is safe to run twice:

  * a marker file next to the database makes a repeat run a no-op;
  * every rename is derived from the on-disk name, so an interrupted run can
    simply be rerun — a half-renamed tree converges instead of compounding;
  * nothing is ever deleted. When two folders want the same name the contents
    are merged and a file whose name already exists in the target is renamed
    with a numeric suffix, so both survive; nothing is overwritten. This is
    Hanekawa's folder-merge rule (2026-12-30): never silently delete a
    file, keep filename duplicates with a suffix — but duplicate *images*
    (same picture, per the dedup algorithm) are still deleted, keeping the
    larger copy, exactly as download-time dedup does.

Only the app's own download root is touched, never an arbitrary folder a user
points the app at — renaming unrelated trees is not something this should do
behind their back. The full old->new mapping is written next to the database so
the whole operation stays reversible.
"""
import json
import os
import re
import shutil
import sqlite3

from core.gallery_store import DATABASE_DIR, GALLERY_DB_FILE
from core.privacy import print_redacted

MARKER_FILE = os.path.join(DATABASE_DIR, ".folder_policy_v2")
MAPPING_FILE = os.path.join(DATABASE_DIR, "folder_rename_map.json")
# a table's path column to retitle
_PATH_TABLES = ("gallery", "image_history")
# app-owned directories that must keep their exact names
_INTERNAL_DIRS = {"__pycache__"}


def _is_internal_dir(name):
    return name.startswith(".") or name in _INTERNAL_DIRS


def _policy_component(name, folder_component):
    return name if _is_internal_dir(name) else folder_component(name)


def _has_symlink_component(root, rel):
    """True when any component of root/rel is a symlink (or rel escapes root)."""
    cur = root
    for part in rel.split("/"):
        if part in ("", ".", ".."):
            return True
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            return True
    return False


def _scan(root):
    """Every directory under root, as '/'-separated paths relative to it.

    Symlinked directories are neither listed nor descended into: renaming or
    merging through a link would move files outside the download root.
    """
    found = []
    for dirpath, dirnames, _ in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if not _is_internal_dir(d)
                       and not os.path.islink(os.path.join(dirpath, d))]
        for d in dirnames:
            found.append(os.path.relpath(os.path.join(dirpath, d), root).replace(os.sep, "/"))
    return found


def _name_taken(path):
    """True when path's name is occupied in its directory, case-insensitively.

    lexists alone misses a case-only clash on a case-sensitive filesystem
    (``Photo.jpg`` next to ``photo.jpg``), and that tree breaks the moment it
    lands on Windows or a case-insensitive macOS volume — suffix it now.
    """
    if os.path.lexists(path):  # a dangling symlink still occupies the name
        return True
    parent, name = os.path.split(path)
    try:
        siblings = os.listdir(parent or ".")
    except OSError:
        return False
    folded = name.casefold()
    return any(s.casefold() == folded for s in siblings)


def _unique_path(path):
    """First free ``name (n).ext`` variant of path (n from 2), deterministic."""
    if not _name_taken(path):
        return path
    base, ext = os.path.splitext(path)
    n = 2
    while True:
        candidate = f"{base} ({n}){ext}"
        if not _name_taken(candidate):
            return candidate
        n += 1


def _move_no_clobber(src, dst):
    """Move src to dst, failing instead of overwriting if dst appears.

    shutil.move/os.rename silently replace an existing destination on
    POSIX, so a name checked free a moment earlier could still clobber a
    file that landed in between. Link-then-unlink (or an O_EXCL copy
    across filesystems) makes the destination creation itself the check:
    FileExistsError means someone else won the name, caller picks the
    next suffix. Symlinks are recreated as links, never followed.
    """
    if os.path.islink(src):
        os.symlink(os.readlink(src), dst)  # raises FileExistsError if taken
        os.unlink(src)
        return
    try:
        os.link(src, dst)
    except FileExistsError:
        raise
    except OSError:
        # cross-device, or a filesystem without hardlinks: exclusive copy
        fd = os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
                shutil.copyfileobj(inp, out, 1024 * 1024)
                out.flush()
                # durable before the source unlink below: a crash
                # between copy and flush lost both copies
                os.fsync(out.fileno())
            shutil.copystat(src, dst)
        except BaseException:
            try:
                os.unlink(dst)  # only the partial copy we just created
            except OSError:
                pass
            raise
    os.unlink(src)


def _clash_candidates(target, name):
    """Existing files in target that own name or a suffixed variant of it."""
    stem, ext = os.path.splitext(name)
    pattern = re.compile(
        re.escape(stem) + r"( \(\d+\))?" + re.escape(ext) + r"\Z", re.IGNORECASE)
    try:
        siblings = sorted(os.listdir(target))
    except OSError:
        return []
    return [os.path.join(target, s) for s in siblings
            if pattern.match(s)
            and os.path.isfile(os.path.join(target, s))
            and not os.path.islink(os.path.join(target, s))]


def _duplicate_survivor(incoming, target, name):
    """Existing clash file that is the same image as incoming, else None.

    Same dedup judgement as download time: byte-identical always counts;
    otherwise the perceptual signature must pass _is_full_duplicate.
    Animated files only dedupe byte-identically (first-frame signatures
    false-match different animations). Anything unreadable/non-image is
    not a duplicate — when in doubt, keep both.
    """
    from core.dedup_store import (
        _is_full_duplicate, compute_signature, hash_file, is_animated)

    candidates = _clash_candidates(target, name)
    if not candidates or os.path.islink(incoming):
        return None
    try:
        incoming_size = os.path.getsize(incoming)
    except OSError:
        return None
    incoming_hash = None
    incoming_sig = None
    for candidate in candidates:
        try:
            if os.path.getsize(candidate) == incoming_size:
                if incoming_hash is None:
                    incoming_hash = hash_file(incoming)["sha256"]
                if hash_file(candidate)["sha256"] == incoming_hash:
                    return candidate
        except OSError:
            continue
        if is_animated(incoming) or is_animated(candidate):
            continue
        try:
            if incoming_sig is None:
                incoming_sig = compute_signature(incoming)
            if _is_full_duplicate(incoming_sig, compute_signature(candidate)):
                return candidate
        except Exception:
            continue  # not a readable image: keep both, suffix decides
    return None


def _merge_dir(src, dst):
    """Move everything under src into dst, then drop the emptied src.

    A file whose name already exists in dst is renamed with a numeric suffix
    rather than overwritten — two different downloads sharing a name are both
    wanted. The one deletion: an incoming file that is a duplicate *image*
    of a clash candidate is deduped away (larger copy survives, as at
    download time), and its recorded move points at the survivor so stored
    DB paths follow it instead of dangling.

    Returns (moved, kept, failed, deduped, moves): ``kept`` counts
    clash-renamed files, ``failed`` counts entries left behind in src (src
    itself is removed only when fully emptied — leftovers are never
    rmtree'd away), and ``moves`` lists (src_path, dst_path) for every
    file moved or deduped so stored DB paths follow the real final names.
    """
    if os.path.islink(src) or os.path.islink(dst):
        raise OSError(f"refusing to merge through a symlink: {src} -> {dst}")
    moved = kept = failed = deduped = 0
    moves = []
    # rel dir -> actual target dir; a subdir whose name is taken by a file
    # merges into a suffixed sibling instead of failing the whole subtree
    dir_map = {".": dst}
    for dirpath, dirnames, filenames in os.walk(src):
        dirnames.sort()
        rel = os.path.relpath(dirpath, src)
        target = dir_map[rel]
        try:
            os.makedirs(target, exist_ok=True)
        except OSError:
            failed += len(filenames)
            dirnames[:] = []
            continue
        for name in list(dirnames):
            s_dir = os.path.join(dirpath, name)
            child_rel = name if rel == "." else os.path.join(rel, name)
            if os.path.islink(s_dir):
                # os.walk does not descend into symlinked dirs; move the
                # link itself across instead of deleting it with src
                dirnames.remove(name)
                d_link = _unique_path(os.path.join(target, name))
                try:
                    _move_no_clobber(s_dir, d_link)
                except OSError:
                    failed += 1
                    continue
                kept += d_link != os.path.join(target, name)
                moved += 1
                moves.append((s_dir, d_link))
            else:
                child_target = os.path.join(target, name)
                # isdir() follows links, so a symlink-to-dir target would
                # be adopted as the merge destination and files would move
                # outside the download root — suffix it like a file clash
                if os.path.islink(child_target) or (
                        os.path.lexists(child_target)
                        and not os.path.isdir(child_target)):
                    child_target = _unique_path(child_target)
                    kept += 1
                dir_map[child_rel] = child_target
        for name in sorted(filenames):
            s = os.path.join(dirpath, name)
            plain = os.path.join(target, name)
            if _name_taken(plain):
                survivor = _duplicate_survivor(s, target, name)
                if survivor is not None:
                    try:
                        from core.dedup_store import (
                            image_quality, is_larger, sizes_comparable)
                        if is_larger(image_quality(s), image_quality(survivor),
                                     sizes_comparable(s, survivor)):
                            # larger copy wins the survivor's name; the
                            # smaller file is the one deleted, via a temp
                            # name so a failure mid-swap loses neither
                            tmp = _unique_path(survivor + ".rems-dedup-tmp")
                            os.rename(survivor, tmp)
                            try:
                                _move_no_clobber(s, survivor)
                            except BaseException:
                                os.rename(tmp, survivor)
                                raise
                            os.unlink(tmp)
                        else:
                            os.unlink(s)
                    except OSError:
                        failed += 1
                        continue
                    deduped += 1
                    moves.append((s, survivor))
                    continue
            d = _unique_path(plain)
            while True:
                try:
                    _move_no_clobber(s, d)
                    break
                except FileExistsError:
                    d = _unique_path(d)  # lost the race for that name; next suffix
                except OSError:
                    failed += 1
                    d = None
                    break
            if d is None:
                continue
            kept += d != plain
            moved += 1
            moves.append((s, d))
    if not failed:
        # remove only directories that are actually empty, deepest first;
        # anything that appeared (or was left) in src stays put for retry
        for dirpath, _dirnames, _filenames in os.walk(src, topdown=False):
            try:
                os.rmdir(dirpath)
            except OSError:
                failed += 1
    return moved, kept, failed, deduped, moves


def _rename_tree(root, folder_component):
    dirs = _scan(root)
    # deepest first: renaming a parent first would strand its children's
    # paths; name order within a depth keeps clash suffixes deterministic
    todo = sorted(
        ((d, "/".join(_policy_component(p, folder_component) for p in d.split("/"))) for d in dirs),
        key=lambda kv: (-kv[0].count("/"), kv[0]))
    todo = [(old, new) for old, new in todo if old != new]

    # The mapping is what makes this reversible, so it must record the
    # pre-rename names — building it from a post-rename scan yields an
    # identity map and the originals are unrecoverable. Write it before
    # touching anything, and never overwrite entries from an earlier
    # (interrupted) run: those hold the true originals.
    mapping = {}
    try:
        with open(MAPPING_FILE, encoding="utf-8") as fh:
            prior = json.load(fh)
        if isinstance(prior, dict):
            mapping = {str(k): str(v) for k, v in prior.items()}
    except (OSError, ValueError):
        pass
    for old, new in todo:
        mapping.setdefault(old, new)
    try:
        os.makedirs(DATABASE_DIR, exist_ok=True)
        # atomic: a crash mid-write must not truncate the only record
        # of the pre-rename names (reversibility depends on it)
        from core.atomic_io import write_json
        write_json(MAPPING_FILE, mapping, backup=False)
    except OSError:
        pass

    renamed = merged = kept = skipped = deduped = 0
    # actual file moves, '/'-relative to root: old stored path -> final path.
    # A clash-renamed file's final name cannot be derived from the policy, so
    # the DB retitle must follow this map or the row lands on the other file.
    moves = {}

    def _rel(path):
        return os.path.relpath(path, root).replace(os.sep, "/")

    def _record(pairs):
        for s, d in pairs:
            s_rel, d_rel = _rel(s), _rel(d)
            for key, val in list(moves.items()):
                if val == s_rel:      # moved again by a parent merge/rename
                    moves[key] = d_rel
            moves.setdefault(s_rel, d_rel)

    def _record_dir_rename(old_rel, new_rel):
        for key, val in list(moves.items()):
            if val == old_rel or val.startswith(old_rel + "/"):
                moves[key] = new_rel + val[len(old_rel):]

    for old, new in todo:
        src, dst = os.path.join(root, old), os.path.join(root, new)
        if not os.path.isdir(src):
            skipped += 1          # a parent merge already moved it, or it was deleted
            continue
        if _has_symlink_component(root, old) or _has_symlink_component(root, new):
            skipped += 1          # never rename/merge through a link out of root
            continue
        try:
            # deepest-first means the new parent may not exist yet; create it
            # so the rename has somewhere to land (it gets merged in below when
            # the parent's own turn comes round)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.exists(dst):
                if os.path.normcase(os.path.abspath(src)) == os.path.normcase(os.path.abspath(dst)):
                    tmp_dst = _unique_path(f"{src}__rems_tmp_{os.getpid()}")
                    os.rename(src, tmp_dst)
                    os.rename(tmp_dst, dst)
                    _record_dir_rename(old, new)
                    renamed += 1
                else:
                    _moved, clash_kept, failed, clash_deduped, pairs = \
                        _merge_dir(src, dst)
                    _record(pairs)
                    kept += clash_kept
                    deduped += clash_deduped
                    merged += 1
                    if failed:
                        # leftovers stay in src; no marker, retry next start.
                        # Files that did move are recorded above, so their
                        # stored paths still follow them this run.
                        skipped += 1
            else:
                os.rename(src, dst)
                _record_dir_rename(old, new)
                renamed += 1
        except OSError:
            # the folder is not going anywhere on this filesystem; leave it and
            # its stored path exactly as they are rather than half-doing it
            skipped += 1

    return renamed, merged, kept, skipped, deduped, moves


def _retitle_paths(root, folder_component, moves=None):
    """Rewrite every stored path by retitling its directory components.

    Derived from the stored path itself, not from what the rename run happened
    to touch, so it is correct whether a folder was renamed in this run or an
    earlier interrupted one. The exception is ``moves`` (actual file moves
    from this run): a clash-renamed file's suffixed final name cannot be
    derived, and deriving it would point the row at the *other* file that
    already owned the plain name — so recorded moves win.
    """
    moves = moves or {}
    if not os.path.exists(GALLERY_DB_FILE):
        return 0, 0

    con = sqlite3.connect(GALLERY_DB_FILE, timeout=30.0)
    try:
        con.execute("PRAGMA busy_timeout=30000")
        rewritten = unresolved = 0
        present = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        for table in _PATH_TABLES:
            if table not in present:
                continue
            columns = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
            rows = con.execute(
                f"SELECT rowid, filepath FROM {table} WHERE filepath IS NOT NULL").fetchall()
            updates = []
            for rowid, filepath in rows:
                if filepath in moves:
                    final = moves[filepath]
                    if (os.path.isfile(os.path.join(root, *final.split("/")))
                            and not os.path.exists(os.path.join(root, *filepath.split("/")))):
                        if final != filepath:
                            updates.append((final, rowid))
                    else:
                        unresolved += 1
                    continue
                parts = filepath.split("/")
                if len(parts) < 2:
                    continue
                *dirs, filename = parts  # len(parts) >= 2: dirs non-empty
                if _is_internal_dir(dirs[0]):
                    continue
                new_parts = [_policy_component(d, folder_component) for d in dirs] + [filename]
                new_path = "/".join(new_parts)
                if new_path != filepath:
                    # the rename pass can skip a directory (locked file,
                    # permissions): rewriting the row anyway would strand it
                    # at a path that does not exist, and the next rescan
                    # prunes every entry whose file is missing. Leave the
                    # row at its (still-valid) old path instead.
                    # Retitle only when the file itself actually moved:
                    # the new file must exist and the old one must be gone.
                    # A merely-existing new directory (created for a sibling
                    # rename, or the merge target of a different folder)
                    # would point the row at the wrong file.
                    if (os.path.isfile(os.path.join(root, *new_parts))
                            and not os.path.exists(os.path.join(root, *parts))):
                        updates.append((new_path, rowid))
                    else:
                        unresolved += 1
                elif not os.path.exists(os.path.join(root, new_path)):
                    unresolved += 1
            if updates:
                if "filename" in columns:
                    # a clash suffix changes the basename; filename must
                    # follow or dedup/delete-by-filename aim at the twin
                    con.executemany(
                        f"UPDATE {table} SET filepath = ?, filename = ? WHERE rowid = ?",
                        [(p, p.rsplit("/", 1)[-1], r) for p, r in updates])
                else:
                    con.executemany(
                        f"UPDATE {table} SET filepath = ? WHERE rowid = ?", updates)
                con.commit()
                rewritten += len(updates)
        return rewritten, unresolved
    finally:
        con.close()


def migrate_folder_policy(root, force=False):
    """Retitle root's folder tree and the paths stored for it. No-op if the
    marker is present. Returns True when it ran."""
    if not force and os.path.exists(MARKER_FILE):
        return False
    if not os.path.isdir(root):
        # nothing downloaded yet; new folders are born under the policy anyway
        _touch_marker()
        return False

    # local import: core.shared imports other things at module scope and this
    # module is pulled in from the app's startup path
    from core.shared import folder_component

    # the gallery store migrates gallery.json into SQLite on first use; force
    # that here so rows that only exist in the JSON get retitled too. If it
    # refuses to open we must not write the marker — otherwise those rows would
    # be born with old paths after the chance to retitle them has gone.
    try:
        from core.gallery_store import get_store
        get_store()
    except Exception as exc:  # noqa: BLE001 — retry next start rather than strand rows
        print_redacted(f"Folder policy migration deferred (gallery store not ready): {exc}")
        return False

    try:
        renamed, merged, kept, skipped, deduped, moves = \
            _rename_tree(root, folder_component)
        rewritten, unresolved = _retitle_paths(root, folder_component, moves)
    except Exception as exc:  # noqa: BLE001 — one bad folder must never block app startup
        print_redacted(f"Folder policy migration failed (will retry next start): {exc}")
        return False

    # Only mark done when nothing was skipped: a skipped folder (locked,
    # symlink, permissions) must be retried next start, not stranded in the
    # old naming forever. Unresolved rows alone (files deleted before the
    # update) do not block the marker — they will never resolve.
    if not skipped:
        _touch_marker()
    if renamed or merged or rewritten:
        print_redacted(f"Folder naming policy applied: {renamed} folders renamed, "
              f"{merged} merged ({kept} name clashes renamed, "
              f"{deduped} duplicate images removed), "
              f"{rewritten} stored paths retitled, {skipped} skipped.")
        if unresolved:
            print_redacted(f"  {unresolved} stored paths still point at files that are not "
                  f"on disk (deleted before this update) — left untouched.")
    return True


def _touch_marker():
    try:
        os.makedirs(DATABASE_DIR, exist_ok=True)
        with open(MARKER_FILE, "w", encoding="utf-8") as fh:
            fh.write("folder naming policy v2\n")
    except OSError:
        pass
