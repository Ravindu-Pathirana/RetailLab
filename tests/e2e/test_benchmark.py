"""The benchmark end to end at a small size (Task 43, requirement 6.1).

scripts/benchmark.py builds its own database from sql/, replays a generated dataset day by day, times the
monthly sales query and drops the database again. Here with 10,000 sales lines and one repetition; the 0.5
million-line baseline is in Docs/performance/baseline.md. Needs no provided dataset.

Run locally: pytest -m e2e tests/e2e/test_benchmark.py   (~20 s)
"""

from __future__ import annotations

import importlib.util
import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from brightmart.config import load_settings
from brightmart.db import connect

pytestmark = pytest.mark.e2e

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "benchmark.py"
_spec = importlib.util.spec_from_file_location("benchmark", SCRIPT)
bench = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = bench
_spec.loader.exec_module(bench)

DATABASE = "RetailDW_BenchTest"


def _database_exists() -> bool:
    conn = connect(load_settings(), "master")
    try:
        return conn.execute("SELECT DB_ID(?)", DATABASE).fetchone()[0] is not None
    finally:
        conn.close()


def test_a_small_benchmark_times_every_run_and_leaves_no_database(tmp_path):
    out = tmp_path / "out"
    argv = ["--label", "small", "--sales-lines", "10000", "--repeat", "1", "--query-runs", "2"]
    argv += ["--database", DATABASE, "--out", str(out), "--work", str(tmp_path / "work")]

    assert bench.main(argv) == 0

    result = json.loads((out / "small.json").read_text(encoding="utf-8"))
    rep = result["repetitions"][0]
    assert [d["as_of"] for d in rep["days"]] == [
        "2026-11-27", "2026-11-28", "2026-11-29", "2026-11-30",
        "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
    ]  # fmt: skip
    assert len(rep["daily_run_seconds"]) == 7
    # the history load's phases come from audit.step_log and add up to (almost) the whole run
    phases = rep["days"][0]["phases"]
    assert phases["bronze"] > 0 and phases["silver"] > 0 and phases["gold"] > 0
    assert sum(phases.values()) <= rep["history_load_seconds"]
    # the query ran on a full warehouse: three years of months, gold = silver
    totals = rep["totals"]
    assert totals["months"] >= 36
    assert rep["monthly_query"]["rows"] > totals["months"]  # month x store
    assert len(rep["monthly_query"]["runs_seconds"]) == 2
    assert Decimal(totals["fact_sales_net_sales"]) == Decimal(totals["silver_net_sales"])
    # a small dataset meets every target easily
    assert all(m["meets_target"] for m in result["summary"].values())
    assert result["sql_server"]["max_server_memory_mb"] > 0
    assert "| History load (Day 0 run) |" in (out / "small.md").read_text(encoding="utf-8")
    # it cleans up after itself
    assert not _database_exists()
    assert (tmp_path / "work" / "dataset" / "Landing").is_dir()  # --work given: the data is kept
