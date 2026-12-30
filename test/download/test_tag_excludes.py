from core import tag_excludes


def test_apply_appends_negatives():
    tag_excludes.save("gelbooru", ["guro", "1boy"])
    assert tag_excludes.apply("gelbooru", "rem") == "rem -guro -1boy"


def test_apply_skips_tags_already_negated():
    tag_excludes.save("dan", ["guro"])
    assert tag_excludes.apply("dan", "rem -guro") == "rem -guro"


def test_dan_rejects_more_than_two():
    tags, err = tag_excludes.save("dan", ["a", "b", "c"])
    assert tags is None
    assert "at most 2" in err
    tag_excludes.save("dan", ["a", "b"])
    assert tag_excludes.apply("dan", "rem") == "rem -a -b"


def test_unsupported_site_is_rejected_and_ignored():
    tags, err = tag_excludes.save("x", ["a"])
    assert tags is None and err
    assert tag_excludes.apply("x", "rem") == "rem"


def test_zero_keeps_case_and_uses_commas():
    tag_excludes.save("zero", ["Ines (Arknights)", "solo"])
    assert tag_excludes.get("zero") == ["Ines (Arknights)", "solo"]
    assert (tag_excludes.apply("zero", "Kafka (Honkai: Star Rail)")
            == "Kafka (Honkai: Star Rail),-Ines (Arknights),-solo")


def test_space_tag_sites_keep_one_tag():
    tag_excludes.save("anime_dl", ["kafka (honkai: star rail)"])
    assert tag_excludes.get("anime_dl") == ["kafka (honkai: star rail)"]
    assert (tag_excludes.apply("anime_dl", "hutao")
            == "hutao -kafka (honkai: star rail)")


def test_nekosapi_uses_commas():
    tag_excludes.save("nekosapi", ["solo"])
    assert tag_excludes.apply("nekosapi", "kemonomimi") == "kemonomimi,-solo"


def test_all_returns_cleaned_tags_for_every_site():
    tag_excludes.save("gelbooru", ["Guro"])
    tag_excludes.save("zero", ["Ines (Arknights)"])
    every = tag_excludes.all_tags()
    assert every["gelbooru"] == ["guro"]
    assert every["zero"] == ["Ines (Arknights)"]
    assert set(every) == set(tag_excludes.SITES)


def test_strip_removes_positive_excludes_and_keeps_negatives():
    tag_excludes.save("gelbooru", ["solo", "1boy"])
    assert tag_excludes.strip("gelbooru", "rem solo") == "rem"
    assert tag_excludes.strip("gelbooru", "solo") == ""
    assert tag_excludes.strip("gelbooru", "rem -solo") == "rem -solo"


def test_strip_handles_comma_sites():
    tag_excludes.save("zero", ["Ines (Arknights)"])
    assert (tag_excludes.strip("zero", "Kafka (Honkai: Star Rail),Ines (Arknights)")
            == "Kafka (Honkai: Star Rail)")


def test_dispatch_worker_applies_excludes(monkeypatch):
    import Rems_Dl

    captured = {}
    monkeypatch.setattr("workers.danbooru.worker_danbooru",
                        lambda tag, *a, **k: captured.update(tag=tag))
    monkeypatch.setattr(Rems_Dl.DatabaseManager, "add_tag_history", lambda *a, **k: None)
    monkeypatch.setattr(Rems_Dl.DatabaseManager, "add_learned_tag", lambda *a, **k: None)
    tag_excludes.save("dan", ["guro"])

    Rems_Dl._dispatch_worker({"worker": "dan", "tag": "rem", "limit": "1"})

    assert captured["tag"] == "rem -guro"


def test_dispatch_worker_passes_space_tag_excludes_separately(monkeypatch):
    import Rems_Dl

    captured = {}
    monkeypatch.setattr("workers.anime_dl.worker_anime_dl",
                        lambda tag, amount, net, ex: captured.update(tag=tag, ex=ex))
    monkeypatch.setattr(Rems_Dl.DatabaseManager, "add_tag_history", lambda *a, **k: None)
    monkeypatch.setattr(Rems_Dl.DatabaseManager, "add_learned_tag", lambda *a, **k: None)
    tag_excludes.save("anime_dl", ["kafka (honkai: star rail)"])

    Rems_Dl._dispatch_worker({"worker": "anime_dl", "tag": "hutao", "limit": "1"})

    assert captured["tag"] == "hutao"
    assert captured["ex"] == ["kafka (honkai: star rail)"]


def test_save_rejects_type_confused_input_without_wiping():
    tag_excludes.save("dan", ["guro"])
    for bad in ("a,b", None, True, 42, {"guro": 1}, [123, None]):
        tags, err = tag_excludes.save("dan", bad)
        assert tags is None and err
        assert tag_excludes.get("dan") == ["guro"]


def test_zero_strip_and_dedupe_are_case_insensitive():
    tags, _ = tag_excludes.save("zero", ["Ines (Arknights)", "Solo", "solo"])
    assert tags == ["Ines (Arknights)", "Solo"]
    assert tag_excludes.strip("zero", "ines (arknights),hutao") == "hutao"


def test_dan_apply_respects_three_tag_budget():
    tag_excludes.save("dan", ["a", "b"])
    assert tag_excludes.apply("dan", "x y") == "x y -a"
    assert tag_excludes.apply("dan", "x y z rating:safe") == "x y z rating:safe"
    assert tag_excludes.apply("dan", "x rating:safe") == "x rating:safe -a -b"


def test_save_rejects_query_syntax_and_empty_tags():
    for bad in (["*"], ["~guro"], ["(guro"], ["guro*"], ["-"], ["x" * 201]):
        tags, err = tag_excludes.save("gelbooru", bad)
        assert tags is None and err
    tags, err = tag_excludes.save("zero", ["a,b"])
    assert tags is None and "':'" not in err
    assert tag_excludes.save("zero", ["Ines (Arknights)"])[0]


def test_apply_normalizes_comma_sites_and_empty_tag():
    tag_excludes.save("nekosapi", ["solo"])
    assert tag_excludes.apply("nekosapi", "kemonomimi,") == "kemonomimi,-solo"
    assert tag_excludes.apply("nekosapi", ",kemonomimi") == "kemonomimi,-solo"
    tag_excludes.save("gelbooru", ["guro"])
    assert tag_excludes.apply("gelbooru", "") == "-guro"
    assert tag_excludes.apply("gelbooru", "rem --guro") == "rem --guro -guro"


def test_strip_noop_returns_original_and_drops_bare_dash():
    tag_excludes.save("gelbooru", ["solo"])
    assert tag_excludes.strip("gelbooru", "rem  hutao") == "rem  hutao"
    assert tag_excludes.strip("gelbooru", "rem - solo") == "rem"


def test_underscore_variants_canonicalized():
    tags, _ = tag_excludes.save(
        "gelbooru", ["_solo_", "long__hair", "long hair", "long_hair"])
    assert tags == ["solo", "long_hair"]


def test_parenthesized_qualifier_tags_allowed():
    tags, err = tag_excludes.save("dan", ["hatsune_miku_(vocaloid)"])
    assert tags == ["hatsune_miku_(vocaloid)"] and not err
    tags, _ = tag_excludes.save("gelbooru", ["---guro"])
    assert tags == ["guro"] == tag_excludes.get("gelbooru")
    assert tag_excludes.apply("gelbooru", "rem") == "rem -guro"
