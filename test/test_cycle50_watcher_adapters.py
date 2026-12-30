"""Cycle 50: watcher adapter payload-shape guards (deep-read tranche)."""

from core.watchers import (anime_dl, danbooru, eshuushuu, gelbooru, gsbooru,
                           konachan, moe, net, pixiv, rule34, safebooru,
                           sankaku, x_twitter, yande, zerochan)


class Resp:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def _stub(monkeypatch, mod, payload):
    monkeypatch.setattr(mod, "get", lambda *a, **k: Resp(payload))
    if hasattr(mod, "api_settings"):
        monkeypatch.setattr(mod, "api_settings", lambda: {})


def test_dict_rows_contract():
    assert net.dict_rows({"error": "x"}) == []
    assert net.dict_rows("junk") == []
    assert net.dict_rows(None) == []
    assert net.dict_rows([{"id": 1}, "x", None, {"id": 2}]) == [
        {"id": 1}, {"id": 2}]


def test_moebooru_error_dict_is_empty_page(monkeypatch):
    for mod in (yande, konachan):
        _stub(monkeypatch, mod, {"success": False, "reason": "bad tag"})
        assert mod.fetch("tag", 0) == []
        _stub(monkeypatch, mod, [{"id": 1}, "junk"])
        assert mod.fetch("tag", 0) == [{"id": 1}]


def test_wrapped_payloads_guard_shape(monkeypatch):
    _stub(monkeypatch, gelbooru, ["not", "a", "dict"])
    assert gelbooru.fetch("tag", 0) == []
    _stub(monkeypatch, gelbooru, {"post": {"id": 7}})
    assert gelbooru.fetch("tag", 0) == [{"id": 7}]
    _stub(monkeypatch, safebooru, {"post": "junk"})
    assert safebooru.fetch("tag", 0) == []
    _stub(monkeypatch, danbooru, {"error": "x"})
    assert danbooru.fetch("tag", 0) == []
    _stub(monkeypatch, sankaku, [{"id": 1}, 42])
    monkeypatch.setattr(sankaku, "_headers", lambda: {})
    assert sankaku.fetch("tag", 0) == [{"id": 1}]
    monkeypatch.setattr(gsbooru, "api_settings",
                        lambda: {"gsbooru_api_key": "k"})
    monkeypatch.setattr(gsbooru, "get", lambda *a, **k: Resp([1, 2]))
    assert gsbooru.fetch(("tag", ""), 0) == []


def test_rating_case_normalized():
    assert moe.query(["a"], ["rating:S"]) == "a rating:s"
    assert moe.keep({"ratings": ["rating:S", "rating:Q"]},
                    {"rating": "s"})
    assert danbooru.query(["a"], ["Rating:G"]) == "a rating:g"
    assert gsbooru.query(["a"], ["rating:S"]) == ("a", "s")


def test_gsbooru_fields_rating_shapes():
    assert gsbooru.fields({"rating": True, "file_url": "u"})[1] == ""
    assert gsbooru.fields({"rating": "2", "file_url": "u"})[1] == "q"
    assert gsbooru.fields({"rating": 1, "file_url": "u"})[1] == "s"


def test_anime_dl_and_zerochan_shape_guards(monkeypatch):
    monkeypatch.setattr(anime_dl, "_cf_get",
                        lambda *a, **k: Resp(["junk"]))
    assert anime_dl.fetch("tag", 0) == []
    assert anime_dl.fields({"md5": 123, "id": None}) == ("", "", "")
    assert anime_dl.fields({"md5": "abcdef", "id": 5})[0].endswith(
        "abc/abcdef_sp.png")
    assert zerochan.fields({"thumbnail": "t"}) == ("t", "", "")


def test_pixiv_keep_and_fields_junk():
    # junk x_restrict fails closed (batch B): unknown is never safe
    assert not pixiv.keep({"ratings": ["rating:g"], "tags": []},
                          {"x_restrict": "junk", "tags": []})
    assert not pixiv.keep({"ratings": ["rating:g"], "tags": []},
                          {"x_restrict": 1, "tags": []})
    assert pixiv.fields({"image_urls": "junk",
                         "meta_single_page": []}) == ("", "", "")


def test_rule34_int_user_id(monkeypatch):
    import sys
    import types

    class Client:
        def search(self, tag, page_id, limit):
            return []

    fake = types.ModuleType("rule34Py")
    fake.rule34Py = Client
    monkeypatch.setitem(sys.modules, "rule34Py", fake)
    monkeypatch.setattr(rule34, "api_settings",
                        lambda: {"rule34_api_key": "k",
                                  "rule34_user_id": 123})
    assert rule34.fetch("tag", 0) == []


def test_eshuushuu_fields_empty_thumb():
    assert eshuushuu.fields({}) == ("", "", "")
    assert eshuushuu.fields({"thumb": "/thumbs/x.webp"})[0] == \
        "https://e-shuushuu.net/thumbs/x.webp"


def test_x_since_and_fields_junk():
    assert x_twitter._since({"baseline_at": "junk"}) > 0
    assert x_twitter.fields({"thumb": "", "photos": "notalist"}) == \
        ("", "", "")
