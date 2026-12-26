"""The benchmark script (Task 43, requirement 6.1): what it times, which database it may drop, how it reports.

The timed run itself needs SQL Server: tests/e2e/test_benchmark.py runs it at a small size. The 0.5 million
line baseline is in Docs/performance/baseline.md.
"""

from __future__ import annotations

import importlib.util
import statistics
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "benchmark.py"
_spec = importlib.util.spec_from_file_location("benchmark", SCRIPT)
bench = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = bench
_spec.loader.exec_module(bench)

SETTINGS = SimpleNamespace(sql_database="RetailDW", test_sql_database="RetailDW_Test")


def test_the_timed_query_is_the_monthly_sales_query_of_the_sql_readme():
    # 6.1 times the same query the report must match (7.2): one text, in sql/README.md
    assert bench.MONTHLY_QUERY in (REPO / "sql" / "README.md").read_text(encoding="utf-8")
    assert "gold.vw_monthly_sales" in bench.MONTHLY_QUERY


def test_the_targets_are_the_briefs():
    assert bench.TARGETS == {"history_load": 600.0, "daily_run": 120.0, "monthly_query": 2.0}


@pytest.mark.parametrize("name", ["RetailDW", "retaildw", "RetailDW_Test", "RETAILDW_TEST"])
def test_it_never_drops_the_real_or_the_test_database(name):
    with pytest.raises(ValueError, match="drops its database"):
        bench.check_database_name(name, SETTINGS)


@pytest.mark.parametrize("name", ["", "1Perf", "Perf]; DROP DATABASE RetailDW; --", "Retail DW", "a-b"])
def test_it_takes_only_a_plain_database_name(name):
    # the name goes into DROP DATABASE [..]: letters, digits and _ only
    with pytest.raises(ValueError, match="letters, digits"):
        bench.check_database_name(name, SETTINGS)


def test_a_perf_database_is_fine():
    assert bench.check_database_name("RetailDW_Perf", SETTINGS) == "RetailDW_Perf"


def test_main_refuses_the_test_database_before_touching_anything(env, monkeypatch, tmp_path):
    monkeypatch.setenv("TEST_SQL_DATABASE", "RetailDW_Test")
    monkeypatch.setattr(bench, "machine_info", lambda: pytest.fail("must stop before the laptop is read"))
    out = tmp_path / "out"
    assert bench.main(["--label", "x", "--database", "RetailDW_Test", "--out", str(out)]) == 2
    assert not out.exists()


@pytest.mark.parametrize(
    ("step", "phase"),
    [
        ("discover", "discover"),
        ("bronze", "bronze"),
        ("silver pos_sales", "silver"),
        ("silver recheck_late_returns", "silver"),
        ("silver plan", "silver"),
        ("gold fact_sales", "gold"),
        ("check reconcile_gold", "check"),
        ("something else", "other"),
        ("", "other"),
    ],
)
def test_steps_are_grouped_by_their_layer(step, phase):
    assert bench.phase_of(step) == phase


def _rep(history: float, daily: list[float], query: list[float]) -> dict:
    phases = {"discover": 0.1, "bronze": 1.0, "silver": 2.0, "gold": 0.5, "check": 0.2}
    days = [{"as_of": "2026-11-27", "seconds": history, "phases": phases, "slowest_steps": []}]
    days += [
        {"as_of": f"2026-11-{28 + i}", "seconds": s, "phases": phases, "slowest_steps": []}
        for i, s in enumerate(daily)
    ]
    return {
        "history_load_seconds": history,
        "daily_run_seconds": daily,
        "days": days,
        "history_slowest_steps": [{"step": "bronze", "source": "pos_sales", "rows": 10, "seconds": 0.5}],
        "monthly_query": {"rows": 452, "median_seconds": statistics.median(query), "runs_seconds": query},
        "totals": {
            "fact_sales_rows": 10,
            "fact_sales_net_sales": "1.00",
            "silver_net_sales": "1.00",
            "fact_returns_rows": 1,
            "stores": 13,
            "months": 38,
            "database_size_mb": 100,
        },
    }


def test_the_summary_takes_the_median_and_judges_the_worst_run():
    reps = [_rep(100, [1, 2, 3], [0.5, 0.6]), _rep(700, [1, 2, 130], [0.7, 2.5]), _rep(120, [1, 1, 1], [0.4])]
    s = bench.summarize(reps)
    assert s["history_load"] == {
        "median_seconds": 120,
        "worst_seconds": 700,
        "target_seconds": 600.0,
        "meets_target": False,  # one repetition over 10 minutes is a miss, even if the median is fine
    }
    assert s["daily_run"]["median_seconds"] == 3  # slowest daily run of each repetition: 3, 130, 1
    assert s["daily_run"]["meets_target"] is False
    assert s["monthly_query"]["median_seconds"] == 0.6  # over every timed run of every repetition
    assert s["monthly_query"]["worst_seconds"] == 2.5


