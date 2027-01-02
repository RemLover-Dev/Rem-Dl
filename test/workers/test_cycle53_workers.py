"""Cycle 53 regression pins: workers batch A deep-read fixes.

Rating safety first: duplicate codes must not collapse to All Ratings,
typed-but-unrecognized ratings fail closed, Nekosia Suggestive files
under Sensitive (not Safe), nekos.life lewd/gasm are explicit.
"""
import pytest

from workers import parse_rating_codes
from workers.danbooru import DanbooruWorker
from workers.gelbooru import build_query
from workers.konachan import KonachanWorker
from workers.nekos_best import NekosBestWorker
from workers.nekos_life import NekosLifeWorker
from workers.nekosapi import NekosApiWorker
from workers.nekosia import NekosiaWorker
from workers.rule34 import Rule34Worker
from workers.sankaku import SankakuWorker
from workers.yande import YandeWorker

NET_CONFIG = {
    "anti_ban_pause": 0.0,
    "download_retries": 1,
    "use_proxy": False,
    "api_timeout": 5,
}


@pytest.fixture
def master(tmp_path, monkeypatch):
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    return tmp_path


def test_parse_rating_codes_dedupes_and_flags_invalid():
    code_of = {"rating:s": "s", "rating:q": "q", "rating:e": "e"}
    assert parse_rating_codes("rating:s rating:s rating:s", code_of) == (["s"], False)
    assert parse_rating_codes("RATING:S, rating:q", code_of) == (["s", "q"], False)
    assert parse_rating_codes("rating:banana", code_of) == ([], True)
    assert parse_rating_codes("", code_of) == ([], False)
    assert parse_rating_codes(None, code_of) == ([], False)
    assert parse_rating_codes(["rating:s"], code_of)[1] is True


@pytest.mark.parametrize("cls,args", [
    (YandeWorker, ("rem", 10)),
    (KonachanWorker, ("rem", 10)),
    (SankakuWorker, ("rem", 10)),
])
def test_duplicate_rating_does_not_become_all(master, cls, args):
    extra = () if cls is YandeWorker else ([],)
    w = cls(*args, "rating:s rating:s rating:s", *extra, NET_CONFIG)
    assert w.rating_allowed == {"s"}
    assert w.api_tag == "rem rating:s"
    assert w.rating_display == "Safe"


def test_danbooru_duplicate_and_uppercase_rating(master):
    w = DanbooruWorker("rem", 10, "RATING:G rating:g", [], NET_CONFIG)
    assert w.rating_allowed == {"g"}
    assert w.api_tag == "rem rating:g"
    assert w.rating_display == "Safe"
    bad = DanbooruWorker("rem", 10, "rating:banana", [], NET_CONFIG)
    assert bad.rating_allowed == {"__invalid__"}


def test_gelbooru_build_query_dedupe_and_fail_closed():
    api_tag, allowed, display = build_query("rem", "rating:g rating:g rating:g rating:g")
    assert api_tag == "rem rating:general"
    assert allowed == {"general"}
    assert display == "Safe"
    api_tag, allowed, _ = build_query("rem", "rating:banana")
    assert allowed == {"__invalid__"}
    assert "rating:__invalid__" in api_tag


def test_nekosia_suggestive_is_sensitive_not_safe(master):
    w = NekosiaWorker("catgirl", 10, "suggestive", NET_CONFIG)
    assert w.rating == "suggestive"
    assert w.rating_label == "Sensitive"
    assert w.rating_canon == "sensitive"
    assert w.rating_dir.endswith("Sensitive")
    # unknown/typo rating normalizes to safe for param AND folder
    w2 = NekosiaWorker("catgirl", 10, "explicit", NET_CONFIG)
    assert (w2.rating, w2.rating_label) == ("safe", "Safe")
    w3 = NekosiaWorker(None, 10, None, NET_CONFIG)
    assert w3.category == "catgirl" and w3.rating == "safe"


def test_nekosapi_aliases_commas_and_fail_closed(master):
    w = NekosApiWorker("catgirl", 10, "sensitive,questionable", NET_CONFIG)
    assert w.rating_allowed == {"suggestive", "borderline"}
    bad = NekosApiWorker("catgirl", 10, "safee", NET_CONFIG)
    assert bad.rating_allowed == {"__invalid__"}


def test_nekos_life_lewd_gasm_explicit(master):
    assert NekosLifeWorker("lewd", 10, NET_CONFIG).rating_canon == "explicit"
    assert NekosLifeWorker("gasm", 10, NET_CONFIG).rating_canon == "explicit"
    assert NekosLifeWorker("neko", 10, NET_CONFIG).rating_canon == "safe"
    w = NekosLifeWorker(None, 10, NET_CONFIG)
    assert w.category == "neko"
    assert w.fetch_url.endswith("/img/neko")


def test_nekos_best_dedupes_categories(master):
    w = NekosBestWorker("neko neko waifu neko", 10, NET_CONFIG)
    assert w.categories == ["neko", "waifu"]


def test_rule34_sort_allowlist_and_exclusions_guard(master):
    w = Rule34Worker("rem", 10, "and", "id rating:safe", "sideways",
                     "-video", NET_CONFIG)
    assert w.sort_type == "id" and w.sort_order == "desc"
    assert w.exclusions == []
    assert w.api_tags == ["rem", "sort:id"]
    w2 = Rule34Worker("a&limit=1 b#c", 10, "or", "score", "asc", [], NET_CONFIG)
    assert all("&" not in t and "#" not in t for t in w2.api_tags)
