"""Queue 118 + 122-127 equivalents (reconstructed from Rem reports).

Report semantics only: workers base junk rating fails closed never All
(118); nekosia/safebooru/konachan/yande/danbooru/gelbooru tag/URL/amount
normalization, http(s)-only, dedupe, junk amount fails closed (122-127).
"""
import pytest

from core.shared import clamp_limit
from workers import http_url, normalize_tags, parse_rating_codes
from workers.danbooru import DanbooruWorker
from workers.gelbooru import GelbooruWorker, build_query
from workers.konachan import KonachanWorker
from workers.nekosia import NekosiaWorker
from workers.safebooru import SafebooruWorker
from workers.yande import YandeWorker

NET = {"anti_ban_pause": 0.0, "download_retries": 1,
       "use_proxy": False, "api_timeout": 5}


@pytest.fixture
def master(tmp_path, monkeypatch):
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    return tmp_path


def test_junk_rating_fails_closed_never_all():
    code_of = {"rating:s": "s", "rating:q": "q"}
    assert parse_rating_codes("rating:banana", code_of) == ([], True)
    # established semantics (danbooru/nekosapi pins): unknown words beside
    # a valid code are ignored, the valid filter still applies
    assert parse_rating_codes("bogus rating:s", code_of) == (["s"], False)
    assert parse_rating_codes("rating:s rating:s", code_of) == (["s"], False)
    assert parse_rating_codes("", code_of) == ([], False)


def test_normalize_tags_dedupes_and_drops_junk():
    assert normalize_tags("Rem rem  REM,ram") == ["Rem", "ram"]
    assert normalize_tags(["a", "A", None, 3, " b ", ""]) == ["a", "b"]
    assert normalize_tags(None) == []
    assert normalize_tags(42) == []


@pytest.mark.parametrize("url,ok", [
    ("https://x.test/a.jpg", True), ("http://x.test/a.jpg", True),
    ("HTTPS://x.test/a.jpg", True), ("  https://x.test/a.jpg ", True),
    ("file:///etc/passwd", False), ("ftp://x.test/a.jpg", False),
    ("data:image/png;base64,xx", False), ("//x.test/a.jpg", False),
    ("/a.jpg", False), ("https:///a.jpg", False), ("", False),
    (None, False), (["https://x.test/a.jpg"], False),
    ("https://x.test/a b.jpg", False),
])
def test_http_url_only(url, ok):
    assert http_url(url) is ok


def test_junk_amount_fails_closed_never_unlimited():
    for junk in ("junk", None, True, -5, float("nan"), float("inf")):
        assert clamp_limit(junk, 50) == 50
    assert clamp_limit(0, 50) == 0  # explicit unlimited stays


def test_worker_input_tags_deduped(master):
    assert NekosiaWorker("catgirl catgirl -x -x", 5, "safe", NET).tag \
        == "catgirl -x"
    assert SafebooruWorker("rem rem ram", 5, [], NET).original_tag == "rem ram"
    assert KonachanWorker("rem rem", 5, "", [], NET).original_tag == "rem"
    assert YandeWorker("rem rem", 5, "", NET).original_tag == "rem"
    assert DanbooruWorker("rem rem", 5, "", [], NET).original_tag == "rem"
    assert GelbooruWorker("rem rem", 5, "", [], NET).original_tag == "rem"
    assert build_query("rem rem", "")[0] == "rem"


def test_worker_junk_amount_uses_default(master):
    assert YandeWorker("rem", "junk", "", NET).amount == 50
    assert NekosiaWorker("catgirl", -1, "safe", NET).amount == 50
