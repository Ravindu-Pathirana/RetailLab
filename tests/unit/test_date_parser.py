"""Date parser (Task 18, ADR 0011) without SQL Server: reads sql/silver/205_cleaning_rules.sql.

Checks the rule as written: exactly three formats, each converted with the matching explicit style, and
every date column of the clean views goes through the parser. The parser's behaviour on real values is
tested against SQL Server in tests/e2e/test_date_parser.py.
"""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SQL = re.sub(
    r"--[^\n]*", "", (REPO / "sql" / "silver" / "205_cleaning_rules.sql").read_text(encoding="utf-8")
)
TABLES = (REPO / "sql" / "silver" / "200_silver_tables.sql").read_text(encoding="utf-8")


def _function(name: str) -> str:
    found = re.search(rf"CREATE OR ALTER FUNCTION silver\.{name}\b(.*?)\nGO", SQL, re.S)
    assert found, f"silver.{name} is not defined"
    return found.group(1)


def _view(name: str) -> str:
    found = re.search(rf"CREATE OR ALTER VIEW silver\.{name}\b(.*?)\nGO", SQL, re.S)
    assert found, f"silver.{name} is not defined"
    return found.group(1)


def test_exactly_three_date_formats_each_with_its_explicit_style():
    body = _function("fn_parse_date")
    rules = re.findall(r"LIKE '([^']+)'\s+THEN TRY_CONVERT\(date, d\.text, (\d+)\)", body)
    assert rules == [
        ("[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]", "23"),  # YYYY-MM-DD
        ("[0-9][0-9]/[0-9][0-9]/[0-9][0-9][0-9][0-9]", "103"),  # DD/MM/YYYY: day first
        ("[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]", "112"),  # YYYYMMDD
    ]
    assert body.count("WHEN") == 3, "no other format may be accepted"
    assert "ELSE" not in body, "anything else must be NULL"


@pytest.mark.parametrize("name", ["fn_parse_date", "fn_parse_timestamp"])
def test_shape_is_checked_with_a_binary_collation(name):
    """[0-9] must mean the ASCII digits only, whatever the database collation."""
    assert "COLLATE Latin1_General_100_BIN2" in _function(name)
    assert "silver.fn_clean_text(@value)" in _function(name)


def test_timestamp_is_iso_8601_only():
    body = _function("fn_parse_timestamp")
    assert re.findall(r"TRY_CONVERT\((\w+\(\d\)), d\.text, (\d+)\)", body) == [("datetime2(0)", "126")]
    assert body.count("WHEN") == 1


@pytest.mark.parametrize(
    "view, column, parser",
    [
        ("v_clean_pos_sales", "order_date", "fn_parse_date"),
        ("v_clean_returns", "return_date", "fn_parse_date"),
        ("v_clean_store_master", "open_date", "fn_parse_date"),
        ("v_clean_crm_customer", "updated_at", "fn_parse_timestamp"),
    ],
)
def test_every_date_column_of_the_clean_views_is_parsed(view, column, parser):
    assert re.search(rf"CROSS APPLY silver\.{parser}\(b\.{column}\)", _view(view)), f"{view}.{column}"


def test_no_date_is_left_as_text_and_names_match_the_silver_tables():
    assert re.findall(r"AS (\w+_text)\b", SQL) == ["amount_text"], "a date is still a *_text column"
    for column in ("order_date", "return_date", "open_date", "updated_at_source"):
        assert re.search(rf"AS {column}\b", SQL), f"no clean column {column}"
        assert re.search(rf"\n    {column}\s+(date|datetime2\(0\))\s+NOT NULL", TABLES), f"silver {column}"
