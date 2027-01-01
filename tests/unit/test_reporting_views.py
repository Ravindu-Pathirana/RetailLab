"""The reporting views Power BI reads (Task 68, sql/gold/320_reporting_views.sql). Needs no SQL Server, so it
runs in CI; tests/e2e/test_reporting_views.py checks what they return.

- every view is a gold.vw_ view made with CREATE OR ALTER (re-runnable), and lists its columns by name: a
  SELECT * would pass a table change straight through to the report
- every view has a "### gold.vw_..." section in Docs/data_dictionary.md with a grain and a column table,
  and every documented view exists
"""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
VIEWS_SQL = (REPO / "sql" / "gold" / "320_reporting_views.sql").read_text(encoding="utf-8")
DICTIONARY = (REPO / "Docs" / "data_dictionary.md").read_text(encoding="utf-8")


def _views() -> dict[str, str]:
    """view name -> its body (from CREATE ... to GO)."""
    return {
        m[1]: m[2]
        for m in re.finditer(r"^CREATE OR ALTER VIEW (gold\.\w+)\s+AS\s+(.*?)^GO\s*$", VIEWS_SQL, re.S | re.M)
    }


def _view_sections() -> dict[str, str]:
    """view name -> its "### gold.vw_x" section of the data dictionary."""
    views = DICTIONARY.split("\n# Reporting views", 1)[1].split("\n# ", 1)[0]  # up to the next part
    parts = re.split(r"^### (gold\.\w+)\s*$", views, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def _documented() -> dict[str, list[str]]:
    """view name -> documented column names."""
    return {name: re.findall(r"^\| `(\w+)` \|", body, flags=re.M) for name, body in _view_sections().items()}


def test_the_views_the_report_needs_are_there():
    assert set(_views()) >= {
        "gold.vw_sales",
        "gold.vw_returns",
        "gold.vw_date",
        "gold.vw_store",
        "gold.vw_product",
        "gold.vw_customer",
        "gold.vw_monthly_sales",
        "gold.vw_pipeline_run",
        "gold.vw_rejected_rows",
        "gold.vw_dq_score",
        "gold.vw_file_arrival",
        "gold.vw_expected_file",  # Task 69
    }


def test_every_view_statement_is_found():
    assert len(_views()) == len(re.findall(r"^CREATE\b", VIEWS_SQL, flags=re.M))


@pytest.mark.parametrize("view", sorted(_views()))
def test_every_view_is_named_vw_and_lists_its_columns(view):
    assert view.startswith("gold.vw_")
    assert not re.search(r"SELECT\s+(\w+\.)?\*", _views()[view], flags=re.I), f"{view}: SELECT *"


def test_every_view_is_documented_and_every_documented_view_exists():
    assert sorted(_documented()) == sorted(_views())


@pytest.mark.parametrize("view", sorted(_documented()))
def test_every_documented_view_states_its_grain_and_columns(view):
    assert "**Grain:**" in _view_sections()[view], f"{view}: no '**Grain:**' line"
    columns = _documented()[view]
    assert columns and len(columns) == len(set(columns)), f"{view}: no or repeated columns"
