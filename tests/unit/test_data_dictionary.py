"""Docs/data_dictionary.md describes every table and column of the warehouse as the SQL scripts create them
(brief: "Data dictionary for the warehouse tables"; 4.1: "the grain of each fact is documented").

Gold, silver, bronze and audit tables have a "## <schema>.<table>" section with a grain, a key and a column
table. The reporting views ("### gold.vw_...") are checked by test_reporting_views.py, and the same page is
compared with a real database by tests/e2e/test_data_dictionary.py. Needs no SQL Server, so it runs in CI.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import NamedTuple

import pytest

from brightmart.contracts import bronze_column, expected_columns, load_contracts

REPO = Path(__file__).resolve().parents[2]
TEXT = (REPO / "Docs" / "data_dictionary.md").read_text(encoding="utf-8")
LAYERS = ("gold", "silver", "bronze", "audit")
TABLE_NAME = rf"(?:{'|'.join(LAYERS)})\.\w+"


class Column(NamedTuple):
    type: str  # as in the script, without spaces; "computed" when SQL Server works the value out
    empty: str  # "yes" when the column may be NULL


def _created() -> dict[str, dict[str, Column]]:
    """table -> {column: its type and whether it may be NULL}, from the CREATE TABLE statements."""
    tables = {}
    for layer in LAYERS:
        scripts = sorted((REPO / "sql" / layer).glob("*.sql"))
        sql = "\n".join(re.sub(r"--[^\n]*", "", p.read_text(encoding="utf-8")) for p in scripts)
        for m in re.finditer(rf"CREATE\s+TABLE\s+({TABLE_NAME})\s*\(", sql):
            tables[m[1]] = dict(filter(None, map(_column, _split(sql, m.end()))))
    return tables


def _split(sql: str, start: int) -> list[str]:
    """The columns and constraints of a CREATE TABLE: cut at the commas that are not inside brackets."""
    parts, depth = [], 1
    for i in range(start, len(sql)):
        depth += {"(": 1, ")": -1}.get(sql[i], 0)
        if depth == 0 or (depth == 1 and sql[i] == ","):
            parts.append(sql[start:i].strip())
            start = i + 1
        if depth == 0:
            return parts
    raise AssertionError("a CREATE TABLE without its closing bracket")


def _column(part: str) -> tuple[str, Column] | None:
    name, rest = part.split(None, 1)
    if name == "CONSTRAINT":
        return None
    if re.match(r"AS\b", rest):
        return name, Column("computed", "no")
    kind = re.sub(r"\s", "", re.match(r"\w+(\s*\([\w\s,]+\))?", rest)[0])
    return name, Column(kind, "no" if re.search(r"NOT NULL|PRIMARY KEY", rest) else "yes")


def _sections() -> dict[str, str]:
    """heading -> text below it, for the sections of the tables and "Columns every <layer> table has"."""
    parts = re.split(r"^(#{1,3}) (.+?)\s*$", TEXT, flags=re.M)
    return {
        title: body
        for mark, title, body in zip(parts[1::3], parts[2::3], parts[3::3], strict=True)
        if mark == "##"
    }


def _rows(section: str) -> list[dict[str, str]]:
    """The lines of the section's column table, each as {heading: cell}."""
    lines = [
        [cell.strip() for cell in line.strip("|").split(" | ")]
        for line in section.splitlines()
        if line.startswith("|")
    ]
    return [dict(zip(lines[0], line, strict=True)) for line in lines[2:]]


def _documented(table: str) -> dict[str, tuple[str, str]]:
    """column -> (type as written, empty?), the layer's shared columns included.

    All source columns in bronze may be empty: the page says it once, so they have no "Empty?" cell."""
    layer = table.split(".")[0]
    own = _rows(SECTIONS[table])
    shared = _rows(SECTIONS.get(f"Columns every {layer} table has", ""))
    if table == "silver.standard_value":  # a list kept by a script: no file, no run
        shared = []
    assert not {r["Column"] for r in own} & {r["Column"] for r in shared}, f"{table}: a column is there twice"
    return {r["Column"].strip("`"): (r["Type"], r.get("Empty?", "yes")) for r in own + shared}


