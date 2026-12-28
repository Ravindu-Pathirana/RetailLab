"""The Power BI model as text (Task 46, powerbi/BrightMart.SemanticModel). Needs neither Power BI nor SQL
Server, so it runs in CI; tests/e2e/test_power_bi_model.py checks what the measures return.

- every table imports one gold.vw_ view, only documented columns, and the model columns match the query
- the server and database are parameters, never written in a query
- the star: both facts to the four dimensions, on the key columns
- the measures the brief defines are there, each with a description and a format
"""

import re

import pytest

from tests.unit.test_reporting_views import REPO, _documented

DEFINITION = REPO / "powerbi" / "BrightMart.SemanticModel" / "definition"
TABLES = {p.stem: p.read_text(encoding="utf-8-sig") for p in sorted((DEFINITION / "tables").glob("*.tmdl"))}
MODEL = (DEFINITION / "model.tmdl").read_text(encoding="utf-8-sig")
NAME = r"(?:'([^']+)'|(\S+))"  # TMDL quotes a name that has a space


def _names(kind: str, text: str) -> list[str]:
    return [a or b for a, b in re.findall(rf"^\t{kind} {NAME}", text, flags=re.M)]


def _query(text: str) -> tuple[str, list[str], list[str], dict[str, str]]:
    """(view, selected columns, typed columns, renames) of a table's Power Query."""
    view = re.search(r'Schema = "gold", Item = "(\w+)"', text)[1]
    selected = re.findall(r'"(\w+)"', re.search(r"Table\.SelectColumns\(View, \{(.*?)\}\)", text)[1])
    typed = re.findall(r'\{"(\w+)", ', re.search(r"Table\.TransformColumnTypes\((.*)", text)[1])
    renames = dict(re.findall(r'\{"(\w+)", "([^"]+)"\}', re.search(r"Table\.RenameColumns\((.*)", text)[1]))
    return f"gold.{view}", selected, typed, renames


STAR = {"Sales", "Returns", "Date", "Store", "Product", "Customer"}
HEALTH = {  # Task 47: "can we trust today's numbers"
    "Pipeline runs": "gold.vw_pipeline_run",
    "Data quality": "gold.vw_dq_score",
    "Files": "gold.vw_file_arrival",
    "Rejected rows": "gold.vw_rejected_rows",
    "Expected files": "gold.vw_expected_file",  # Task 49: late and missing files
}


def test_the_model_is_the_star_and_the_health_tables():
    assert set(TABLES) == STAR | set(HEALTH)
    listed = {a or b for a, b in re.findall(rf"^ref table {NAME}$", MODEL, flags=re.M)}
    assert listed == set(TABLES)


@pytest.mark.parametrize("table", TABLES)
def test_a_table_imports_documented_columns_of_one_view(table):
    view, selected, typed, renames = _query(TABLES[table])
    assert view == HEALTH.get(table, f"gold.vw_{table.lower()}")
    assert set(selected) <= set(_documented()[view])
    assert typed == selected, "every column gets a type, or money would arrive as a floating-point number"
    in_model = re.findall(r"^\t\tsourceColumn: (.+)$", TABLES[table], flags=re.M)
    # Power BI Desktop puts new columns last when it saves: the order does not matter
    assert sorted(in_model) == sorted(renames.get(c, c) for c in selected)


@pytest.mark.parametrize("table", TABLES)
def test_the_connection_is_a_parameter(table):
    assert re.findall(r"Sql\.Database\((.*?)\)", TABLES[table]) == ["SqlServer, SqlDatabase"]


@pytest.mark.parametrize("table", TABLES)
def test_names_are_unique_whatever_their_case(table):
    names = [n.lower() for n in _names("column", TABLES[table]) + _names("measure", TABLES[table])]
    assert len(names) == len(set(names))


def test_both_facts_join_the_four_dimensions_on_their_key():
    text = (DEFINITION / "relationships.tmdl").read_text(encoding="utf-8-sig")
    found = set(re.findall(r"fromColumn: (\S+)\s+toColumn: (\S+)", text))
    dims = ("Date", "Store", "Product", "Customer")
    assert {(f, t.replace("'", "")) for f, t in found} == {
        (f"{fact}.{dim.lower()}_key", f"{dim}.{dim.lower()}_key")
        for fact in ("Sales", "Returns")
        for dim in dims
    }
    assert "crossFilteringBehavior" not in text  # dimensions filter facts, never the other way


def test_the_date_table_is_marked_and_automatic_date_tables_are_off():
    assert "\tdataCategory: Time" in TABLES["Date"]
    assert re.search(r"^\tcolumn Date\n(?:\t\t.*\n)*?\t\tisKey$", TABLES["Date"], flags=re.M)
    assert "annotation __PBI_TimeIntelligenceEnabled = 0" in MODEL


def test_the_measures_of_the_brief_are_there_with_description_and_format():
    measures = {}
    for text in TABLES.values():
        found = re.findall(rf"((?:^\t///.*\n)*)^\tmeasure {NAME} = .+\n((?:\t\t.*\n)+)", text, flags=re.M)
        measures |= {a or b: (description, body) for description, a, b, body in found}
        assert len(found) == len(_names("measure", text))
    assert set(measures) >= {
        "Net sales",
        "Cost of sales",
        "Gross margin",
        "Gross margin %",
        "Lines sold below cost",
        "Order count",
        "Average order value",
        "Returned value",
        "Return rate",
        "Walk-in share",
        "Loyalty customers",
        "Net sales last year",
        "Net sales YoY %",
        "Figures up to",  # Task 48, brief 7.3
        "Net sales MTD",
        "Net sales MTD last year",
        "Net sales MTD YoY %",
        "Net sales YTD",
        "Net sales YTD last year",
        "Net sales YTD YoY %",
        "Data-quality score",
        "Last successful load",
        "Failed runs",  # Task 49, brief 7.4
        "Dates still failed",
        "Files late",
        "Files missing",
        "Rows rejected by rule",
        "Score by date",
    }
    for name, (description, body) in measures.items():
        assert description, f"{name}: no /// description"
        assert "formatString:" in body or name == "Latest run status", (
            f"{name}: no format"
        )  # that one is text
