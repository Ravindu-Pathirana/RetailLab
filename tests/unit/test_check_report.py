"""scripts/check_report.py: comparing the report's figures with SQL (Task 51, requirement 7.2).

The comparison itself is tested here; tests/e2e/test_power_bi_model.py runs it on the real data and on a
warehouse with a mistake in it.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("check_report", REPO / "scripts" / "check_report.py")
check = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = check
_spec.loader.exec_module(check)

MONTH, STORE = check.Key(None, 202611), check.Key(None, 202611, "West", "STR013")


def _figures(net: str = "100.00", orders: int = 3, aov: str = "33.3333"):
    return check.Figures(Decimal(net), orders, Decimal(aov))


def test_equal_figures_have_no_difference():
    assert check.differences({MONTH: _figures()}, {MONTH: _figures()}) == []


@pytest.mark.parametrize("wrong", [{"net": "100.01"}, {"orders": 4}, {"aov": "33.3335"}])
def test_a_cent_or_an_order_is_a_difference(wrong):
    assert len(check.differences({MONTH: _figures(**wrong)}, {MONTH: _figures()})) == 1


def test_only_the_fourth_decimal_of_the_average_may_differ():
    assert check.differences({MONTH: _figures(aov="33.3334")}, {MONTH: _figures()}) == []


def test_a_figure_that_only_one_side_has_is_a_difference():
    found = check.differences({MONTH: _figures()}, {STORE: _figures()})
    assert [line.split(":")[0] for line in found] == ["202611", "202611 West STR013"]
    assert "SQL nothing" in found[0] and "report nothing" in found[1]


def test_the_results_of_the_model_get_the_same_keys_as_the_sql():
    figures = (Decimal("9.5"), 1, Decimal("9.5"))
    found = check.from_model(
        {
            "company": [figures],
            "year": [(2026, *figures)],
            "month": [(202611, *figures)],
            "month and store": [(202611, "West", "STR013", *figures)],
        }
    )
    assert set(found) == {check.Key(), check.Key(2026), MONTH, STORE}
    assert {key.level for key in found} == set(check.DAX)


def test_the_sql_does_not_read_what_the_report_reads():
    sql = re.sub(r"/\*.*?\*/|--[^\n]*", "", check.SQL_FILE.read_text(encoding="utf-8"), flags=re.DOTALL)
    assert set(re.findall(r"(?:FROM|JOIN)\s+(\w+\.\w+)", sql)) == {"silver.sales_line", "silver.store"}
    assert "gold." not in sql


def test_write_replaces_only_the_generated_part(tmp_path):
    doc = tmp_path / "doc.md"
    doc.write_text(f"before\n{check.START}old\n{check.END}\nafter\n", encoding="utf-8")
    figures = {check.Key(): _figures(), MONTH: _figures()}
    check.write_doc(check.tables(figures, figures, date(2026, 12, 28)), doc)
    text = doc.read_text(encoding="utf-8")
    assert text.startswith("before\n") and text.endswith(f"{check.END}\nafter\n") and "old" not in text
    assert "**no difference**" in text and "| 2026-11 | 100.00 | 100.00 | 3 | 3 |" in text


def test_write_says_so_when_the_report_is_wrong():
    text = check.tables({}, {MONTH: _figures()}, date(2026, 12, 28))
    assert "**differences: 1**" in text and "| 2026-11 | - | 100.00 |" in text


def test_the_document_shows_a_check_without_differences():
    text = check.DOC.read_text(encoding="utf-8")
    assert (
        "**no difference**" in text
        and "| All years | 4,980,576.86 | 4,980,576.86 | 75,045 | 75,045 |" in text
    )
