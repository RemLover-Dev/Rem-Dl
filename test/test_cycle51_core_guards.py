"""Cycle 51: remaining core modules (jxl/*, md5_refetch, media sandbox/
worker, watchers engine) deep-read fixes."""
import json
import math
import os

import pytest

from core import md5_refetch, media_sandbox
from core import watchers
from core.jxl import codec, cpu, progress, resources


# ---------- watchers store / validation ----------

def _store(tmp_path, monkeypatch, payload):
    f = tmp_path / "watchers.json"
    f.write_text(json.dumps(payload))
    monkeypatch.setattr(watchers, "WATCHERS_FILE", str(f))
    return f


def test_wrong_shape_store_does_not_kill_scheduler(tmp_path, monkeypatch):
    _store(tmp_path, monkeypatch, {"watchers": {"nope": 1}})
    assert watchers.list_watchers() == []
    _store(tmp_path, monkeypatch, {"watchers": [
        "junk", {"no_id": True},
        {"watcher_id": "w1", "source": "danbooru", "tags": "x",
         "interval_minutes": -5, "last_checked_at": "abc",
         "scan_pid": "zz", "baseline_at": "abc", "last_seen_post_id": 42,
         "enabled": True}]})
    (w,) = watchers.list_watchers()
    assert w["interval_minutes"] == 5
    assert w["last_checked_at"] == 0
    assert w["scan_pid"] == 0
    assert w["baseline_at"] is None
    assert w["last_seen_post_id"] == "42"
    assert w["tags"] == []
    assert watchers.due_watchers(now=10**10)  # no crash


def test_clean_rejects_inf_interval_and_string_enabled():
    assert watchers._clean({"interval_minutes": float("inf")})[1]
    assert watchers._clean({"enabled": "false"})[1]
    assert watchers._clean({"tags": ["x"] * 51})[1]
    out, err = watchers._clean({"ratings": ["rating:s", "rating:s"]})
    assert not err and out["ratings"] == ["rating:s"]


def test_create_honors_enabled_false(tmp_path, monkeypatch):
    _store(tmp_path, monkeypatch, {"watchers": []})
    w, err = watchers.create({"source": "danbooru", "tags": ["a"],
                              "enabled": False})
    assert not err and w["enabled"] is False


def test_update_config_change_makes_due(tmp_path, monkeypatch):
    _store(tmp_path, monkeypatch, {"watchers": []})
    w, _ = watchers.create({"source": "danbooru", "tags": ["a"]})
    watchers._set_runtime(w["watcher_id"], {"last_checked_at": 9999999999})
    w2, err = watchers.update(w["watcher_id"], {"tags": ["b"]})
    assert not err and w2["last_checked_at"] == 0


def test_unknown_source_is_error_not_gelbooru():
    with pytest.raises(ValueError):
        watchers._source("nope")


def test_ts_flex_numeric_string_and_naive_utc():
    assert watchers._ts_flex("1700000000") == 1700000000.0
    assert watchers._ts_flex("2023-11-14T22:13:20") == pytest.approx(1700000000, abs=1)


def test_ts_flex_non_finite_numeric_is_unparseable():
    # inf would pin the baseline cutoff in the future forever; nan
    # poisons every comparison — both read as 0 like "inf"/"nan" strings
    assert watchers._ts_flex(math.inf) == 0.0
    assert watchers._ts_flex(-math.inf) == 0.0
    assert watchers._ts_flex(math.nan) == 0.0
    assert watchers._ts_flex(1700000000) == 1700000000.0


def test_collect_drops_idless_and_keep_crashes():
    posts = [{"id": 3}, {"no": "id"}, {"id": 2}, {"id": 1}]
    fresh, reached = watchers._collect(
        posts, "1", [], lambda p: (_ for _ in ()).throw(RuntimeError())
        if p["id"] == 3 else True)
    assert reached and [p["id"] for p in fresh] == [2]


def test_error_string_redacts_credentials(tmp_path, monkeypatch):
    _store(tmp_path, monkeypatch, {"watchers": []})
    watchers.create({"source": "danbooru", "tags": ["a"]})

    def boom(*a, **k):
        raise RuntimeError(
            "GET https://danbooru.donmai.us/posts.json?api_key=SECRET123&login=bob failed")
    monkeypatch.setattr(watchers.danbooru, "fetch", boom)
    res = watchers.check_watcher(watchers.list_watchers()[0])
    assert "SECRET123" not in res["error"]
    assert "SECRET123" not in watchers.list_watchers()[0]["error"]


