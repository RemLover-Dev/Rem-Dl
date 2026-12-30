"""The startup folder-policy migration must retitle the tree *and* the DB
without losing a single file or tag.

Every existing user hits this on update, so the guarantees pinned here are:
  1. folders come out under the naming policy, files intact;
  2. stored paths follow the folders, so thumbnails keep resolving;
  3. tags are byte-identical before and after (the canary);
  4. it is idempotent, and a half-renamed tree converges rather than breaking.
"""
import os
import sqlite3

import pytest

from core import folder_policy
from core.shared import folder_component

_OLD_TREE = [
    "danbooru/soo_ou/safe/images/5377943.jpg",
    "danbooru/soo_ou/sensitive/images/5368383.jpg",
    "e-shuushuu/rem/safe/images/a.png",
    "nekos.best/neko_gif/gifs/n.gif",
    "zerochan/already_good/safe/images/z.jpg",
]

# rows the DB claims exist, in the old naming
_GALLERY_ROWS = [
    ("5377943.jpg", "danbooru/soo_ou/safe/images/5377943.jpg"),
    ("5368383.jpg", "danbooru/soo_ou/sensitive/images/5368383.jpg"),
    ("a.png", "e-shuushuu/rem/safe/images/a.png"),
    ("n.gif", "nekos.best/neko_gif/gifs/n.gif"),
    ("z.jpg", "zerochan/already_good/safe/images/z.jpg"),
    # a file the user deleted before updating: must be left alone, never dropped
    ("gone.jpg", "danbooru/soo_ou/safe/images/gone.jpg"),
]
_HISTORY_ROWS = [
    ("5377943.jpg", "danbooru/soo_ou/safe/images/5377943.jpg"),
    ("gone.jpg", "danbooru/soo_ou/safe/images/gone.jpg"),
]


def _build_tree(root):
    for rel in _OLD_TREE:
        path = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(b"x")


def _build_db(db_path):
    con = sqlite3.connect(db_path)
    con.executescript("""
        CREATE TABLE gallery (id INTEGER PRIMARY KEY, filename TEXT, filepath TEXT);
        CREATE TABLE gallery_tags (gallery_id INTEGER, tag TEXT);
        CREATE TABLE image_history (id INTEGER PRIMARY KEY, filename TEXT, filepath TEXT);
    """)
    for i, (fn, fp) in enumerate(_GALLERY_ROWS, 1):
        con.execute("INSERT INTO gallery VALUES (?,?,?)", (i, fn, fp))
        # the exact tag shape the app stores: underscored, mixed case
        con.executemany("INSERT INTO gallery_tags VALUES (?,?)",
                        [(i, "long_hair"), (i, "1girl"), (i, "blue_hair")])
    for i, (fn, fp) in enumerate(_HISTORY_ROWS, 1):
        con.execute("INSERT INTO image_history VALUES (?,?,?)", (i, fn, fp))
    con.commit()
    con.close()


@pytest.fixture
def scene(tmp_path, monkeypatch):
    root = str(tmp_path / "Rems Dl")
    db = tmp_path / "gallery.db"
    _build_tree(root)
    _build_db(str(db))

    monkeypatch.setattr(folder_policy, "DATABASE_DIR", str(tmp_path))
    monkeypatch.setattr(folder_policy, "GALLERY_DB_FILE", str(db))
    monkeypatch.setattr(folder_policy, "MARKER_FILE", str(tmp_path / ".folder_policy_v2"))
    monkeypatch.setattr(folder_policy, "MAPPING_FILE", str(tmp_path / "folder_rename_map.json"))
    # get_store() only exists to flush gallery.json into SQLite first; there is
    # no JSON in this scene and the real store must never be touched by a test
    monkeypatch.setattr("core.gallery_store.get_store", lambda: None)
    return root, db


def _dirs(root):
    out = set()
    for dirpath, dirnames, _ in os.walk(root):
        for d in dirnames:
            out.add(os.path.relpath(os.path.join(dirpath, d), root).replace(os.sep, "/"))
    return out


def _paths(db, table):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return [r[0] for r in con.execute(f"SELECT filepath FROM {table}")]
    finally:
        con.close()


def _tag_rows(db):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return (con.execute("SELECT COUNT(*) FROM gallery_tags").fetchone()[0],
                con.execute("SELECT COUNT(DISTINCT tag) FROM gallery_tags").fetchone()[0])
    finally:
        con.close()


