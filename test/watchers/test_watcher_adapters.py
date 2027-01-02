"""Per-site watcher adapter tests: query builders, fields mappings,
keep() filters. The generic checkpoint engine is covered by the
gelbooru/danbooru watcher tests."""

import json
import os

import pytest

pytestmark = pytest.mark.usefixtures("bypass_access_guard")

import Rems_Dl
from core import watchers
from core.watchers import (
    anime_dl,
    danbooru,
    eshuushuu,
    gsbooru,
    konachan,
    rule34,
    zerochan,
)


# ---------- query builders ----------

def test_safebooru_query_reuses_dapi_negation_trick():
    q = watchers.safebooru.query(["rem", "-long_hair"],
                                 ["rating:g", "rating:s"])
    assert q.startswith("rem -long_hair")
    assert "-rating:" in q  # gelbooru OR-trick excludes the unselected


def test_moe_query_single_rating_server_side():
    assert konachan.query(["touhou"], ["rating:s"]) == "touhou rating:s"
    q = konachan.query(["touhou"], ["rating:s", "rating:e"])
    assert q == "touhou"  # multi -> local keep() filter


def test_moe_query_multi_rating_no_metatag_local_keep():
    q = konachan.query(["touhou", "-comic"], ["rating:s", "rating:e"])
    assert q == "touhou -comic"
    assert not konachan.keep({"ratings": ["rating:s", "rating:e"]},
                             {"rating": "q"})
    assert konachan.keep({"ratings": ["rating:s", "rating:e"]},
                         {"rating": "s"})
    assert konachan.keep({"ratings": []}, {"rating": "q"})


def test_moe_query_ui_safe_code_maps_to_moe_safe():
    # the watcher UI encodes Safe as rating:g for every source; moebooru
    # safe is "s" — unmapped, a Safe-only watcher notified explicit posts
    assert konachan.query(["touhou"], ["rating:g"]) == "touhou rating:s"
    assert konachan.keep({"ratings": ["rating:g"]}, {"rating": "s"})
    # g+e is multi-rating: local keep must still exclude questionable
    assert konachan.query(["touhou"], ["rating:g", "rating:e"]) == "touhou"
    assert not konachan.keep({"ratings": ["rating:g", "rating:e"]},
                             {"rating": "q"})
    assert konachan.keep({"ratings": ["rating:g", "rating:e"]},
                         {"rating": "e"})


def test_gsbooru_nsfw_only_is_local_filter_not_all_ratings():
    # "e" has no server code; dropping it turned NSFW-only into no filter
    assert gsbooru.query(["rem"], ["rating:e"]) == ("rem", "")
    w = {"tags": [], "ratings": ["rating:e"]}
    assert gsbooru.keep(w, {"rating": 3, "tag_string": "rem"})
    assert not gsbooru.keep(w, {"rating": 0, "tag_string": "rem"})
    assert not gsbooru.keep(w, {"rating": 2, "tag_string": "rem"})
    # e mixed with g: server subset would exclude explicit, so fetch
    # unfiltered and keep() applies the set
    assert gsbooru.query(["rem"], ["rating:g", "rating:e"]) == ("rem", "")
    w2 = {"tags": [], "ratings": ["rating:g", "rating:e"]}
    assert gsbooru.keep(w2, {"rating": 0, "tag_string": "rem"})
    assert gsbooru.keep(w2, {"rating": 3, "tag_string": "rem"})
    assert not gsbooru.keep(w2, {"rating": 1, "tag_string": "rem"})


def test_rule34_query_space_joined_list():
    assert rule34.query(["rem", "-comic"], []) == ["rem -comic"]


def test_zerochan_query_drops_negations_and_encodes():
    q = zerochan.query(["rem", "-male"], [])
    assert q == "rem"
    assert "+" in zerochan.query(["long hair"], [])


def test_anime_dl_query_drops_negations_keeps_multiword():
    assert anime_dl.query(["rem", "-male"], []) == "rem"
    assert anime_dl.query(["yosuga no sora", "-kasugano sora"], []) == "yosuga no sora"


def test_anime_dl_fetch_posts_and_http_error(monkeypatch):
    class _Resp:
        status_code = 200
        def json(self):
            return {"posts": [{"id": 1, "md5": "a" * 32, "pubtime": 1700000000}]}

    class _Bad:
        status_code = 503

    seen = {}
    def fake_get(url, **kw):
        seen["url"], seen["params"] = url, kw.get("params")
        return _Resp()

    monkeypatch.setattr(anime_dl, "_cf_get", fake_get)
    # pubtime mapped to created_at for the baseline cutoff
    assert anime_dl.fetch("yosuga no sora", 2) == [
        {"id": 1, "md5": "a" * 32, "pubtime": 1700000000,
         "created_at": 1700000000}]
    assert seen["url"].endswith("/api/v3/posts")
    assert seen["params"]["page"] == 2 and seen["params"]["limit"] == 80
    assert seen["params"]["search_tag"] == "yosuga no sora"

    monkeypatch.setattr(anime_dl, "_cf_get", lambda *a, **k: _Bad())
    with pytest.raises(RuntimeError):
        anime_dl.fetch("x", 0)


