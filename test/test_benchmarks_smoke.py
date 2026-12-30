"""Benchmarks rot silently when the code they measure moves.

All three tools/benchmarks scripts were broken at once (cycle 52): the
display one missed new globals, the thumbnail one fed sources outside
the allowed roots, the search one called the API without a token.
Importing them catches syntax/import rot; running the display
benchmark's core catches missing-global rot. The search/thumbnail
benchmarks stay manual (multi-second synthetic datasets).
"""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "tools" / "benchmarks"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, BENCH / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_benchmarks_import():
    for name in ("benchmark_display_jobs", "benchmark_search",
                 "benchmark_thumbnail_cache"):
        _load(name)


def test_display_benchmark_runs_against_current_source():
    bench = _load("benchmark_display_jobs")
    source = (ROOT / "Rems_Dl.py").read_text(encoding="utf-8")
    elapsed = bench.run(source, True)
    assert elapsed > 0
