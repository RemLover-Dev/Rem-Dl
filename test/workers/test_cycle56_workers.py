"""Cycle 56: X cookie dedupe (x.com wins), zerochan gallery-dl 200 floor
through scraper_task."""
import asyncio

from workers.x_twitter import XWorker


def test_cookie_dedupe_x_com_wins_netscape():
    val = (".twitter.com\tTRUE\t/\tTRUE\t1900000000\tauth_token\told\n"
           ".x.com\tTRUE\t/\tTRUE\t1900000000\tauth_token\tnew\n"
           ".twitter.com\tTRUE\t/\tTRUE\t1900000000\tct0\toldct\n"
           ".x.com\tTRUE\t/\tTRUE\t1900000000\tct0\tnewct\n"
           ".example.com\tTRUE\t/\tTRUE\t1900000000\tauth_token\tevil\n")
    out = XWorker.load_cookie_string(val)
    assert out.count("auth_token=") == 1 and "auth_token=new" in out
    assert out.count("ct0=") == 1 and "ct0=newct" in out
    assert "evil" not in out


def test_cookie_dedupe_json_and_raw():
    val = ('[{"name":"auth_token","value":"old","domain":".twitter.com"},'
           '{"name":"auth_token","value":"new","domain":".x.com"},'
           '{"name":"ct0","value":"c","domain":".x.com"}]')
    out = XWorker.load_cookie_string(val)
    assert out.count("auth_token=") == 1 and "auth_token=new" in out
    out = XWorker.load_cookie_string("auth_token=a; ct0=b; auth_token=c")
    assert out.count("auth_token=") == 1 and "auth_token=c" in out


def test_zerochan_small_amount_still_lists_200(tmp_path, monkeypatch):
    from test_zerochan_enumerate import _creds, _wire_scraper, _worker

    w, _logs = _worker(tmp_path, monkeypatch)
    _creds(monkeypatch, w)
    w.amount = 7
    limits = []
    posts = [{"id": 1, "file_url": "https://static.zerochan.net/Touhou.full.1.png"}]
    monkeypatch.setattr(w, "_gallery_dl_list",
                        lambda tag, limit: (limits.append(limit) or posts, True))

    async def fake_json(page=1, per_page=200):
        raise AssertionError("gallery-dl works; the API must not run")

    _wire_scraper(monkeypatch, w, fake_json, fake_gdl=w._gallery_dl_enumerate)
    asyncio.run(w.scraper_task())
    assert limits == [200]
    assert w._gdl_limit == 200
