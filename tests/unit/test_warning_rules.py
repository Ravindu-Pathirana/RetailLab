"""Warning rules (Task 20, ADR 0013) without SQL Server: reads sql/silver/208_warning_rules.sql.

A warning lets the row load, flagged. The catalogue seed and the functions are kept in step, as for the
reject rules; a rule is a reject or a warning, never both; a warned row is always a row that loads, so
every warning function leaves out the rows its source's reject function reports. Behaviour against SQL
Server: tests/e2e/test_warning_rules.py.
"""

import re
from pathlib import Path

import pytest

from brightmart.contracts import bronze_columns
from tests.unit.test_reject_rules import BRONZE, CONTRACTS, catalogue, functions, used

REPO = Path(__file__).resolve().parents[2]
SQL = (REPO / "sql" / "silver" / "208_warning_rules.sql").read_text(encoding="utf-8")
REJECT_SQL = (REPO / "sql" / "silver" / "207_reject_rules.sql").read_text(encoding="utf-8")
SILVER_TABLES = (REPO / "sql" / "silver" / "200_silver_tables.sql").read_text(encoding="utf-8")

CATALOGUE = catalogue(SQL)
FUNCTIONS = functions(SQL, "warn")


def test_the_brief_warning_is_there_and_every_rule_is_a_warning():
    """Brief 3.1: "missing city flagged as a warning" (customers and stores); an empty return reason too."""
    assert CATALOGUE == {
        "STORE_CITY_MISSING": ("store_master", "city", "WARN"),
        "CUSTOMER_CITY_MISSING": ("crm_customers", "address_city", "WARN"),
        "RETURN_REASON_MISSING": ("returns", "reason", "WARN"),
    }


def test_a_rule_is_a_reject_or_a_warning_never_both():
    assert not set(CATALOGUE) & set(catalogue(REJECT_SQL))


@pytest.mark.parametrize("bronze", sorted(FUNCTIONS))
def test_function_rules_are_in_the_catalogue_under_its_source_and_a_real_column(bronze):
    source, table = BRONZE[bronze]
    columns = set(bronze_columns(CONTRACTS[source], table))
    for code, column in used(FUNCTIONS[bronze]):
        assert code in CATALOGUE, f"{code} is not in the 208 catalogue seed"
        assert CATALOGUE[code][:2] == (source, column), f"{code}: catalogue says {CATALOGUE[code][:2]}"
        assert column in columns, f"{code}: {column} is not a column of bronze.{bronze}"


def test_every_warning_rule_is_applied_exactly_once():
    applied = [code for body in FUNCTIONS.values() for code, _ in used(body)]
    assert sorted(applied) == sorted(CATALOGUE)


@pytest.mark.parametrize("bronze", sorted(FUNCTIONS))
def test_only_rows_that_load_are_warned(bronze):
    """Same file, and no row its reject function reports."""
    body = FUNCTIONS[bronze]
    assert re.search(r"v\.file_id = @file_id", body)
    assert re.search(
        rf"AND NOT EXISTS \(SELECT 1 FROM silver\.fn_reject_{bronze}\(@file_id\) AS x\s+"
        r"WHERE x\.source_row_num = v\.source_row_num\)",
        body,
    ), f"fn_warn_{bronze} must leave out rejected rows"


@pytest.mark.parametrize(
    "table, column", [("store", "city"), ("customer", "city"), ("return_line", "reason")]
)
def test_a_warned_column_allows_null_in_silver(table, column):
    """The row loads without the value, so the silver column must accept NULL."""
    body = re.search(rf"CREATE TABLE silver\.{table} \((.*?)\n\);", SILVER_TABLES, re.S).group(1)
    definition = re.search(rf"^\s+{column}\s+(.*)$", body, re.M).group(1)
    assert "NOT NULL" not in definition.split("--")[0], f"silver.{table}.{column}: {definition}"
    assert f"ISNULL({column}," in body, f"silver.{table}.row_hash must spell a missing {column}"