SQL = _created()
SECTIONS = _sections()
TABLES = sorted(t for t in SECTIONS if re.fullmatch(TABLE_NAME, t))


def test_every_table_of_the_warehouse_is_documented_and_nothing_else():
    assert TABLES == sorted(SQL)
    assert {t.split(".")[0] for t in TABLES} == set(LAYERS) and len(TABLES) >= 32


@pytest.mark.parametrize("table", TABLES)
def test_every_table_has_its_real_columns(table):
    written = {
        name: Column("computed" if kind.endswith(", computed") else kind, empty)
        for name, (kind, empty) in _documented(table).items()
    }
    assert written == SQL[table]


@pytest.mark.parametrize("table", TABLES)
def test_every_table_states_its_grain_and_its_key(table):
    section = SECTIONS[table]
    assert re.search(r"^- \*\*Grain:\*\* one row per \w", section, flags=re.M), f"{table}: no grain"
    key = re.search(r"^- \*\*Key:\*\* (.+)$", section, flags=re.M)
    assert key, f"{table}: no key"
    for column in _primary_key(table):
        assert f"`{column}`" in key[1], f"{table}: {column} is in the primary key"


def _primary_key(table: str) -> list[str]:
    sql = "\n".join(p.read_text(encoding="utf-8") for p in (REPO / "sql" / table.split(".")[0]).glob("*.sql"))
    body = re.sub(r"--[^\n]*", "", sql.split(f"CREATE TABLE {table} ", 1)[1].split("\nGO", 1)[0])
    listed = re.search(r"PRIMARY KEY(?: NONCLUSTERED| CLUSTERED)?\s*\(([^)]+)\)", body)
    if listed:
        return [c.strip() for c in listed[1].split(",")]
    return [re.search(r"^\s*(\w+)[^\n]*PRIMARY KEY", re.sub(r"\n\s*CONSTRAINT", " ", body), flags=re.M)[1]]


@pytest.mark.parametrize("section", [s for s in SECTIONS if s in SQL or s.startswith("Columns every")])
def test_every_column_has_a_meaning_and_an_example(section):
    for row in _rows(SECTIONS[section]):
        assert all(row.values()), f"{section}: an empty cell in {row}"
        example = next(cell for heading, cell in row.items() if heading.startswith("Example"))
        if example == "(empty)":
            assert row["Empty?"] == "yes", f"{section}.{row['Column']} can never be empty"


def test_bronze_says_where_each_value_comes_from_and_goes_to():
    """ "In the file" is the column of the contract; "Cleaned into" is a column that silver really has."""
    for contract in load_contracts().values():
        for name, table in contract.bronze_tables.items():
            rows = _rows(SECTIONS[table])
            in_file = {r["Column"].strip("`"): r["In the file"].strip("`") for r in rows}
            assert in_file == {bronze_column(c): c for c in expected_columns(contract, name)}, table
            for row in rows:
                target = row["Cleaned into"].strip("`")
                if table != "bronze.crm_extract":  # the header of the CRM file is not loaded into silver
                    silver, _, column = target.rpartition(".")
                    assert column in SQL[silver], f"{table}: {target}"


def test_the_list_at_the_top_names_every_table_and_its_links_work():
    top = TEXT.split("\n# ", 1)[0]
    for table in SQL:
        layer, name = table.split(".")
        line = next(x for x in top.splitlines() if x.startswith(f"| [{layer.capitalize()}]"))
        assert f"`{name}`" in line, f"{table} is not in the list"
    headings = re.findall(r"^#+ (.+)$", TEXT, flags=re.M)
    anchors = {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headings}
    for link in re.findall(r"\]\(([^)]+)\)", TEXT):
        if link.startswith("#"):
            assert link[1:] in anchors, link
        else:
            assert (REPO / "Docs" / link).exists(), link