def test_anime_dl_fields_md5_preview():
    thumb, rating, url = anime_dl.fields(
        {"id": 907317, "md5": "812a6a999d015d35326345c8202b1e2d"})
    assert thumb == ("https://opreviews.anime-pictures.net/812/"
                     "812a6a999d015d35326345c8202b1e2d_sp.png")
    assert rating == ""
    assert url == "https://anime-pictures.net/posts/907317"
    assert anime_dl.fields({"id": 1, "md5": ""})[0] == ""


def test_eshuushuu_query_resolves_cached_ids(tmp_path, monkeypatch):
    db = tmp_path / "eshuushuu_tags.json"
    db.write_text(json.dumps([{"title": "Long Hair", "tag_id": 42},
                              {"title": "rem", "tag_id": 7}]))
    monkeypatch.setattr(eshuushuu, "TAGS_DB", str(db))

    # unknown tags fall through to the live tag API — fake it, never
    # let this test hit the real network
    calls = []

    class _Resp:
        status_code = 200

        def json(self):
            return {"tags": []}

    def fake_get(url, **kw):
        calls.append((url, kw.get("params")))
        return _Resp()

    monkeypatch.setattr(eshuushuu, "get", fake_get)
    # underscores match spaced titles; dashed tokens are dropped
    assert eshuushuu.query(["long_hair", "-rem"], []) == "42"
    assert calls == []  # cached id: no live lookup
    with pytest.raises(RuntimeError):
        eshuushuu.query(["no_such_tag_xyz"], [])
    assert calls == [("https://e-shuushuu.net/api/v1/tags",
                      {"search": "no such tag xyz"})]


def test_gsbooru_query_comma_rating_and_local_exclusions():
    tag, rating = gsbooru.query(["rem", "-bad_tag"], ["rating:g", "rating:s"])
    assert tag == "rem"
    assert rating == "g,s"
    assert gsbooru.query(["rem"], ["rating:g", "rating:s", "rating:q"]) == ("rem", "")
    assert not gsbooru.keep({"tags": ["-bad_tag"]},
                            {"tag_string": "rem bad_tag okay"})
    assert gsbooru.keep({"tags": ["-bad_tag"]}, {"tag_string": "rem okay"})


# ---------- fields mappings ----------

def test_danbooru_fields_preview_file_url():
    thumb, rating, url = danbooru.fields({"preview_file_url": "t", "rating": "g",
                                          "file_url": "u"})
    assert (thumb, rating, url) == ("t", "g", "u")


def test_gsbooru_fields_int_rating():
    thumb, rating, url = gsbooru.fields({"file_url": "u", "rating": 2})
    assert rating == "q" and thumb == "u" and url == "u"
    assert gsbooru.fields({"file_url": "u", "rating": 9})[1] == ""


def test_eshuushuu_fields_prefixes_host():
    thumb, rating, url = eshuushuu.fields({"thumb": "/thumbs/2020-01-01-99.webp"})
    assert thumb == "https://e-shuushuu.net/thumbs/2020-01-01-99.webp"
    assert rating == "" and url == ""


# ---------- rule34 fetch dict conversion ----------

class _FakePost:
    def __init__(self):
        self.id = 123
        self.thumbnail = "prev"  # rule34Py's real attribute name
        self.sample = "samp"
        self.image = "full"
        self.change = 1700000000


def test_rule34_fetch_converts_post_objects(monkeypatch):
    from core.watchers import rule34 as r34

    class _FakeClient:
        def __init__(self):
            self.api_key = ""
            self.user_id = 0

        def search(self, tags, page_id=0, limit=1000):
            assert tags == ["rem -comic"]
            assert page_id == 2
            return [_FakePost()]

    import rule34Py
    monkeypatch.setattr(rule34Py, "rule34Py", _FakeClient)
    posts = r34.fetch(["rem -comic"], 2)
    assert posts == [{"id": 123, "preview_url": "prev", "sample_url": "samp",
                      "file_url": "full", "created_at": 1700000000}]


# ---------- shared transport ----------

def test_net_get_sends_the_downloader_user_agent(monkeypatch):
    # danbooru's Cloudflare 403s python-requests' default UA
    from core.watchers import net

    seen = {}

    class _Resp:
        status_code = 200

    def fake_get(url, **kw):
        seen["url"], seen["headers"] = url, kw.get("headers")
        return _Resp()

    monkeypatch.setattr(net.requests, "get", fake_get)
    net.get("https://example.test/x")
    assert seen["headers"]["User-Agent"].startswith("Rems_Dl/")
    assert seen["headers"]["Accept"] == "application/json"

    # caller headers win, the defaults stay
    net.get("https://example.test/x", headers={"Referer": "r"})
    assert seen["headers"] == {"User-Agent": "Rems_Dl/6.0 (by RemLover on GitHub)",
                               "Accept": "application/json", "Referer": "r"}


