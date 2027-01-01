"""The diagrams in Docs/architecture.md and Docs/data_model.md show what is really built (Task 54, ADR 0047).

They are Mermaid text, so they can be compared with the CREATE TABLE scripts and with the pipeline's steps.
Needs no SQL Server, so it runs in CI.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from brightmart import transform

REPO = Path(__file__).resolve().parents[2]
ARCHITECTURE = (REPO / "Docs" / "architecture.md").read_text(encoding="utf-8")
DATA_MODEL = (REPO / "Docs" / "data_model.md").read_text(encoding="utf-8")
LAYERS = {"gold": "Gold", "silver": "Silver", "audit": "Audit"}

# Columns about the load, not about the business: the text under the diagrams says they are left out
TECHNICAL = {
    *("landing_date", "file_id", "source_row_num", "run_id", "row_hash", "source_row_hash", "sale_row_hash"),
    *("inserted_run_id", "updated_run_id", "inserted_at", "created_at", "updated_at"),
}


def _created(layer: str) -> dict[str, str]:
    """table -> the text between the brackets of its CREATE TABLE, without comments."""
    sql = "\n".join(p.read_text(encoding="utf-8") for p in sorted((REPO / "sql" / layer).glob("*.sql")))
    found = re.findall(rf"CREATE TABLE {layer}\.(\w+) \((.*?)^\);", sql, flags=re.S | re.M)
    return {
        table: re.sub(r"--[^\n]*", "", body)
        for table, body in found
        if table != "standard_value"  # a lookup of spellings (ADR 0010), not business data
    }


def _columns(body: str) -> dict[str, str]:
    """column -> type without its length; a computed column has the type '' (SQL works it out)."""
    found = re.findall(r"^    (\w+)\s+(\w+)", body, flags=re.M)
    return {c: "" if kind == "AS" else kind for c, kind in found if c not in ("CONSTRAINT", "CHECK")}


def _primary_key(body: str) -> set[str]:
    listed = re.search(r"PRIMARY KEY(?: CLUSTERED| NONCLUSTERED)?\s*\(([^)]*)\)", body)
    if listed:
        return {c.strip() for c in listed[1].split(",")}
    return {re.search(r"^    (\w+)[^\n]*PRIMARY KEY", body, flags=re.M)[1]}


def _foreign_keys(layer: str) -> set[tuple[str, str, str]]:
    """(table, columns, table it points to) for the foreign keys inside the layer."""
    keys = set()
    for table, body in _created(layer).items():
        for part in re.split(r"^    (?=\w)", body, flags=re.M):
            for target in re.findall(rf"REFERENCES {layer}\.(\w+)", part):
                own = re.search(r"FOREIGN KEY \(([^)]*)\)", part)
                keys.add((table, own[1] if own else part.split()[0], target))
    return keys


def _diagram(layer: str) -> tuple[dict[str, dict[str, tuple[str, set[str]]]], list[tuple[str, str, str]]]:
    """({table: {column: (type, {PK, FK, UK})}}, [(parent, line, child)]) of a layer.

    Audit has three diagrams; they are read as one."""
    section = re.search(rf"^## {LAYERS[layer]}:.*?(?=^## |\Z)", DATA_MODEL, flags=re.S | re.M)[0]
    text = "".join(re.findall(r"```mermaid\nerDiagram\n(.*?)```", section, flags=re.S))
    tables = {}
    for table, body in re.findall(r"^    (\w+) \{\n(.*?)^    \}", text, flags=re.S | re.M):
        rows = re.findall(r"^        (\w+) (\w+)((?: (?:PK|FK|UK),?)*)", body, flags=re.M)
        columns = tables.setdefault(table, {})  # etl_run is in two of the audit diagrams
        columns |= {name: (kind, set(re.findall(r"\w+", marks))) for kind, name, marks in rows}
    return tables, re.findall(r'^    (\w+) ([|o}.{-]+) (\w+) : "', text, flags=re.M)


@pytest.mark.parametrize("layer", LAYERS)
def test_the_diagram_has_every_table_with_its_real_columns_and_keys(layer):
    created, (drawn, _) = _created(layer), _diagram(layer)
    assert set(drawn) == set(created) and len(created) >= 6
    for table, columns in drawn.items():
        real = _columns(created[table])
        for name, (kind, _) in columns.items():
            assert name in real, f"{layer}.{table} has no column {name}"
            assert real[name] in ("", kind), f"{layer}.{table}.{name} is {real[name]}, not {kind}"
        marked = {name for name, (_, marks) in columns.items() if "PK" in marks}
        assert marked == _primary_key(created[table]), table


@pytest.mark.parametrize("layer", ["gold", "silver"])
def test_no_business_column_is_missing(layer):
    drawn, _ = _diagram(layer)
    for table, body in _created(layer).items():
        if table != "dim_date":  # the text says that only its main columns are drawn
            assert set(drawn[table]) == set(_columns(body)) - TECHNICAL, table


@pytest.mark.parametrize("layer", ["gold", "audit"])
def test_every_foreign_key_is_a_line_and_every_line_a_foreign_key(layer):
    drawn, lines = _diagram(layer)
    keys = _foreign_keys(layer)
    assert len(keys) >= 9
    assert sorted((parent, child) for parent, _, child in lines) == sorted((to, t) for t, _, to in keys)
    assert all("--" in line for _, line, _ in lines)
    marked = {(t, c) for t, columns in drawn.items() for c, (_, marks) in columns.items() if "FK" in marks}
    assert marked == {(t, c.strip()) for t, columns, _ in keys for c in columns.split(",")}


def test_silver_has_dotted_lines_because_it_has_no_foreign_keys():
    drawn, lines = _diagram("silver")
    assert _foreign_keys("silver") == set()
    assert len(lines) == 5 and all(".." in line for _, line, _ in lines)
    assert not any("FK" in marks for columns in drawn.values() for _, marks in columns.values())


def test_the_order_of_the_steps_is_the_pipelines():
    text = ARCHITECTURE.split("## The order of the steps in a run", 1)[1].split("```")[1]
    names = dict(re.findall(r'^        (\w+)\["([^"]+)"\]', text, flags=re.M))
    arrows = re.findall(r"^    (\w+) --> (\w+)$", text, flags=re.M)
    steps = transform.SILVER_STEPS | {transform.RECHECK, *transform.GOLD_STEPS, *transform.CHECK_STEPS}
    assert set(names.values()) == steps
    assert sorted((names[a], names[b]) for a, b in arrows) == sorted(
        (needed, step) for step, needs in transform.NEEDS.items() for needed in needs
    )


def test_every_difference_from_the_brief_has_its_reason():
    """The table in architecture.md and the one in ADR 0047 list the same differences."""
    adr = (REPO / "Docs" / "adr" / "0047-differences-from-the-reference-architecture.md").read_text("utf-8")
    listed = ARCHITECTURE.split("| In the brief's picture | Here |", 1)[1].count("\n| ") - 1
    reasons = adr.split("| In the picture | Here | Why |", 1)[1].split("\n\n", 1)[0].count("\n| ") - 1
    assert reasons == listed + 1  # the ADR splits MERGE and the watermark into two rows
