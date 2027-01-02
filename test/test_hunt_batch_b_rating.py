"""Hunt batch B: rating filters fail closed everywhere.

Unknown/missing/invalid post ratings must never pass an active
filter, never download under Safe, and never notify unblurred.
"""
import asyncio
import pathlib

import pytest

from core import md5_refetch, pixiv_notify
from core.watchers import danbooru, gelbooru, gsbooru, konachan, pixiv
from core.watchers import safebooru as safebooru_watcher
from workers.nekosia import NekosiaWorker
from workers.safebooru import SafebooruWorker

NET_CONFIG = {
    "anti_ban_pause": 0.0,
    "download_retries": 1,
    "use_proxy": False,
    "api_timeout": 5,
}
SAFE_ONLY = {"ratings": ["rating:g"]}


@pytest.fixture
def master(tmp_path, monkeypatch):
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    return tmp_path


# --- pixiv watcher x_restrict -------------------------------------------

@pytest.mark.parametrize("bad", [None, "", "garbage", 3, -1, True, 1.0, [0]])
def test_pixiv_watcher_unknown_x_restrict_never_safe(bad):
    assert not pixiv.keep(SAFE_ONLY, {"x_restrict": bad, "tags": []})
    assert not pixiv.keep({"ratings": ["rating:e"]},
                          {"x_restrict": bad, "tags": []})


def test_pixiv_watcher_missing_x_restrict_and_unknown_code():
    assert not pixiv.keep(SAFE_ONLY, {"tags": []})  # key absent
    # unknown rating code used to default to {0} (safe)
    assert not pixiv.keep({"ratings": ["rating:banana"]},
                          {"x_restrict": 0, "tags": []})
    assert pixiv.keep(SAFE_ONLY, {"x_restrict": 0, "tags": []})
    assert pixiv.keep(SAFE_ONLY, {"x_restrict": "0", "tags": []})
    assert not pixiv.keep(SAFE_ONLY, {"x_restrict": 2, "tags": []})


def test_pixiv_watcher_fields_carry_rating_letter():
    assert pixiv.fields({"x_restrict": 0})[1] == "g"
    assert pixiv.fields({"x_restrict": 1})[1] == "q"
    assert pixiv.fields({"x_restrict": 2})[1] == "e"
    assert pixiv.fields({})[1] == ""  # unknown -> card blurs


def test_pixiv_follows_entry_rating():
    assert pixiv_notify.entry_from_work({"x_restrict": 2})["rating"] == "explicit"
    assert pixiv_notify.entry_from_work({"x_restrict": 0})["rating"] == "safe"
    assert pixiv_notify.entry_from_work({})["rating"] == ""
    assert pixiv_notify.entry_from_work({"x_restrict": True})["rating"] == ""


# --- watcher keep() gaps --------------------------------------------------

def test_moe_keep_single_rating_not_server_trusted():
    # konachan/yande/sankaku share moe.keep; rating:g maps to moe "s"
    assert konachan.keep(SAFE_ONLY, {"rating": "s"})
    assert not konachan.keep(SAFE_ONLY, {"rating": "e"})
    assert not konachan.keep(SAFE_ONLY, {"rating": "q"})
    assert not konachan.keep(SAFE_ONLY, {})  # missing
    assert not konachan.keep(SAFE_ONLY, {"rating": "banana"})
    assert not konachan.keep({"ratings": ["rating:banana"]},
                             {"rating": "s"})
    assert konachan.keep({"ratings": []}, {"rating": "e"})  # no filter


def test_danbooru_keep():
    assert danbooru.keep(SAFE_ONLY, {"rating": "g"})
    assert not danbooru.keep(SAFE_ONLY, {"rating": "e"})
    assert not danbooru.keep(SAFE_ONLY, {})
    assert not danbooru.keep(SAFE_ONLY, {"rating": "general"})
    assert not danbooru.keep({"ratings": ["rating:banana"]},
                             {"rating": "g"})
    assert danbooru.keep({"ratings": []}, {"rating": "e"})


def test_gelbooru_keep():
    assert gelbooru.keep(SAFE_ONLY, {"rating": "general"})
    assert gelbooru.keep(SAFE_ONLY, {"rating": "g"})
    assert not gelbooru.keep(SAFE_ONLY, {"rating": "explicit"})
    assert not gelbooru.keep(SAFE_ONLY, {"rating": "e"})
    assert not gelbooru.keep(SAFE_ONLY, {})
    assert not gelbooru.keep({"ratings": ["rating:banana"]},
                             {"rating": "general"})
    assert gelbooru.keep({"ratings": []}, {"rating": "explicit"})