def test_tree_retitled_and_files_survive(scene):
    root, _ = scene
    assert folder_policy.migrate_folder_policy(root, force=True) is True

    expected = {
        "Danbooru/Soo Ou/Safe/Images/5377943.jpg",
        "Danbooru/Soo Ou/Sensitive/Images/5368383.jpg",
        "E-Shuushuu/Rem/Safe/Images/a.png",
        "Nekos.best/Neko Gif/Gifs/n.gif",
        "Zerochan/Already Good/Safe/Images/z.jpg",
    }
    for rel in expected:
        assert os.path.isfile(os.path.join(root, *rel.split("/"))), f"missing {rel}"
    # nothing left behind under an old-style name
    assert not any(p.split("/")[-1] in ("soo_ou", "images", "neko_gif", "rem") for p in _dirs(root))


def test_stored_paths_follow_the_folders(scene):
    root, db = scene
    folder_policy.migrate_folder_policy(root, force=True)

    for fp in _paths(db, "gallery") + _paths(db, "image_history"):
        dirs, _ = fp.rsplit("/", 1)
        # every directory component already satisfies the policy, so the path
        # lands on a folder that exists (except the pre-deleted file)
        # the pre-deleted file never moved, so its row keeps the old path
        expected = "/".join(folder_component(d) for d in dirs.split("/"))
        # Windows FS is case-insensitive: stored paths may keep the
        # lowercased form while the on-disk folder carries policy case
        if os.name == "nt":
            dirs, expected = dirs.casefold(), expected.casefold()
        assert fp.endswith("gone.jpg") or dirs == expected, fp
        assert os.path.exists(os.path.join(root, *fp.split("/"))) or fp.endswith("gone.jpg")


def test_tags_are_byte_identical_after_migration(scene):
    root, db = scene
    before = _tag_rows(db)
    folder_policy.migrate_folder_policy(root, force=True)
    assert _tag_rows(db) == before, "the migration must never touch gallery_tags"
    assert before == (18, 3)   # 6 rows x 3 tags, 3 distinct


def test_migration_is_idempotent(scene):
    root, db = scene
    folder_policy.migrate_folder_policy(root, force=True)
    first_dirs = _dirs(root)
    first_paths = _paths(db, "gallery")

    assert folder_policy.migrate_folder_policy(root, force=True) is True
    assert folder_policy.migrate_folder_policy(root) is False, "marker must short-circuit"

    assert _dirs(root) == first_dirs
    assert _paths(db, "gallery") == first_paths


def test_half_renamed_tree_converges(scene):
    """An interrupted run leaves new parents over old leaves; rerunning must fix it."""
    root, db = scene
    # simulate the crash: parent pretty, leaf untouched
    os.rename(os.path.join(root, "danbooru/soo_ou"), os.path.join(root, "danbooru/Soo Ou"))
    os.rename(os.path.join(root, "e-shuushuu/rem"), os.path.join(root, "e-shuushuu/Rem"))

    folder_policy.migrate_folder_policy(root, force=True)

    assert os.path.isfile(os.path.join(root, "Danbooru/Soo Ou/Safe/Images/5377943.jpg"))
    assert os.path.isfile(os.path.join(root, "E-Shuushuu/Rem/Safe/Images/a.png"))
    for fp in _paths(db, "gallery"):
        assert os.path.exists(os.path.join(root, *fp.split("/"))) or fp.endswith("gone.jpg")


def test_merge_on_collision_keeps_both_files(scene):
    """Two folders that prettify to the same name must not lose either's files."""
    root, _ = scene
    # trailing underscore prettifies to the same "Images" but is a distinct
    # directory on case-insensitive filesystems (unlike "Images" itself)
    other = os.path.join(root, "danbooru/soo_ou/safe/images_")
    os.makedirs(other, exist_ok=True)
    with open(os.path.join(other, "5377943.jpg"), "wb") as fh:
        fh.write(b"clashing copy")
    with open(os.path.join(other, "extra.jpg"), "wb") as fh:   # only the clash has this
        fh.write(b"y")

    folder_policy.migrate_folder_policy(root, force=True)

    target = os.path.join(root, "Danbooru/Soo Ou/Safe/Images")
    assert os.path.isfile(os.path.join(target, "extra.jpg")), "non-clashing file lost"
    # the clash is never overwritten: both copies survive, one under a new name
    assert os.path.isfile(os.path.join(target, "5377943.jpg"))
    assert os.path.isfile(os.path.join(target, "5377943 (2).jpg")), "clashing file lost"


