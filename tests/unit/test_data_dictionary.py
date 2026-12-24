"""Docs/data_dictionary.md lists every column of every gold table it documents, with its type, and nothing
else (brief 4.1: "the grain of each fact is documented").

Each "## gold.<table>" section must state its grain and have a column table that matches the table's
CREATE TABLE in sql/gold/ exactly. Needs no SQL Server, so it runs in CI.
"""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DICTIONARY = REPO / "Docs" / "data_dictionary.md"
GOLD_SQL = "\n".join(p.read_text(encoding="utf-8") for p in sorted((REPO / "sql" / "gold").glob("*.sql")))


def _sections() -> dict[str, str]:
    """The table sections: everything before "# Reporting views" (views: test_reporting_views.py)."""
    tables = DICTIONARY.read_text(encoding="utf-8").split("\n# Reporting views", 1)[0]
    parts = re.split(r"^## (gold\.\w+)\s*$", tables, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def _documented(section: str) -> dict[str, str]:
    """column -> type, from the markdown table rows `| `name` | type | ...`."""
    return {m[1]: m[2].strip() for m in re.finditer(r"^\| `(\w+)` \| ([^|]+) \|", section, flags=re.M)}


def _created(table: str) -> dict[str, str]:
    """column -> type, from CREATE TABLE <table> ( ... ) up to the first CONSTRAINT or the closing ');'."""
    m = re.search(
        rf"CREATE\s+TABLE\s+{re.escape(table)}\s*\((.*?)(?:^\s*CONSTRAINT\b|^\);)", GOLD_SQL, re.S | re.M
    )
    assert m, f"no CREATE TABLE {table} in sql/gold"
    body = re.sub(r"--[^\n]*", "", m.group(1))
    return {
        c[1]: re.sub(r"\s+", "", c[2])
        for c in re.finditer(r"^\s*\[?(\w+)\]?\s+(\w+(?:\s*\([\d,\s]+\))?)", body, flags=re.M)
    }


def test_the_dictionary_documents_the_calendar():
    assert "gold.dim_date" in _sections()


@pytest.mark.parametrize("table", sorted(_sections()))
def test_every_documented_table_states_its_grain_and_matches_its_create_table(table):
    section = _sections()[table]
    assert re.search(r"\*\*Grain:\*\* \S", section), f"{table}: no '**Grain:**' line"
    assert _documented(section) == _created(table)
