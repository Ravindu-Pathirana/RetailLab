"""The whole database is rebuilt from sql/ on an empty server (Task 58, brief 8.4, ADR 0048).

Two brand-new databases are built with scripts/build_database.ps1, exactly as on a new server:

* plain: the script creates the database itself. It must be, object by object, the same as the test database,
  and every view, procedure and function must find what it names.
* other collation: a database whose text rules differ from the server's. That is what a server with another
  default language looks like: temporary tables follow the server, the other tables follow the database.

The two fixture days then run through the real command line into each new database, and must give the same
warehouse as everywhere else. A second build must change nothing. Both databases are dropped afterwards.

Run locally (SQL Server needed, 4 GB of free disk, not in CI): pytest -m e2e tests/e2e/test_rebuild.py
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from brightmart.cli import main
from brightmart.config import load_settings
from brightmart.db import connect
from tests.e2e.test_crash_recovery import CLEAN, fingerprint
from tests.e2e.test_one_day import _land_fixtures

pytestmark = pytest.mark.e2e

BUILD = Path(__file__).resolve().parents[2] / "scripts" / "build_database.ps1"
PLAIN = "RetailDW_RebuildTest"
OTHER = "RetailDW_RebuildTest_Other"
OTHER_COLLATION = "Latin1_General_CS_AS"  # case-sensitive too: the strictest common case
COLLATION = "SQL_Latin1_General_CP1_CI_AS"

# What a database is made of: two databases built from the same scripts give the same rows
STRUCTURE = {
    "columns": """
        SELECT OBJECT_SCHEMA_NAME(c.object_id), OBJECT_NAME(c.object_id), c.name, TYPE_NAME(c.user_type_id),
               c.max_length, c.precision, c.scale, c.is_nullable, c.is_identity,
               cc.definition, cc.is_persisted
        FROM sys.columns AS c JOIN sys.objects AS o ON o.object_id = c.object_id AND o.type IN ('U', 'V')
        LEFT JOIN sys.computed_columns AS cc ON cc.object_id = c.object_id AND cc.column_id = c.column_id
        WHERE o.is_ms_shipped = 0""",
    "constraints": """
        SELECT OBJECT_NAME(parent_object_id), name, definition, is_disabled FROM sys.check_constraints
        UNION ALL
        SELECT OBJECT_NAME(parent_object_id), IIF(is_system_named = 1, '', name), definition, 0
        FROM sys.default_constraints""",
    "foreign keys": """
        SELECT OBJECT_NAME(f.parent_object_id), f.name, OBJECT_NAME(f.referenced_object_id),
               k.constraint_column_id, COL_NAME(k.parent_object_id, k.parent_column_id),
               COL_NAME(k.referenced_object_id, k.referenced_column_id)
        FROM sys.foreign_keys AS f
        JOIN sys.foreign_key_columns AS k ON k.constraint_object_id = f.object_id""",
    "indexes": """
        SELECT OBJECT_NAME(i.object_id), i.name, i.type_desc, i.is_unique, i.is_primary_key,
               i.filter_definition, COL_NAME(x.object_id, x.column_id), x.key_ordinal, x.is_descending_key,
               x.is_included_column
        FROM sys.indexes AS i JOIN sys.tables AS t ON t.object_id = i.object_id
        LEFT JOIN sys.index_columns AS x ON x.object_id = i.object_id AND x.index_id = i.index_id""",
    "code": """
        SELECT OBJECT_SCHEMA_NAME(object_id), OBJECT_NAME(object_id), REPLACE(definition, CHAR(13), '')
        FROM sys.sql_modules""",
    "rules": "SELECT rule_code, source_name, column_name, severity, description FROM audit.dq_rule",
    "standard values": "SELECT domain, source_value, standard_value FROM silver.standard_value",
}


def _query(database: str, sql: str, *params) -> list[tuple]:
    conn = connect(load_settings(), database)
    try:
        return [tuple(r) for r in conn.execute(sql, *params).fetchall()]
    finally:
        conn.close()


def _structure(database: str) -> dict[str, list[tuple]]:
    return {part: sorted(_query(database, sql), key=repr) for part, sql in STRUCTURE.items()}


def _build(database: str) -> None:
    done = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(BUILD),
         "-Server", load_settings().sql_server, "-Database", database],
        capture_output=True,
        text=True,
        timeout=600,
    )  # fmt: skip
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    assert done.stdout.rstrip().endswith("Done."), done.stdout[-3000:]


def _master(sql: str) -> None:
    conn = connect(load_settings(), "master")
    conn.autocommit = True
    try:
        conn.execute(sql)
    finally:
        conn.close()


def _drop(database: str) -> None:
    _master(
        f"IF DB_ID('{database}') IS NOT NULL BEGIN "
        f"ALTER DATABASE [{database}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; "
        f"DROP DATABASE [{database}]; END"
    )


@pytest.fixture
def new_database():
    """Names given to it are free before the test and dropped after it."""
    used: list[str] = []

    def reserve(name: str) -> str:
        _drop(name)  # left over from a test that was killed
        used.append(name)
        return name

    yield reserve
    for name in used:
        _drop(name)


def _run_the_fixture_days(database: str, env: Path, monkeypatch) -> dict:
    monkeypatch.setenv("SQL_DATABASE", database)
    _land_fixtures(env / "Landing")
    assert main(["run-all", "--trigger", "TEST"]) == 0
    conn = connect(load_settings(), database)
    try:
        return fingerprint(conn, env)
    finally:
        conn.close()


def test_a_new_database_is_the_same_as_the_one_in_use_and_runs(new_database, env, monkeypatch):
    name = new_database(PLAIN)
    _build(name)

    built, in_use = _structure(name), _structure(load_settings().test_sql_database)
    for part in STRUCTURE:
        assert built[part], f"no {part} in the new database"
        assert built[part] == in_use[part], (
            f"{part}: the new database and {load_settings().test_sql_database} differ. Build the test "
            "database again; if they still differ, a script changes only new tables, or only existing ones"
        )
    # a procedure can be created while a table it names is missing: ask SQL Server for names nobody has
    missing = _query(
        name,
        "SELECT OBJECT_NAME(referencing_id), referenced_schema_name, referenced_entity_name "
        "FROM sys.sql_expression_dependencies WHERE referenced_schema_name IS NOT NULL "
        "AND referenced_class = 1 AND OBJECT_ID(CONCAT(QUOTENAME(referenced_schema_name), '.', "
        "QUOTENAME(referenced_entity_name))) IS NULL",
    )
    assert missing == []
    elsewhere = _query(
        name,
        "SELECT OBJECT_NAME(referencing_id), referenced_server_name, referenced_database_name "
        "FROM sys.sql_expression_dependencies "
        "WHERE referenced_server_name IS NOT NULL OR referenced_database_name IS NOT NULL",
    )
    assert elsewhere == [], "the database needs another database or server"
    assert _query("master", "SELECT collation_name FROM sys.databases WHERE name = ?", name) == [(COLLATION,)]

    assert _run_the_fixture_days(name, env, monkeypatch) == CLEAN

    # a second build on a database with data: nothing changes, nothing is lost
    _build(name)
    assert _structure(name) == built
    conn = connect(load_settings(), name)
    try:
        assert fingerprint(conn, env) == CLEAN
    finally:
        conn.close()


def test_it_also_works_where_the_server_compares_text_differently(new_database, env, monkeypatch):
    server = _query("master", "SELECT CAST(SERVERPROPERTY('Collation') AS nvarchar(128))")[0][0]
    other = OTHER_COLLATION if server != OTHER_COLLATION else COLLATION
    name = new_database(OTHER)
    _master(f"CREATE DATABASE [{name}] COLLATE {other}")
    _build(name)
    found = _query("master", "SELECT collation_name FROM sys.databases WHERE name = ?", name)
    assert found == [(other,)], "the build must leave an existing database's collation alone"

    assert _run_the_fixture_days(name, env, monkeypatch) == CLEAN
