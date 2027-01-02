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


def test_net_unparseable_redirect_location_not_followed(monkeypatch):
    # a Location with a bad port / broken IPv6 used to raise ValueError
    # out of _origin and crash the watcher; it is simply not followable
    calls = []

    class _Redirect:
        status_code = 302

        def __init__(self, location):
            self.headers = {"Location": location}

        def close(self):
            pass

    for location in ("https://example.com:99999/x",
                     "https://example.com:abc/x",
                     "http://[::1/x"):
        resp = _Redirect(location)
        monkeypatch.setattr(
            net.requests, "get",
            lambda url, **kw: calls.append(url) or resp)
        monkeypatch.setattr(net, "get_settings",
                            lambda: {"verify_tls": True})
        assert net.get("https://example.com/start") is resp
    assert calls == ["https://example.com/start"] * 3  # never followed
    assert net._origin("https://example.com:99999/x") is None
    assert net._origin("https://example.com/x") == (
        "https", "example.com", 443)


def test_gsbooru_fields_word_rating_matches_keep():
    for word, letter in (("general", "g"), ("safe", "g"),
                         ("sensitive", "s"), ("questionable", "q"),
                         ("explicit", "e"), ("Explicit", "e")):
        assert gsbooru.fields({"rating": word, "file_url": "u"})[1] == letter
        assert gsbooru.keep({"ratings": [f"rating:{letter}"], "tags": []},
                            {"rating": word})


class _FakeCurlResp:
    def __init__(self, status_code=200, text="", headers=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}


def _fake_curl(monkeypatch, session):
    import sys
    import types

    fake = types.ModuleType("curl_cffi")
    fake.requests = types.SimpleNamespace(
        Session=lambda **kw: session)
    monkeypatch.setitem(sys.modules, "curl_cffi", fake)
    monkeypatch.setattr("core.database.get_settings",
                        lambda: {"verify_tls": True})


def test_zerochan_failed_login_with_credentials_raises(monkeypatch):
    # credentials set + login rejected: raising keeps the checkpoint
    # from advancing past account-only posts an anonymous listing hides
    class _Sess:
        closed = False
        got = False

        def post(self, url, **kw):
            return _FakeCurlResp(200)  # bounced back to the login form

        def get(self, url, **kw):
            type(self).got = True
            return _FakeCurlResp(200, '{"items": []}')

        def close(self):
            type(self).closed = True

    sess = _Sess()
    _fake_curl(monkeypatch, sess)
    monkeypatch.setattr(zerochan, "api_settings", lambda: {
        "zerochan_login": "u", "zerochan_password": "p"})
    try:
        zerochan.fetch("rem", 0)
    except RuntimeError as exc:
        assert "login failed" in str(exc)
        assert "p" not in str(exc).split("—")[0]  # no credential echo
    else:
        raise AssertionError("failed login must raise")
    assert not _Sess.got  # never fell back to the anonymous listing
    assert _Sess.closed


def test_zerochan_anonymous_without_credentials(monkeypatch):
    class _Sess:
        closed = False
        posted = False

        def post(self, url, **kw):
            type(self).posted = True
            return _FakeCurlResp(302, headers={"Location": "/"})

        def get(self, url, **kw):
            return _FakeCurlResp(200, '{"items": [{"id": 1}, "junk"]}')

        def close(self):
            type(self).closed = True

    _fake_curl(monkeypatch, _Sess())
    monkeypatch.setattr(zerochan, "api_settings", lambda: {})
    assert zerochan.fetch("rem", 0) == [{"id": 1}]
    assert not _Sess.posted
    assert _Sess.closed


def test_anime_dl_cf_get_closes_session(monkeypatch):
    class _Cookies:
        def set(self, *a, **kw):
            pass

    class _Sess:
        closed = False
        cookies = _Cookies()

        def get(self, url, **kw):
            return _FakeCurlResp(200, "{}")

        def close(self):
            type(self).closed = True

    _fake_curl(monkeypatch, _Sess())
    resp = anime_dl._cf_get("https://api.example/posts")
    assert resp.status_code == 200
    assert _Sess.closed


def test_sankaku_failed_login_is_negative_cached(monkeypatch):
    calls = []

    class Denied:
        ok = False

    def fake_post(url, json=None):
        calls.append(url)
        return Denied()

    monkeypatch.setattr(sankaku, "post", fake_post)
    monkeypatch.setitem(sankaku._token_cache, "key", None)
    monkeypatch.setitem(sankaku._token_cache, "token", "")
    monkeypatch.setitem(sankaku._token_cache, "until", 0.0)
    assert sankaku._login_token("user", "wrong") == ""
    assert len(calls) == 2  # both auth endpoints tried once
    # next page of the same check: no re-POST with bad credentials
    assert sankaku._login_token("user", "wrong") == ""
    assert len(calls) == 2
    # force (401/403 re-auth path) bypasses the negative cache
    assert sankaku._login_token("user", "wrong", force=True) == ""
    assert len(calls) == 4
    # different credentials are not blocked by the cached failure
    assert sankaku._login_token("other", "wrong") == ""
    assert len(calls) == 6
