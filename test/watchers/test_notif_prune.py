import pytest

from core import notifications

pytestmark = pytest.mark.usefixtures("bypass_access_guard")

MD5 = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = str(tmp_path / "notifications.json")
    monkeypatch.setattr(notifications, "NOTIF_FILE", path)
    monkeypatch.setattr(notifications, "LEGACY_PIXIV_FILE", str(tmp_path / "legacy_missing.json"))
    monkeypatch.setattr(notifications, "_migration_done", True)
    return path


def _ingest(source, external_id, url="", thumb="", post_id=None):
    return notifications.ingest(source, [{
        "external_id": str(external_id),
        "metadata": {"url": url, "thumb": thumb,
                     "post_id": str(post_id if post_id is not None else external_id)},
    }])


def test_booru_hash_in_url_matches_served_md5(store):
    _ingest("gelbooru", 111, url=f"https://img3.gelbooru.com/images/aa/bb/{MD5}.jpg")
    n = notifications.drop_downloaded("gelbooru", f"https://img3.gelbooru.com/images/aa/bb/{MD5}.jpg",
                                      f"{MD5}.jpg", MD5)
    assert n == 1
    assert notifications.items("gelbooru") == []
    assert len(notifications.seen_keys("gelbooru")) == 1


def test_booru_hash_in_filename_when_served_bytes_differ(store):
    _ingest("gelbooru", 111, url=f"https://img3.gelbooru.com/images/aa/bb/{MD5}.jpg")
    n = notifications.drop_downloaded("gelbooru", "https://cdn.example/recompressed.jpg",
                                      f"{MD5}.jpg", "f" * 32)
    assert n == 1


def test_unrelated_download_keeps_notification(store):
    _ingest("gelbooru", 111, url=f"https://img3.gelbooru.com/images/aa/bb/{MD5}.jpg")
    n = notifications.drop_downloaded("gelbooru", "https://img3.gelbooru.com/images/cc/dd/" + "a" * 32 + ".jpg",
                                      "a" * 32 + ".jpg", "a" * 32)
    assert n == 0
    assert len(notifications.items("gelbooru")) == 1


def test_pixiv_work_id_in_filename(store):
    _ingest("pixiv", 12345678, thumb="https://i.pximg.net/c/360x360_70/img-master/img/2024/01/02/03/04/05/12345678_p0_square1200.jpg")
    n = notifications.drop_downloaded("pixiv", "https://i.pximg.net/img-original/img/2024/01/02/03/04/05/12345678_p0.jpg",
                                      "12345678_p0.jpg")
    assert n == 1


def test_pixiv_id_must_be_a_whole_token(store):
    _ingest("pixiv", 234, thumb="https://i.pximg.net/c/360x360_70/img-master/img/2024/01/02/03/04/05/234_p0_square1200.jpg")
    n = notifications.drop_downloaded("pixiv", "https://i.pximg.net/img-original/img/2024/01/02/03/04/05/12345678_p0.jpg",
                                      "12345678_p0.jpg")
    assert n == 0


def test_other_source_untouched(store):
    _ingest("gelbooru", 111, url=f"https://img3.gelbooru.com/images/aa/bb/{MD5}.jpg")
    n = notifications.drop_downloaded("danbooru", f"https://img3.gelbooru.com/images/aa/bb/{MD5}.jpg",
                                      f"{MD5}.jpg", MD5)
    assert n == 0
    assert len(notifications.items("gelbooru")) == 1


def test_dropped_key_moves_to_seen(store):
    _ingest("gelbooru", 111, url=f"https://img3.gelbooru.com/images/aa/bb/{MD5}.jpg")
    key = notifications.items("gelbooru")[0]["key"]
    notifications.drop_downloaded("gelbooru", "", f"{MD5}.jpg", MD5)
    assert key in notifications.seen_keys("gelbooru")
    assert notifications.ingest("gelbooru", [{
        "external_id": "111", "metadata": {"url": ""}}]) == []


def test_repeated_reads_use_the_parse_cache(store, monkeypatch):
    _ingest("gelbooru", 111)
    calls = []
    real = notifications.DatabaseManager.load_json

    def counted(path):
        calls.append(path)
        return real(path)

    monkeypatch.setattr(notifications.DatabaseManager, "load_json", counted)
    notifications.items("gelbooru")
    notifications.summary()
    assert calls == [], "an unchanged store must not be re-parsed"


def test_external_rewrite_invalidates_the_cache(store):
    _ingest("gelbooru", 111)
    assert len(notifications.items("gelbooru")) == 1
    notifications.DatabaseManager.save_json(
        store, {"items": [], "seen": ["x"], "last_check": {}})
    assert notifications.items("gelbooru") == []


def test_worker_name_mapping():
    assert notifications.source_for_worker("kona") == "konachan"
    assert notifications.source_for_worker("dan") == "danbooru"
    assert notifications.source_for_worker("safe") == "safebooru"
    assert notifications.source_for_worker("zero") == "zerochan"
    assert notifications.source_for_worker("gelbooru") == "gelbooru"


def test_general_view_reads_and_clears_every_source(store):
    _ingest("gelbooru", 111)
    _ingest("pixiv", 222)
    assert notifications.summary(None)[1] == 2

    assert notifications.mark_read("all") == 0
    assert notifications.summary(None)[1] == 0
    assert len(notifications.items("gelbooru")) == 1  # read, not dropped

    notifications.clear("all")
    assert notifications.items() == []
    # cleared keys are remembered: the next scan must not re-notify them
    assert notifications.ingest("gelbooru", [{"external_id": "111"}]) == []
    assert notifications.ingest("pixiv", [{"external_id": "222"}]) == []


def test_stat_key_distinguishes_replaced_file(store, tmp_path):
    # an atomic replace can land a same-size file with the same
    # mtime_ns; the inode in the cache key is what notices the swap
    import os

    with open(store, "w", encoding="utf-8") as fh:
        fh.write("{}")
    before = notifications._stat_key()
    replacement = tmp_path / "replacement.json"
    replacement.write_text("{}", encoding="utf-8")
    st = os.stat(store)
    os.utime(replacement, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(replacement, store)
    after = notifications._stat_key()
    assert before[2:] == after[2:]  # same mtime_ns + size...
    assert before != after  # ...but a different inode
