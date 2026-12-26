"""The performance report (Task 45, requirements 6.1 and 6.2): its tables are the benchmark results.

Docs/performance_report.md is hand-written text around tables that scripts/perf_report.py generates from
Docs/performance/*.json. These tests keep the two equal, so a number in the report can always be traced
to a stored benchmark result.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("perf_report", REPO / "scripts" / "perf_report.py")
report = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = report
_spec.loader.exec_module(report)


def test_the_report_matches_the_stored_benchmark_results():
    # fails when a result file changed without `python scripts\perf_report.py`
    assert report.main(["--check"]) == 0


def test_every_result_file_the_report_uses_exists():
    names = {name for name, _, _ in report.STEPS} | {"baseline-first-run", "tuned-first-run"}
    missing = [n for n in sorted(names) if not (report.RESULTS / f"{n}.json").exists()]
    assert missing == []


def test_the_report_records_the_laptop_and_the_three_targets():
    text = report.REPORT.read_text(encoding="utf-8")
    for needle in ("| CPU |", "| Memory |", "| Disk |", "History load", "Daily run", "Monthly sales query"):
        assert needle in text
    assert "yes, every repetition" in text  # the tuned result meets every target


def test_a_changed_result_changes_the_report(tmp_path):
    folder = tmp_path / "performance"
    shutil.copytree(report.RESULTS, folder)
    tuned = json.loads((folder / "tuned.json").read_text(encoding="utf-8"))
    tuned["summary"]["monthly_query"]["median_seconds"] = 1.5
    (folder / "tuned.json").write_text(json.dumps(tuned), encoding="utf-8")
    text = report.REPORT.read_text(encoding="utf-8")
    assert report.render(text, report.tables(folder)) != text  # so --check would fail
    assert "1.50 s" in report.tables(folder)["targets"]


def test_render_replaces_only_the_generated_blocks():
    a, b = "<!-- generated:a -->\n", "<!-- generated:b -->\n"
    end_a, end_b = "<!-- /generated:a -->", "<!-- /generated:b -->"
    text = f"intro\n{a}old\n{end_a}\nmiddle\n{b}{end_b}\n"
    out = report.render(text, {"a": "| new |", "b": "x"})
    assert out == f"intro\n{a}| new |\n{end_a}\nmiddle\n{b}x\n{end_b}\n"


def test_render_refuses_a_block_it_does_not_know_and_a_missing_block():
    with pytest.raises(KeyError, match="does not generate"):
        report.render("<!-- generated:zzz -->\n<!-- /generated:zzz -->", {})
    with pytest.raises(KeyError, match="no block for: a"):
        report.render("no blocks", {"a": "x"})


@pytest.mark.parametrize(
    ("rep", "expected"),
    [
        ({}, "not recorded yet (before the benchmark recorded waits)"),
        ({"history_top_waits": [{"wait_type": "CXPACKET", "seconds": 900.0}]}, "none: SQL Server was not"),
        (
            {
                "history_top_waits": [
                    {"wait_type": "CXCONSUMER", "seconds": 1117.4},
                    {"wait_type": "WRITELOG", "seconds": 173.0},
                ]
            },
            "WRITELOG 173 s",
        ),
        ({"history_top_waits": [{"wait_type": "LATCH_EX", "seconds": 10.8}]}, "none: SQL Server was not"),
    ],
)
def test_a_stall_is_explained_by_its_biggest_wait_other_than_parallelism(rep, expected):
    assert report.stall_wait(rep).startswith(expected)


def test_changes_are_shown_as_a_percentage_of_before():
    assert report._change(77.7, 57.8) == "-26%"
    assert report._change(1.93, 2.54) == "+32%"
