"""scripts/measure_model.py and the storage mode of the Power BI model (Task 52, requirement 7.6).

The measuring needs SQL Server and Power BI Desktop: tests/e2e/test_power_bi_model.py runs it on two
small days.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("measure_model", REPO / "scripts" / "measure_model.py")
model = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = model
_spec.loader.exec_module(model)

STORED = json.loads(model.RESULT.read_text(encoding="utf-8"))


def test_the_readme_shows_the_stored_results():
    assert model.main(["--check"]) == 0


def test_the_results_are_of_half_a_million_rows_and_both_modes_agree():
    assert STORED["sales_rows"] > 490_000
    assert STORED["different_answers"] == []
    assert set(STORED["modes"]) == set(model.MODES)


def test_every_table_is_imported_as_the_readme_says():
    tables = REPO / "powerbi" / "BrightMart.SemanticModel" / "definition" / "tables"
    modes = {
        p.stem: re.findall(r"^\t\tmode: (\w+)", p.read_text("utf-8"), re.M) for p in tables.glob("*.tmdl")
    }
    assert modes and all(found == ["import"] for found in modes.values()), modes


def test_the_decision_quotes_the_stored_results():
    adr = (REPO / "Docs" / "adr" / "0046-import-storage-mode.md").read_text(encoding="utf-8")
    total = {mode: sum(r["page_seconds"].values()) for mode, r in STORED["modes"].items()}
    imported = STORED["modes"]["import"]
    refresh = sorted(imported["refresh_seconds"])[len(imported["refresh_seconds"]) // 2]
    for quoted in (
        f"{STORED['sales_rows']:,} sales rows",
        f"{imported['file_mb']} MB and a full refresh takes {refresh:.1f} s",
        f"all {STORED['visuals']} visuals take {total['import']:.1f} s",
        f"against {total['directquery']:.1f} s",
    ):
        assert quoted in " ".join(adr.split()), quoted


def test_a_new_result_changes_the_readme():
    readme = model.README.read_text(encoding="utf-8")
    changed = copy.deepcopy(STORED)
    changed["modes"]["import"]["file_mb"] = 123.4
    text = model.render(readme, changed)
    assert "| 123.4 MB |" in text and model.render(text, STORED) == readme


def test_a_readme_without_the_marks_is_refused():
    with pytest.raises(ValueError, match="mark"):
        model.render("no table here", STORED)


def test_the_costs_are_added_up_per_page_from_the_median_run():
    costs = {
        "refresh_seconds": [4.0, 3.0],
        "file_bytes": 2**20,
        "engine_peak_bytes": 2**20,
        "query_seconds": {"0 A: x": [9.0, 1.0, 1.0], "1 A: y": [2.0, 2.0, 2.0], "2 B: z": [2.5, 2.5, 2.5]},
    }
    found = model.summarize(costs, {"0 A: x": "A", "1 A: y": "A", "2 B: z": "B"})
    assert found["page_seconds"] == {"A": 3.0, "B": 2.5} and found["slowest_page"] == "A"
    assert (found["slowest_visual"], found["slowest_visual_seconds"]) == ("B: z", 2.5)


def test_the_order_of_rows_and_the_last_digits_do_not_make_answers_different():
    a = [{"x": "North", "y": 0.123456}, {"x": "South", "y": None}]
    b = [{"x": "South", "y": None}, {"x": "North", "y": 0.123459}]
    assert model._comparable(a) == model._comparable(b)
    assert model._comparable(a) != model._comparable([{"x": "North", "y": 0.2}, a[1]])