def test_safebooru_fetch_accepts_bare_list(monkeypatch):
    # safebooru answers a JSON list, not gelbooru's {"post": [...]}
    class _Resp:
        status_code = 200
        def raise_for_status(self):
            pass
        def json(self):
            return [{"id": 1}, {"id": 2}]

    monkeypatch.setattr(watchers.safebooru, "get", lambda *a, **k: _Resp())
    assert watchers.safebooru.fetch("rem", 0) == [{"id": 1}, {"id": 2}]


def test_every_adapter_has_a_display_name():
    for src, mod in watchers._ADAPTERS.items():
        assert getattr(mod, "NAME", ""), src
        assert mod.NAME[0].isupper(), src


def test_sankaku_login_token_cached_across_pages(monkeypatch):
    # _headers ran per page and re-authed every time
    from core.watchers import sankaku

    auth_calls = []
    pages = []

    class _Auth:
        ok = True

        def json(self):
            return {"token": "tok123", "expires_in": 3600}

    class _Page:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return [{"id": 1}]

    monkeypatch.delenv("SANKA_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr(sankaku, "api_settings",
                        lambda: {"sanka_login": "u", "sanka_password": "p"})
    monkeypatch.setattr(sankaku, "post",
                        lambda *a, **k: auth_calls.append(a) or _Auth())
    monkeypatch.setattr(
        sankaku, "get",
        lambda *a, **k: pages.append(k["headers"].get("Authorization"))
        or _Page())
    monkeypatch.setitem(sankaku._token_cache, "key", None)
    monkeypatch.setitem(sankaku._token_cache, "token", "")
    monkeypatch.setitem(sankaku._token_cache, "until", 0.0)

    assert sankaku.fetch("rem", 0) == [{"id": 1}]
    assert sankaku.fetch("rem", 1) == [{"id": 1}]
    assert len(auth_calls) == 1
    assert pages == ["Bearer tok123", "Bearer tok123"]


def test_sankaku_reauths_once_on_rejected_cached_token(monkeypatch):
    from core.watchers import sankaku

    auth_calls = []
    statuses = [401, 200]

    class _Auth:
        ok = True

        def json(self):
            return {"token": f"tok{len(auth_calls)}"}

    class _Page:
        def __init__(self, status_code):
            self.status_code = status_code

        def raise_for_status(self):
            pass

        def json(self):
            return [{"id": 2}]

    monkeypatch.delenv("SANKA_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr(sankaku, "api_settings",
                        lambda: {"sanka_login": "u", "sanka_password": "p"})
    monkeypatch.setattr(sankaku, "post",
                        lambda *a, **k: auth_calls.append(a) or _Auth())
    monkeypatch.setattr(sankaku, "get",
                        lambda *a, **k: _Page(statuses.pop(0)))
    monkeypatch.setitem(sankaku._token_cache, "key", None)
    monkeypatch.setitem(sankaku._token_cache, "token", "")
    monkeypatch.setitem(sankaku._token_cache, "until", 0.0)

    assert sankaku.fetch("rem", 0) == [{"id": 2}]
    assert len(auth_calls) == 2  # initial + one forced re-auth


def test_sankaku_token_cache_key_is_not_a_password_hash(monkeypatch):
    # Cache key compares credentials in-process; a fast hash of the
    # password (weak-sensitive-data-hashing) must not come back.
    import inspect

    from core.watchers import sankaku

    src = inspect.getsource(sankaku._login_token)
    assert "hashlib" not in src
    assert "sha256" not in src


def test_eshuushuu_tag_db_cached_and_invalidated(tmp_path, monkeypatch):
    db = tmp_path / "eshuushuu_tags.json"
    db.write_text(json.dumps([{"title": "rem", "tag_id": 7},
                              {"title": "Rem", "tag_id": 9}]))
    monkeypatch.setattr(eshuushuu, "TAGS_DB", str(db))
    eshuushuu._TAG_DB_CACHE.clear()
    # first row wins on duplicate titles, as the old linear scan did
    assert eshuushuu._cached_tag_ids() == {"rem": "7"}
    # same mtime/size: served from cache even if content is swapped
    # underneath (the key is the stat, not a re-read)
    assert eshuushuu._cached_tag_ids() == {"rem": "7"}
    db.write_text(json.dumps([{"title": "rem", "tag_id": 12345},
                              {"title": "emu", "tag_id": 3}]))
    assert eshuushuu._cached_tag_ids() == {"rem": "12345", "emu": "3"}