def test_pool_size_clamped(monkeypatch):
    monkeypatch.setattr(watchers, "get_settings",
                        lambda: {"req_rate_limit": 10000})
    assert watchers._pool_size() == 16
    monkeypatch.setattr(watchers, "get_settings",
                        lambda: {"req_rate_limit": float("inf")})
    assert watchers._pool_size() == 4


# ---------- jxl ----------

def test_options_type_checks():
    with pytest.raises(ValueError):
        codec.Options(quality="90").validate()
    with pytest.raises(ValueError):
        codec.Options(effort=True).validate()
    codec.Options(quality=90, effort=5).validate()


def test_cpu_cap_matches_highbit():
    assert cpu.MAX_THREADS == 256
    assert cpu.conversion_threads() <= 256


def test_progress_nan_does_not_poison():
    progress.observe("lossless", 5, float("nan"), 1_000_000)
    progress.observe("lossless", 5, 1.0, float("inf"))
    assert math.isfinite(progress.eta_seconds(1_000_000, "lossless", 5))
    assert progress.fraction(0, float("nan"), 10) == 0.0


def test_plan_invalid_record_dims_raise_off_display(tmp_path, monkeypatch):
    import core.jxl.metadata as meta
    p = tmp_path / "x.jxl"
    p.write_bytes(b"\x00" * 64)
    monkeypatch.setattr(meta, "read_record",
                        lambda path: {"width": "x", "height": 10})
    with pytest.raises(ValueError):
        resources.plan(p, "restore")


# ---------- media sandbox ----------

def test_validate_argv():
    with pytest.raises(ValueError):
        media_sandbox._validate_argv([])
    with pytest.raises(ValueError):
        media_sandbox._validate_argv("ffmpeg -i x")
    media_sandbox._validate_argv(["ffmpeg", "a\nb.png"])  # legal filename


def test_run_media_timeout_none_and_shell_stripped():
    kw = media_sandbox._spawn_kwargs({"shell": True})
    assert "shell" not in kw
    if os.name == "posix":
        assert kw["start_new_session"] is True


def test_worker_result_last_json_line(monkeypatch):
    class R:
        returncode = 0
        stdout = 'warning\n{"ok": true}\ntrailing warning\n'
    monkeypatch.setattr(media_sandbox, "run_media", lambda *a, **k: R())
    assert media_sandbox.run_media_python("thumb", {}) == {"ok": True}


# ---------- md5_refetch ----------

def test_danbooru_id_ascii_and_leading_zeros():
    assert md5_refetch._danbooru_id({"filename": "00123.jpg"}) == "123"
    assert md5_refetch._danbooru_id({"filename": "١٢٣.jpg"}) is None
    assert md5_refetch._danbooru_id({"filename": "9" * 31 + ".jpg"}) is None


def test_is_ours_boundary_md5():
    md5 = "a" * 32
    assert not md5_refetch._is_ours({"file_url": f"https://x/b{md5}b.jpg"}, md5)
    assert md5_refetch._is_ours({"file_url": f"https://x/{md5}.jpg"}, md5)


def test_buckets_rejects_injection_tags():
    tags = md5_refetch._buckets(
        {"tags": ["ok_tag", "evil\nsite:fake", {"x": 1}, "two words"]},
        "danbooru", {})
    assert tags["tag"] == ["ok_tag"]


def test_upgrade_rejects_non_cdn_url(tmp_path):
    f = tmp_path / "123.jpg"
    f.write_bytes(b"x")
    post = {"file_url": "http://127.0.0.1:8080/admin", "md5": "a" * 32}
    assert md5_refetch._upgrade(str(f), post) is False
    post = {"file_url": "https://cdn.donmai.us/x.png", "md5": "a" * 32,
            "file_ext": "png"}
    assert md5_refetch._upgrade(str(f), post) is False  # ext mismatch


def test_poison_entry_does_not_abort_heal(monkeypatch):
    entries = [{"site": 123, "filename": "a.jpg"},
               {"site": "gsbooru", "filename": "b.jpg", "filepath": "b.jpg"}]
    monkeypatch.setattr(md5_refetch.shared, "load_tag_caches", lambda: {})
    stats = md5_refetch.refetch_entries(entries, embed=False)
    assert stats["failed"] == 1
    assert sum(stats.values()) == 2


def test_refetch_single_flight():
    assert md5_refetch._RUN_LOCK.acquire(blocking=False)
    try:
        stats = md5_refetch.refetch_entries([], embed=False)
        assert stats["busy"] == 1
    finally:
        md5_refetch._RUN_LOCK.release()