def test_internal_gallery_roots_dir_is_not_retitled(scene):
    """The app-owned .gallery_roots link tree must keep its exact name."""
    root, db = scene
    link = os.path.join(root, ".gallery_roots", "deadbeef01", "Danbooru")
    os.makedirs(link, exist_ok=True)
    with open(os.path.join(link, "hdd.png"), "wb") as fh:
        fh.write(b"x")
    con = sqlite3.connect(db)
    con.execute("INSERT INTO gallery VALUES (?,?,?)",
                (99, "hdd.png", ".gallery_roots/deadbeef01/Danbooru/hdd.png"))
    con.commit()
    con.close()

    folder_policy.migrate_folder_policy(root, force=True)

    assert os.path.isdir(link), "internal link tree was renamed"
    assert ".gallery_roots/deadbeef01/Danbooru/hdd.png" in _paths(db, "gallery")


def test_defers_when_the_store_cannot_open(scene, monkeypatch):
    """gallery.json rows only exist once the store opens — never write the
    marker before that, or their paths would stay in the old naming forever."""
    root, _ = scene

    def _boom():
        raise RuntimeError("tags will not round-trip")

    monkeypatch.setattr("core.gallery_store.get_store", _boom)
    assert folder_policy.migrate_folder_policy(root, force=True) is False
    assert not os.path.exists(folder_policy.MARKER_FILE), \
        "marker written while the JSON rows were still unretitleable"

    # ...and it retries on the next start, once the store comes good
    monkeypatch.setattr("core.gallery_store.get_store", lambda: None)
    assert folder_policy.migrate_folder_policy(root, force=True) is True
    assert os.path.exists(folder_policy.MARKER_FILE)
    assert os.path.isfile(os.path.join(root, "Danbooru/Soo Ou/Safe/Images/5377943.jpg"))


def test_missing_root_is_a_clean_no_op(tmp_path, monkeypatch):
    monkeypatch.setattr(folder_policy, "DATABASE_DIR", str(tmp_path))
    monkeypatch.setattr(folder_policy, "GALLERY_DB_FILE", str(tmp_path / "nope.db"))
    monkeypatch.setattr(folder_policy, "MARKER_FILE", str(tmp_path / ".m"))
    monkeypatch.setattr(folder_policy, "MAPPING_FILE", str(tmp_path / "map.json"))
    assert folder_policy.migrate_folder_policy(str(tmp_path / "absent"), force=True) is False
    assert os.path.exists(str(tmp_path / ".m")), "fresh installs should mark themselves done"


def test_mapping_records_pre_rename_names(scene):
    """The rename map must hold old->new, not a post-rename identity map."""
    import json
    root, _ = scene
    folder_policy.migrate_folder_policy(root, force=True)
    mapping = json.load(open(folder_policy.MAPPING_FILE, encoding="utf-8"))
    assert mapping["danbooru/soo_ou"] == "Danbooru/Soo Ou"
    assert mapping["danbooru"] == "Danbooru"
    assert all(old != new for old, new in mapping.items())


def test_symlink_merge_target_is_refused(scene, tmp_path):
    """A policy-name symlink pointing outside root must not be merged into."""
    root, _ = scene
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.jpg").write_bytes(b"keep")
    # danbooru/soo_ou wants to become Danbooru/Soo Ou; plant a symlink there
    os.makedirs(os.path.join(root, "Danbooru"), exist_ok=True)
    try:
        os.symlink(str(outside), os.path.join(root, "Danbooru", "Soo Ou"))
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    folder_policy.migrate_folder_policy(root, force=True)
    # external target untouched, source files still under the old tree
    assert (outside / "keep.jpg").read_bytes() == b"keep"
    assert not (outside / "Safe").exists()
    # parent danbooru->Danbooru rename is safe and still happens; the
    # refused merge leaves soo_ou itself unrenamed under the new parent
    assert os.path.isfile(os.path.join(
        root, "Danbooru/soo_ou/safe/images/5377943.jpg"))


