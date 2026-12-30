"""Cycle 58: path sanitize bytes/master, site-tag canon, PNG bounded,
norm_cat bool, tags dedupe, dim/empty-quote search, suggest collapse."""
import os

import pytest

import Rems_Dl
from core import shared


def test_sanitize_byte_budget_and_trailing_dot():
    out = shared.sanitize_path_component("あ" * 90)
    assert len(out.encode()) <= 240
    assert shared.sanitize_filename("image.") == "image"
    assert shared.sanitize_filename("image.jpg.") == "image.jpg"


@pytest.mark.skipif(os.name == "nt",
                    reason="a colon in a folder name cannot exist on Windows")
def test_safe_ensure_dir_preserves_existing_master(tmp_path):
    master = tmp_path / "My:Folder"
    master.mkdir()
    got = shared.safe_ensure_dir(str(master / "tag:name"))
    assert got == str(master / "tagname")
    assert os.path.isdir(got)


def test_extract_site_tags_canonical():
    assert shared.extract_site_tags(["danbooru", "Twitter", "twitter"],
                                    exclude="dan") == ["Twitter"]


def test_tags_dict_non_string_and_case_dedupe():
    out = shared.tags_dict_from_lists(["Cat", "cat", 123, None, "dog"],
                                      artists=["Rem", "rem"])
    assert out["tag"] == ["Cat", "dog"]
    assert out["artist"] == ["Rem"]


def test_norm_cat_bool():
    assert shared._norm_cat(True) == "tag"
    assert shared._norm_cat(1) == "artist"


def test_png_bounded_straddling_chunk(tmp_path):
    p = tmp_path / "a.png"
    payload = b"Rems_Dl\x00" + b"x" * 5000
    chunk = len(payload).to_bytes(4, "big") + b"tEXt" + payload + b"\x00" * 4
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk)
    assert shared.read_image_metadata_bounded(str(p), window=1024) is None
    assert shared.read_image_metadata_bounded(str(p)) is not None


def test_dim_quoted_neg_and_long_value():
    conds, rest = Rems_Dl._parse_dim_terms('"-h:800" rem')
    assert conds == [("height", "=", 800, True)]
    assert '"' not in rest
    conds, rest = Rems_Dl._parse_dim_terms("h:1000000000 rem")
    assert conds[0][2] == 999999999  # clamped, not truncated to 100000000


def test_empty_quoted_term_matches_nothing():
    assert Rems_Dl._parse_search_terms('""') == [("", False, True)]


def test_suggest_collapse_spaces():
    assert Rems_Dl._suggest_query({"query": "fire  k"}, underscore=True) == "fire_k"
