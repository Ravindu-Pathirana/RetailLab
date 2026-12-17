"""Reject rules (Task 19, ADR 0012) without SQL Server: reads sql/silver/207_reject_rules.sql.

The catalogue (audit.dq_rule) and the functions that apply the rules are kept in step: every rule a
function can report is described in the catalogue, under the right source and a real bronze column, and
every rule in the catalogue is applied somewhere. The brief's reject rules must all exist. The rules'
behaviour is tested against SQL Server in tests/e2e/test_reject_rules.py.
"""

import re
from pathlib import Path

import pytest

from brightmart.contracts import bronze_columns, load_contracts

REPO = Path(__file__).resolve().parents[2]
SQL = (REPO / "sql" / "silver" / "207_reject_rules.sql").read_text(encoding="utf-8")
CONTRACTS = load_contracts()
# bronze table -> (source, contract table), from the contracts' bronze_tables
BRONZE = {
    bronze.split(".", 1)[1]: (c.source, table)
    for c in CONTRACTS.values()
    for table, bronze in c.bronze_tables.items()
}


def catalogue(sql: str) -> dict[str, tuple[str, str, str]]:
    """{rule_code: (source_name, column_name, severity)} from a script's MERGE seed of audit.dq_rule."""
    seed = re.search(r"USING\s*\(VALUES(.*?)\)\s*AS\s+source", sql, re.S).group(1)
    rules = {}
    for code, source, column, severity in re.findall(
        r"\('(\w+)',\s*'(\w+)',\s*'(\w+)',\s*'(\w+)',\s*N'", seed
    ):
        assert code not in rules, f"{code} listed twice"
        rules[code] = (source, column, severity)
    return rules


def functions(sql: str, kind: str) -> dict[str, str]:
    """{bronze table: function body} for every silver.fn_<kind>_<bronze table> of a script."""
    return dict(
        re.findall(rf"CREATE OR ALTER FUNCTION silver\.fn_{kind}_(\w+) \(@file_id int\)(.*?)\nGO", sql, re.S)
    )


CATALOGUE = catalogue(SQL)
FUNCTIONS = functions(SQL, "reject")


def used(body: str) -> list[tuple[str, str]]:
    """(rule_code, column_name) of every rule line in a function's VALUES table."""
    return re.findall(r"\('([A-Z_]+)',\s*'(\w+)',\s*b\.\w+", body)


def test_one_function_per_bronze_table_with_rows():
    assert set(FUNCTIONS) == set(BRONZE) - {"crm_extract"}  # the CRM header is one row per file, not data


@pytest.mark.parametrize("bronze", sorted(FUNCTIONS))
def test_function_rules_are_in_the_catalogue_under_its_source_and_a_real_column(bronze):
    source, table = BRONZE[bronze]
    columns = set(bronze_columns(CONTRACTS[source], table))
    for code, column in used(FUNCTIONS[bronze]):
        assert code in CATALOGUE, f"{code} is not in audit.dq_rule"
        assert CATALOGUE[code][:2] == (source, column), f"{code}: catalogue says {CATALOGUE[code][:2]}"
        assert column in columns, f"{code}: {column} is not a column of bronze.{bronze}"


@pytest.mark.parametrize("bronze", sorted(FUNCTIONS))
def test_function_reads_one_file(bronze):
    assert re.search(r"file_id = @file_id", FUNCTIONS[bronze])


def test_every_catalogue_rule_is_applied_exactly_once():
    applied = [code for body in FUNCTIONS.values() for code, _ in used(body)]
    assert sorted(applied) == sorted(CATALOGUE)


def test_rule_codes_follow_one_pattern():
    for code in CATALOGUE:
        assert re.fullmatch(
            r"[A-Z]+(_[A-Z]+)*_(MISSING|INVALID|UNKNOWN|ORPHAN|NOT_POSITIVE|EXCEEDS_SOLD)", code
        )
    assert {severity for _, _, severity in CATALOGUE.values()} == {"REJECT"}  # warnings: 208 (Task 20)


@pytest.mark.parametrize(
    "code",
    [
        "SALES_QTY_MISSING",  # "rows without quantity or price rejected"
        "SALES_PRICE_MISSING",
        "SALES_QTY_NOT_POSITIVE",  # "-1 quantity: impossible values rejected"
        "SALES_PRICE_INVALID",
        "SALES_STORE_ORPHAN",  # "a sale for a product or store that doesn't exist"
        "SALES_PRODUCT_ORPHAN",
        "PRODUCT_CATEGORY_ORPHAN",  # "a product with an unknown category"
        "RETURN_ORDER_ORPHAN",  # "a return for an order that never existed"
        "RETURN_QTY_EXCEEDS_SOLD",  # "... or for more than was sold"
        "SALES_DATE_INVALID",  # Task 18: anything but the three formats is rejected
        "RETURN_DATE_INVALID",
    ],
)
def test_the_brief_reject_rules_exist(code):
    assert code in CATALOGUE


def test_what_the_brief_keeps_is_not_rejected():
    """Walk-in sales and late-arriving customers are kept; a missing city or return reason is only a
    warning (tests/unit/test_warning_rules.py)."""
    assert not [c for c in CATALOGUE if c.startswith("SALES_CUSTOMER") and not c.endswith("_INVALID")]
    assert not [c for c in CATALOGUE if "CITY" in c]
    assert "RETURN_REASON_MISSING" not in CATALOGUE