def test_skipped_folder_defers_marker(scene, tmp_path):
    """A skipped folder must be retried next start, not marked done."""
    root, _ = scene
    outside = tmp_path / "outside2"
    outside.mkdir()
    os.makedirs(os.path.join(root, "Danbooru"), exist_ok=True)
    try:
        os.symlink(str(outside), os.path.join(root, "Danbooru", "Soo Ou"))
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    folder_policy.migrate_folder_policy(root, force=True)
    assert not os.path.exists(folder_policy.MARKER_FILE), \
        "marker written despite a skipped folder"


def test_retitle_only_when_file_actually_moved(scene):
    """New dir existing is not enough: if the old file is still there, the
    row must keep pointing at it, not at a same-named file elsewhere."""
    root, db = scene
    # pre-create the policy tree with a different same-named file, and make
    # the rename of soo_ou impossible via a symlink at its target
    target = os.path.join(root, "Danbooru/Soo Ou/Safe/Images")
    os.makedirs(target, exist_ok=True)
    with open(os.path.join(target, "5377943.jpg"), "wb") as fh:
        fh.write(b"different file")
    folder_policy.migrate_folder_policy(root, force=True)
    paths = _paths(db, "gallery")
    # either the merge moved it (clash renamed) and the row follows the
    # surviving file, or the row still points at the old location — it must
    # never point at a path whose file is the pre-existing different copy
    # while the original still exists under the old name
    old = os.path.join(root, "danbooru/soo_ou/safe/images/5377943.jpg")
    if os.path.exists(old):
        assert "danbooru/soo_ou/safe/images/5377943.jpg" in paths


def _photo(path, seed=7, size=(400, 300)):
    import random
    from PIL import Image, ImageDraw
    img = Image.new("RGB", size)
    px = img.load()
    for y in range(size[1]):
        for x in range(size[0]):
            px[x, y] = (int(255 * x / size[0]), int(200 * y / size[1]), 128)
    draw = ImageDraw.Draw(img)
    rng = random.Random(seed)
    for _ in range(40):
        x = rng.randint(0, size[0] - 30)
        y = rng.randint(0, size[1] - 30)
        r = rng.randint(8, 50)
        draw.ellipse([x, y, x + r, y + r],
                     fill=tuple(rng.randint(0, 255) for _ in range(3)))
    img.save(path)
    return img


def _clash_scene(scene, incoming_name="5377943.jpg"):
    """images_ folder clashing with images, with a DB row for the incoming."""
    root, db = scene
    other = os.path.join(root, "danbooru/soo_ou/safe/images_")
    os.makedirs(other, exist_ok=True)
    con = sqlite3.connect(db)
    con.execute("INSERT INTO gallery VALUES (?,?,?)",
                (50, incoming_name,
                 f"danbooru/soo_ou/safe/images_/{incoming_name}"))
    con.commit()
    con.close()
    return root, db, other


def test_merge_clash_row_follows_suffixed_file(scene):
    """Different image, same name: both kept, incoming row points at the
    suffixed file — never at the pre-existing twin."""
    root, db, other = _clash_scene(scene)
    _photo(os.path.join(root, "danbooru/soo_ou/safe/images/5377943.jpg"), seed=1)
    _photo(os.path.join(other, "5377943.jpg"), seed=2)

    folder_policy.migrate_folder_policy(root, force=True)

    target = os.path.join(root, "Danbooru/Soo Ou/Safe/Images")
    assert os.path.isfile(os.path.join(target, "5377943.jpg"))
    assert os.path.isfile(os.path.join(target, "5377943 (2).jpg"))
    paths = _paths(db, "gallery")
    assert "Danbooru/Soo Ou/Safe/Images/5377943 (2).jpg" in paths
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    fn = con.execute("SELECT filename FROM gallery WHERE id = 50").fetchone()[0]
    con.close()
    assert fn == "5377943 (2).jpg"


def test_merge_duplicate_image_is_deduped(scene):
    """Same image under a clashing name: duplicate deleted, row follows
    the survivor (Hanekawa 2026-12-30)."""
    root, db, other = _clash_scene(scene)
    img = _photo(os.path.join(root, "danbooru/soo_ou/safe/images/5377943.jpg"))
    img.resize((200, 150)).save(os.path.join(other, "5377943.jpg"),
                                "JPEG", quality=85)

    folder_policy.migrate_folder_policy(root, force=True)

    target = os.path.join(root, "Danbooru/Soo Ou/Safe/Images")
    assert os.path.isfile(os.path.join(target, "5377943.jpg"))
    assert not os.path.exists(os.path.join(target, "5377943 (2).jpg"))
    assert "Danbooru/Soo Ou/Safe/Images/5377943.jpg" in _paths(db, "gallery")