def test_safebooru_watcher_keep_requires_known_safe():
    assert safebooru_watcher.keep({"ratings": []}, {"rating": "general"})
    assert safebooru_watcher.keep(SAFE_ONLY, {"rating": "general"})
    # even unfiltered, a non-safe/missing rating on the safe-only
    # source is an anomaly, not a notification
    assert not safebooru_watcher.keep({"ratings": []},
                                      {"rating": "explicit"})
    assert not safebooru_watcher.keep({"ratings": []}, {})
    assert not safebooru_watcher.keep({"ratings": ["rating:e"]},
                                      {"rating": "general"})


def test_gsbooru_keep_invalid_token_and_word_rating():
    assert not gsbooru.keep({"ratings": ["rating:banana"]},
                            {"rating": 0, "tag_string": "rem"})
    assert gsbooru.keep(SAFE_ONLY, {"rating": "general",
                                    "tag_string": "rem"})
    assert not gsbooru.keep(SAFE_ONLY, {"rating": "explicit",
                                        "tag_string": "rem"})
    assert not gsbooru.keep(SAFE_ONLY, {"tag_string": "rem"})


def test_ratings_rejected_for_ratingless_sources(master, monkeypatch):
    from core import watchers
    monkeypatch.setattr(watchers, "WATCHERS_FILE",
                        str(master / "watchers.json"))
    w, err = watchers.create({"source": "rule34", "tags": ["rem"],
                              "ratings": ["rating:g"]})
    assert w is None and "not supported" in err
    w, err = watchers.create({"source": "rule34", "tags": ["rem"],
                              "ratings": []})
    assert err is None and w["source"] == "rule34"
    w2, err = watchers.update(w["watcher_id"], {"ratings": ["rating:g"]})
    assert w2 is None and "not supported" in err


# --- safebooru worker missing rating --------------------------------------

class _SafebooruSession:
    def __init__(self, posts):
        self.posts = posts
        self.calls = 0

    def get(self, *a, **k):
        self.calls += 1
        posts = self.posts if self.calls == 1 else []

        class _Resp:
            status = 200

            def raise_for_status(self):
                pass

            async def json(self):
                return posts

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

        return _Resp()


def _safe_post(pid, rating_marker):
    post = {"id": pid, "file_url": f"https://x/{pid}.jpg",
            "tags": "rem", "hash": f"{pid:032d}"}
    if rating_marker is not None:
        post["rating"] = rating_marker
    return post


def test_safebooru_worker_missing_rating_never_downloads(master, monkeypatch):
    monkeypatch.setattr("workers.safebooru.TAG_TYPES_FILE",
                        str(master / "tag_types.json"))
    w = SafebooruWorker("rem", 10, [], NET_CONFIG)
    w.session = _SafebooruSession([
        _safe_post(1, None),        # missing rating
        _safe_post(2, "explicit"),  # known non-safe
        _safe_post(3, "general"),   # known safe
        _safe_post(4, "banana"),    # unknown
    ])
    enqueued = []

    async def fake_enqueue(*a, **k):
        enqueued.append((a, k))
        return True

    monkeypatch.setattr(w, "enqueue_download", fake_enqueue)
    asyncio.run(w.scraper_task())
    assert [k.get("rating") for _a, k in enqueued] == ["safe"]
    assert enqueued[0][0][1].endswith("3.jpg")


# --- nekosia stamped rating ------------------------------------------------

class _NekosiaSession:
    def __init__(self, images):
        self.images = images
        self.calls = 0

    def get(self, *a, **k):
        self.calls += 1
        images = self.images if self.calls == 1 else []

        class _Resp:
            status = 200

            def raise_for_status(self):
                pass

            async def json(self):
                return {"images": images}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

        return _Resp()


def _nekosia_img(iid, rating_marker):
    img = {"id": iid, "tags": [],
           "image": {"original": {"url": f"https://x/{iid}.jpg",
                                  "extension": "jpg"}},
           "attribution": {}}
    if rating_marker is not None:
        img["rating"] = rating_marker
    return img


