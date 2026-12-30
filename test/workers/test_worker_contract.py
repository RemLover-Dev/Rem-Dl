"""Unified worker contract conformance (workers/contract.py).

Every site worker must satisfy the same contract, with its genuine
differences declared in its WorkerSpec: entry point exists, the
adapter's call binds to the real signature with values in the right
slots, and the worker class shares BaseWorker. A new worker that skips the registry — or a signature
drift in an existing one — fails here, not in a live download.
"""
import importlib
import inspect

import pytest

from workers import BaseWorker
from workers.contract import SPECS, build_call_args, get_spec

JOB = {
    "tag": "some_tag", "category": "neko", "rating": "rating:g",
    "exclusions": ["bad_tag"], "method": "or", "sort_type": "score",
    "sort_order": "asc", "format": "gif", "user_id": "42",
    "exclude_ai": True,
}


def _module(spec):
    return importlib.import_module(f"workers.{spec.module}")


def test_registry_covers_every_worker_module():
    import pkgutil

    import workers
    modules = {m.name for m in pkgutil.iter_modules(workers.__path__)}
    declared = {spec.module for spec in SPECS}
    assert modules - declared == {"contract"}
    assert declared - modules == set()
    assert len({spec.site for spec in SPECS}) == len(SPECS)


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.site)
def test_entry_and_class_exist_and_share_base(spec):
    module = _module(spec)
    assert callable(getattr(module, spec.entry))
    cls = getattr(module, spec.worker_class)
    assert issubclass(cls, BaseWorker)
    assert inspect.iscoroutinefunction(cls.scraper_task)


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.site)
def test_adapter_call_binds_with_values_in_right_slots(spec):
    entry = getattr(_module(spec), spec.entry)
    args = build_call_args(spec, JOB, 50, {"net": True})
    bound = inspect.signature(entry).bind(*args).arguments
    values = list(bound.values())
    assert values[0] == JOB["category" if spec.input_kind == "category"
                             else "tag"]
    assert values[1] == 50
    assert {"net": True} in values
    if spec.exclusions:
        assert bound["exclusions"] == ["bad_tag"]
    if spec.rating_codes and spec.site != "safe":
        assert bound["rating"] == "rating:g"
    for field in spec.extra_fields:
        param = "fmt" if field == "format" else field
        assert bound[param] == JOB[field]


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.site)
def test_spec_declarations_are_sane(spec):
    assert spec.input_kind in ("tag", "category")
    assert spec.auth in ("none", "optional", "required")
    if spec.auth == "required":
        assert spec.auth_env
    for code in spec.rating_codes:
        assert code in {"g", "s", "q", "e", "safe", "suggestive",
                        "borderline", "explicit"}


def test_unknown_site_has_no_spec():
    assert get_spec("nope") is None
    assert get_spec(None) is None


def test_nekosia_rating_default_is_safe():
    spec = get_spec("nekosia")
    args = build_call_args(spec, {"tag": "catgirl"}, 50, {})
    assert args[2] == "safe"


def test_finish_summary_variants_match_worker_wording():
    from core.shared import BaseDownloader

    worker = BaseDownloader.__new__(BaseDownloader)
    logs, warned = [], []
    worker.log = logs.append
    worker.check_amount_warning = warned.append
    worker.finish_summary(0)
    worker.finish_summary(3)
    worker.finish_summary(0, enqueued=True)
    worker.finish_summary(1, enqueued=True)
    worker.finish_summary(2, enqueued=True)
    worker.finish_summary(0, completing=True)
    worker.finish_summary(1, completing=True)
    assert logs == [
        "No new images to download.",
        "Enqueued 1 item.",
        "Enqueued 2 items.",
        "No new images to download.",
        "Enqueued 1 items. Completing downloads...",
    ]
    assert warned == [3]
