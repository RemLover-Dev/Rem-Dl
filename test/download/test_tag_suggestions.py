import pytest

pytestmark = pytest.mark.usefixtures("bypass_access_guard")
import Rems_Dl


def _merge(monkeypatch, learned, online, query="zani"):
    monkeypatch.setattr(
        Rems_Dl.DatabaseManager,
        "get_learned_suggestions",
        lambda site, q, limit=50: list(learned),
    )
    return Rems_Dl._merge_learned_and_online("yande", query, online)


def test_online_popularity_order_survives_learned(monkeypatch):
    # yande/konachan hand back order=count (258, 3, 1) — a learned tag that
    # also exists online must not jump above the more popular one
    out = _merge(monkeypatch, ["zani_journey", "zani"], ["zani", "zani_journey", "zania"])
    assert out == ["zani", "zani_journey", "zania"]


def test_learned_only_tags_pin_ahead(monkeypatch):
    out = _merge(monkeypatch, ["zani_custom", "zani"], ["zani", "zania"])
    assert out == ["zani_custom", "zani", "zania"]


def test_online_is_deduped_case_insensitively(monkeypatch):
    out = _merge(monkeypatch, [], ["Zani", "zani", "Zania"])
    assert out == ["Zani", "Zania"]


def test_learned_is_deduped_case_insensitively(monkeypatch):
    out = _merge(monkeypatch, ["zani", "Zani"], [])
    assert out == ["zani"]


def test_dict_online_entries_keep_name(monkeypatch):
    out = _merge(monkeypatch, [], [{"name": "zani"}])
    assert out == [{"name": "zani"}]


def test_learned_suggestions_match_space_typed_query(monkeypatch):
    # "fire k" typed with a space must still hit learned "fire_keeper".
    # Suggestions read the live cache directly (no all-sites deepcopy
    # per keystroke), so seed the cache itself.
    import core.database as database_mod
    monkeypatch.setattr(
        database_mod, "_learned_cache",
        {"kona": ["fire_keeper", "fire_girl", "cat"]})
    assert Rems_Dl.DatabaseManager.get_learned_suggestions("kona", "fire k") == ["fire_keeper"]
    # ...and the reverse: underscored query hits a space-stored learned tag
    monkeypatch.setattr(
        database_mod, "_learned_cache", {"kona": ["fire keeper"]})
    assert Rems_Dl.DatabaseManager.get_learned_suggestions("kona", "fire_k") == ["fire keeper"]


def test_kona_suggest_query_normalizes_spaces(monkeypatch):
    # typed "fire k" must reach konachan as name=fire_k* — spaces return nothing
    seen = {}
    monkeypatch.setattr(
        Rems_Dl, "_live_tag_suggest",
        lambda session, url, params=None, timeout=5: (seen.update(params=params) or ["fire_keeper"]),
    )
    monkeypatch.setattr(
        Rems_Dl.DatabaseManager, "get_learned_suggestions",
        lambda site, q, limit=50: [],
    )
    Rems_Dl.app.config["TESTING"] = True
    H = {"User-Agent": "RemsDlDesktopApp/1.0"}
    with Rems_Dl.app.test_client() as client:
        r = client.post("/api/tags/kona", json={"query": "fire k"}, headers=H)
    assert r.status_code == 200
    assert "fire_k" in (seen.get("params") or {}).get("name", "")
    assert r.get_json() == ["fire_keeper"]


class _StreamResp:
    status_code = 200

    def __init__(self, chunks):
        self._chunks = chunks
        self.closed = False
        self.yielded = 0

    def iter_content(self, chunk_size=65536):
        for chunk in self._chunks:
            self.yielded += 1
            yield chunk

    def close(self):
        self.closed = True


def test_suggest_body_cap_streams_and_closes():
    big = _StreamResp([b"x" * 600_000, b"y" * 600_000, b"z" * 600_000])
    assert Rems_Dl._suggest_bytes(big) is None
    assert big.yielded == 2  # stopped at the cap, never drained the body
    assert big.closed is True
    ok = _StreamResp([b'[{"value": "rem"}]'])
    assert Rems_Dl._suggest_json(ok) == [{"value": "rem"}]


def test_live_tag_suggest_over_cap_returns_empty():
    class _Session:
        def get(self, url, **kw):
            assert kw.get("stream") is True
            return _StreamResp([b"[" + b'"a",' * 400_000 + b'"b"]'])

    assert Rems_Dl._live_tag_suggest(
        _Session(), "https://safebooru.org/autocomplete.php") == []


def test_zerochan_subtags_rejects_path_changing_tags(monkeypatch):
    # The tag becomes a URL path segment: separators/query/fragment/
    # escapes/dot-segments must never reach the request (partial SSRF).
    calls = []
    monkeypatch.setattr(Rems_Dl, "_suggest_session",
                        lambda data, site: calls.append(site))
    with Rems_Dl.app.test_client() as client:
        for tag in ("../admin", "a/b", "a\\b", "a?x=1", "a#frag",
                    "%2e%2e", "..", ".", "a .. b"):
            r = client.post("/api/tags/zerochan/subtags", json={"tag": tag})
            assert r.status_code == 200
            assert r.get_json() == []
    assert calls == []