def _run_nekosia(master, monkeypatch, rating, images):
    w = NekosiaWorker("catgirl", 10, rating, NET_CONFIG)
    w.session = _NekosiaSession(images)
    enqueued = []

    async def fake_enqueue(url, filepath, filename, *a, **k):
        enqueued.append((filepath, k.get("rating")))
        return True

    monkeypatch.setattr(w, "enqueue_download", fake_enqueue)
    asyncio.run(w.scraper_task())
    return enqueued


def test_nekosia_safe_run_rejects_suggestive_and_unknown(master, monkeypatch):
    enqueued = _run_nekosia(master, monkeypatch, "safe", [
        _nekosia_img("a", "safe"),
        _nekosia_img("b", "suggestive"),  # leaked past the API filter
        _nekosia_img("c", None),          # missing
        _nekosia_img("d", "explicit"),    # unknown to this API
    ])
    assert len(enqueued) == 1
    assert enqueued[0][1] == "safe"
    assert "Safe" in enqueued[0][0]


def test_nekosia_suggestive_run_stamps_own_rating(master, monkeypatch):
    # docs: suggestive is prioritized but safe images may still appear;
    # each file must carry its own rating, not the requested one
    enqueued = _run_nekosia(master, monkeypatch, "suggestive", [
        _nekosia_img("a", "safe"),
        _nekosia_img("b", "suggestive"),
    ])
    by_rating = {r: p for p, r in enqueued}
    assert set(by_rating) == {"safe", "sensitive"}
    assert "Safe" in by_rating["safe"]
    assert "Sensitive" in by_rating["sensitive"]


# --- notification cards unblurred ------------------------------------------

def test_notification_cards_carry_blur_mark():
    js = pathlib.Path("web/js/script.js").read_text(encoding="utf-8")
    shell = js.split("function notifCardShell", 1)[1].split("\n}", 1)[0]
    assert "notifRatingCanon(n)" in shell
    assert "ratingBlurred(canon)" in shell
    assert "is-nsfw" in shell
    assert "data-rating=" in shell  # applyBlurMarks re-toggles on it
    canon = js.split("function notifRatingCanon", 1)[1].split("\n}", 1)[0]
    assert '"rule34"' in canon and '"explicit"' in canon
    # unknown rating on explicit-capable sources blurs as explicit
    assert 'return ["safebooru", "zerochan", "eshuushuu"]' in canon


# --- MD5 rating persistence --------------------------------------------------

def test_md5_post_rating_canonical():
    assert md5_refetch._post_rating({"rating": "e"}, "gelbooru") == "explicit"
    assert md5_refetch._post_rating({"rating": "general"}, "safebooru") == "safe"
    assert md5_refetch._post_rating({"rating": "s"}, "danbooru") == "sensitive"
    # moebooru s is safe, not sensitive
    assert md5_refetch._post_rating({"rating": "s"}, "yande") == "safe"
    assert md5_refetch._post_rating({"rating": "q"}, "konachan") == "questionable"
    assert md5_refetch._post_rating({}, "gelbooru") is None
    assert md5_refetch._post_rating({"rating": "banana"}, "gelbooru") is None
    assert md5_refetch._post_rating({"rating": 3}, "gelbooru") is None


def test_md5_refetch_persists_rating_worst_wins(master, monkeypatch):
    md5 = "a" * 32
    img = {"filename": f"{md5}.jpg", "filepath": f"gelbooru/rem/{md5}.jpg",
           "site": "gelbooru", "rating": "safe", "tags": {"tag": ["rem"]}}
    post = {"id": 1, "md5": md5, "rating": "explicit",
            "tags": "rem blue_hair"}
    monkeypatch.setattr(md5_refetch, "_get", lambda *a, **k: [post])
    monkeypatch.setattr(md5_refetch, "contained_path", lambda i: None)
    outcome, _detail, _site = md5_refetch._one_entry(
        img, dry=False, embed=False, caches={}, fullsize=False,
        tags_map=None, mutated=[], stats={})
    assert outcome == "refetched"
    assert img["rating"] == "explicit"  # raised from the stale safe

    # a later safe answer never lowers a known explicit rating
    img2 = dict(img, rating="explicit")
    post2 = dict(post, rating="general")
    monkeypatch.setattr(md5_refetch, "_get", lambda *a, **k: [post2])
    md5_refetch._one_entry(
        img2, dry=False, embed=False, caches={}, fullsize=False,
        tags_map=None, mutated=[], stats={})
    assert img2["rating"] == "explicit"