def test_the_report_shows_every_measure_and_the_laptop():
    reps = [_rep(100, [1.5, 2.0], [0.5, 0.6])]
    result = {
        "label": "baseline",
        "started_at": "2026-12-26T11:00:00",
        "commit": "abc1234",
        "sales_lines": 500_000,
        "seed": 42,
        "repetitions": reps,
        "summary": bench.summarize(reps),
        "machine": {
            "python": "3.12.10",
            "cpu": "Some CPU",
            "cores": 6,
            "logical_processors": 12,
            "memory_gb": 7.8,
            "os": "Windows 11",
            "disks": [{"name": "NVMe disk", "media": "SSD", "bus": "NVMe", "size_gb": 256}],
        },
        "sql_server": {"version": "17.0", "edition": "Developer", "max_server_memory_mb": 3072, "maxdop": 12},
    }
    text = bench.markdown(result)
    assert "| History load (Day 0 run) | 100.0 s | 100.0 s | < 600.0 s | yes |" in text
    assert "| Daily run (slowest of the 7) | 2.00 s | 2.00 s | < 120.0 s | yes |" in text
    assert "| Monthly sales query (warm) | 0.55 s | 0.60 s | < 2.00 s | yes |" in text
    assert "| 2026-11-28 | 1.5 |" in text
    assert "Some CPU (6 cores, 12 logical)" in text
    assert "7.8 GB; SQL Server max server memory 3,072 MB" in text
    assert "NVMe disk (SSD, NVMe, 256 GB)" in text


def test_a_missed_target_says_no():
    reps = [_rep(100, [150.0], [0.5])]
    s = bench.summarize(reps)
    assert s["daily_run"]["meets_target"] is False


def test_the_laptop_read_does_not_break_the_benchmark(monkeypatch):
    def broken(*args, **kwargs):
        raise subprocess.TimeoutExpired("powershell", 60)

    monkeypatch.setattr(bench.subprocess, "run", broken)
    info = bench.machine_info()
    assert info["error"].startswith("TimeoutExpired")
    assert info["python"]


def test_the_laptop_read_parses_the_cim_answer(monkeypatch):
    answer = (
        '{"cpu":{"Name":"Intel CPU  ","NumberOfCores":6,"NumberOfLogicalProcessors":12},'
        '"memory_bytes":8375463936,"os":"Windows 11","disks":[{"FriendlyName":"NVMe","MediaType":"SSD",'
        '"BusType":"NVMe","Size":256060514304}]}'
    )
    monkeypatch.setattr(bench.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=answer))
    info = bench.machine_info()
    assert info["cpu"] == "Intel CPU"
    assert (info["cores"], info["logical_processors"], info["memory_gb"]) == (6, 12, 7.8)
    assert info["disks"] == [{"name": "NVMe", "media": "SSD", "bus": "NVMe", "size_gb": 256}]


def test_arguments_have_the_briefs_defaults():
    args = bench.parse_args(["--label", "baseline"])
    assert (args.sales_lines, args.seed, args.repeat, args.query_runs) == (500_000, 42, 3, 10)
    assert args.out == REPO / "perf_output"  # git-ignored; the chosen results are copied to Docs/performance


@pytest.mark.parametrize("argv", [["--label", "a b"], ["--label", "x", "--repeat", "0"], []])
def test_wrong_arguments_exit_2(argv):
    with pytest.raises(SystemExit) as e:
        bench.parse_args(argv)
    assert e.value.code == 2


def test_top_waits_are_what_grew_during_the_history_load_without_idle_waits():
    before = {"waits": {"PAGEIOLATCH_SH": 1_000, "WRITELOG": 500, "LAZYWRITER_SLEEP": 0, "CXPACKET": 100}}
    after = {
        "waits": {
            "PAGEIOLATCH_SH": 61_000,  # +60 s
            "WRITELOG": 2_500,  # +2 s
            "LAZYWRITER_SLEEP": 900_000,  # idle: always grows
            "XE_TIMER_EVENT": 50_000,  # idle
            "CXPACKET": 100,  # did not grow
            "MEMORY_ALLOCATION_EXT": 7_000,  # new since the first snapshot: +7 s
        }
    }
    assert bench.top_waits(before, after) == [
        {"wait_type": "PAGEIOLATCH_SH", "seconds": 60.0},
        {"wait_type": "MEMORY_ALLOCATION_EXT", "seconds": 7.0},
        {"wait_type": "WRITELOG", "seconds": 2.0},
    ]


def test_no_waits_when_the_server_refused_to_show_them():
    # VIEW SERVER STATE missing: server_snapshot returns an error entry, the benchmark goes on
    assert bench.top_waits({"error": "no permission"}, {"waits": {"WRITELOG": 1}}) == []


@pytest.mark.parametrize(
    ("wait", "idle"),
    [
        ("SLEEP_TASK", True),
        ("LAZYWRITER_SLEEP", True),
        ("LOGMGR_QUEUE", True),
        ("BROKER_TASK_STOP", True),
        ("WAITFOR", True),
        ("PREEMPTIVE_XE_DISPATCHER", True),
        ("PAGEIOLATCH_SH", False),
        ("WRITELOG", False),
        ("MEMORY_ALLOCATION_EXT", False),
        ("RESOURCE_SEMAPHORE", False),
    ],
)
def test_idle_waits(wait, idle):
    assert bench._idle(wait) is idle


def test_python_page_faults_are_counted_over_the_history_load():
    before = {"page_faults": 1_000, "working_set_mb": 50, "peak_working_set_mb": 60}
    after = {"page_faults": 151_000, "working_set_mb": 300, "peak_working_set_mb": 520}
    assert bench.python_load(before, after) == {"page_faults": 150_000, "peak_working_set_mb": 520}
    assert bench.python_load({}, after) == {}  # not on Windows: nothing, the benchmark goes on


def test_this_process_can_read_its_own_memory_counters():
    info = bench.process_memory()
    if sys.platform == "win32":
        assert info["page_faults"] > 0 and info["peak_working_set_mb"] >= info["working_set_mb"] > 0
    else:
        assert info == {}