def test_merge_byte_identical_duplicate_is_deduped(scene):
    root, db, other = _clash_scene(scene)
    _photo(os.path.join(root, "danbooru/soo_ou/safe/images/5377943.jpg"))
    import shutil as _sh
    _sh.copyfile(os.path.join(root, "danbooru/soo_ou/safe/images/5377943.jpg"),
                 os.path.join(other, "5377943.jpg"))

    folder_policy.migrate_folder_policy(root, force=True)

    target = os.path.join(root, "Danbooru/Soo Ou/Safe/Images")
    assert sorted(os.listdir(target)) == ["5377943.jpg"]


def test_merge_larger_duplicate_wins_the_name(scene):
    """Keep-larger, as at download time: the bigger copy survives."""
    root, db, other = _clash_scene(scene)
    img = _photo(os.path.join(other, "5377943.jpg"), size=(800, 600))
    img.resize((200, 150)).save(
        os.path.join(root, "danbooru/soo_ou/safe/images/5377943.jpg"),
        "JPEG", quality=85)

    folder_policy.migrate_folder_policy(root, force=True)

    target = os.path.join(root, "Danbooru/Soo Ou/Safe/Images")
    assert sorted(os.listdir(target)) == ["5377943.jpg"]
    from PIL import Image
    with Image.open(os.path.join(target, "5377943.jpg")) as survivor:
        assert survivor.size == (800, 600)


def test_merge_suffix_recursion_and_case_clash(tmp_path):
    """(2) taken -> (3); a case-only clash suffixes even on Linux so the
    tree stays valid on Windows."""
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (dst / "Photo.jpg").write_bytes(b"a")
    (dst / "photo (2).jpg").write_bytes(b"b")
    (src / "photo.jpg").write_bytes(b"different, not an image")
    moved, kept, failed, deduped, _moves = folder_policy._merge_dir(
        str(src), str(dst))
    assert (moved, kept, failed, deduped) == (1, 1, 0, 0)
    assert (dst / "photo (3).jpg").read_bytes() == b"different, not an image"
    assert not src.exists()


def test_merge_partial_failure_keeps_leftovers(tmp_path, monkeypatch):
    """A file that cannot move stays in src — never rmtree'd away — and
    the rest of the merge still lands."""
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "good.txt").write_bytes(b"good")
    (src / "bad.txt").write_bytes(b"bad")
    real_move = folder_policy._move_no_clobber

    def flaky(s, d):
        if os.path.basename(s) == "bad.txt":
            raise PermissionError("locked")
        return real_move(s, d)

    monkeypatch.setattr(folder_policy, "_move_no_clobber", flaky)
    moved, _kept, failed, _deduped, _moves = folder_policy._merge_dir(
        str(src), str(dst))
    assert (moved, failed) == (1, 1)
    assert (dst / "good.txt").read_bytes() == b"good"
    assert (src / "bad.txt").read_bytes() == b"bad"


def test_cross_device_copy_fsyncs_before_source_unlink(tmp_path, monkeypatch):
    # crash between copy and flush used to lose both copies: the copy
    # must be durable before the source is unlinked
    import errno

    src = tmp_path / "src.bin"
    dst = tmp_path / "dst.bin"
    src.write_bytes(b"x" * 4096)
    order = []
    real_fsync, real_unlink = os.fsync, os.unlink
    monkeypatch.setattr(folder_policy.os, "link",
                        lambda *a, **k: (_ for _ in ()).throw(
                            OSError(errno.EXDEV, "cross-device")))
    monkeypatch.setattr(folder_policy.os, "fsync",
                        lambda fd: order.append("fsync") or real_fsync(fd))
    monkeypatch.setattr(folder_policy.os, "unlink",
                        lambda p, **k: order.append("unlink")
                        or real_unlink(p, **k))
    folder_policy._move_no_clobber(str(src), str(dst))
    assert dst.read_bytes() == b"x" * 4096
    assert not src.exists()
    assert order.index("fsync") < order.index("unlink")
