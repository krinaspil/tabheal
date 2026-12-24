"""Smoke tests for the reproducible tabheal benchmark suite."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType


def _load_benchmark_module() -> ModuleType:
    """Load benchmarks/run_benchmark.py without mutating sys.path."""
    bench_path = Path(__file__).resolve().parent.parent / "benchmarks" / "run_benchmark.py"
    spec = importlib.util.spec_from_file_location("run_benchmark", bench_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["run_benchmark"] = module
    spec.loader.exec_module(module)
    return module


def test_benchmark_smoke_50_rows() -> None:
    """Verify benchmark generates all fixtures, runs all methods, and recovers 100% accurately."""
    bench = _load_benchmark_module()
    metrics = bench.run_benchmark(rows=50)

    assert len(metrics) == 9
    fixtures = {m.fixture for m in metrics}
    assert fixtures == {
        "vendor_eu_cp1252.csv",
        "vendor_in_bom.csv",
        "vendor_merged.xlsx",
    }

    tabheal_metrics = [m for m in metrics if m.method.startswith("tabheal.")]
    assert len(tabheal_metrics) == 6
    for m in tabheal_metrics:
        assert m.status == "OK"
        assert m.clean_recovered == m.expected_clean
        assert m.bad_quarantined == m.expected_bad
        assert m.corrupted_or_missed == 0
        assert m.latency_ms > 0.0
        assert m.throughput_rps > 0.0

    table = bench.format_markdown_table(metrics)
    assert "vendor_eu_cp1252.csv" in table
    assert "tabheal.heal" in table
    assert "tabheal.replay" in table
