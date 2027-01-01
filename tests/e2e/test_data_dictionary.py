"""Docs/data_dictionary.md is true for the database itself, not only for the CREATE TABLE scripts.

A database that was built earlier got its newer columns from the upgrade blocks (ALTER TABLE), which the unit
test does not read. This test compares every table, column, type and NULL with sys.columns.

Run locally (SQL Server needed, not in CI): pytest -m e2e tests/e2e/test_data_dictionary.py
"""

from __future__ import annotations

import pytest

from tests.unit.test_data_dictionary import LAYERS, TABLES, _documented

pytestmark = pytest.mark.e2e


def _type(name: str, max_length: int, precision: int, scale: int) -> str:
    """The type as it is written in a script, e.g. nvarchar(200) (sys.columns counts 2 bytes a character)."""
    if name in ("decimal", "numeric"):
        return f"{name}({precision},{scale})"
    if name == "datetime2":
        return f"{name}({scale})"
    if name in ("char", "varchar", "nchar", "nvarchar", "binary", "varbinary"):
        length = max_length // 2 if name.startswith("n") else max_length
        return f"{name}({'max' if max_length == -1 else length})"
    return name


def test_the_database_has_exactly_the_documented_tables_and_columns(db):
    cur, _, _ = db
    rows = cur.execute(
        "SELECT CONCAT(SCHEMA_NAME(t.schema_id), '.', t.name) AS table_name, c.name, "
        "       TYPE_NAME(c.user_type_id) AS kind, c.max_length, c.precision, c.scale, "
        "       c.is_nullable, c.is_computed "
        "FROM sys.tables AS t JOIN sys.columns AS c ON c.object_id = t.object_id "
        f"WHERE SCHEMA_NAME(t.schema_id) IN ({', '.join('?' * len(LAYERS))})",
        *LAYERS,
    ).fetchall()
    real: dict[str, dict[str, tuple[str, str]]] = {}
    for r in rows:
        kind = _type(r.kind, r.max_length, r.precision, r.scale)
        # SQL Server calls every computed column nullable; ours always have a value
        empty = "yes" if r.is_nullable and not r.is_computed else "no"
        real.setdefault(r.table_name, {})[r.name] = (kind + ", computed" * r.is_computed, empty)
    assert real == {table: _documented(table) for table in TABLES}
