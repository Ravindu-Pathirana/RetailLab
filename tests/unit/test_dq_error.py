"""Logging rejected and warned rows to audit.dq_error (Task 21, ADR 0014) without SQL Server.

The procedure silver.usp_log_row_rules (sql/silver/209_dq_error.sql) must call every reject and warning
function, each in the branch of its own bronze table; audit.dq_error must hold what the brief asks for
("the rule it broke, the column, the bad value, and its source file"); and the rules catalogue in
Docs/dq_rules.md must match the SQL seeds. Behaviour against SQL Server: tests/e2e/test_dq_error.py.
"""

import re
from pathlib import Path

import pytest

from tests.unit.test_reject_rules import catalogue, functions

REPO = Path(__file__).resolve().parents[2]
SILVER = REPO / "sql" / "silver"
PROC = (SILVER / "209_dq_error.sql").read_text(encoding="utf-8")
REJECT_SQL = (SILVER / "207_reject_rules.sql").read_text(encoding="utf-8")
WARN_SQL = (SILVER / "208_warning_rules.sql").read_text(encoding="utf-8")
AUDIT = (REPO / "sql" / "audit" / "010_audit_tables.sql").read_text(encoding="utf-8")
DOC = (REPO / "Docs" / "dq_rules.md").read_text(encoding="utf-8")

REJECTS = set(functions(REJECT_SQL, "reject"))
WARNINGS = set(functions(WARN_SQL, "warn"))


def _branches() -> dict[str, str]:
    """{bronze table: the statement of its IF branch} in the procedure."""
    parts = re.split(r"\n    (?:ELSE )?IF @table_name = '(\w+)'\n", PROC)
    return {parts[i]: parts[i + 1].split("\n\n", 1)[0] for i in range(1, len(parts), 2)}


def test_the_procedure_accepts_exactly_the_tables_that_have_rules():
    accepted = re.search(r"IF @table_name NOT IN \(([^)]*)\)", PROC).group(1)
    assert set(re.findall(r"'(\w+)'", accepted)) == REJECTS
    assert set(_branches()) == REJECTS


@pytest.mark.parametrize("table", sorted(REJECTS))
def test_each_branch_calls_its_own_functions_only(table):
    called = re.findall(r"silver\.fn_(reject|warn)_(\w+)\(@file_id\)", _branches()[table])
    expected = [("reject", table)] + ([("warn", table)] if table in WARNINGS else [])
    assert called == expected


def test_every_rule_function_is_called_once():
    called = re.findall(r"silver\.(fn_(?:reject|warn)_\w+)\(@file_id\)", PROC)
    assert sorted(called) == sorted([f"fn_reject_{t}" for t in REJECTS] + [f"fn_warn_{t}" for t in WARNINGS])


def test_earlier_findings_are_replaced_in_one_transaction():
    body = PROC.split("BEGIN TRANSACTION;", 1)[1].split("COMMIT TRANSACTION;", 1)[0]
    assert "DELETE audit.dq_error WHERE file_id = @file_id AND table_name = @table_name;" in body
    assert "INSERT audit.dq_error" in body
    assert "SET XACT_ABORT ON;" in PROC


def test_dq_error_holds_what_the_brief_asks_for():
    """Rule, column, bad value, source file; plus the bronze row it points at and the run that checked it."""
    table = re.search(r"CREATE TABLE audit\.dq_error \((.*?)\n\);", AUDIT, re.S).group(1)
    columns = dict(re.findall(r"^    (\w+)\s+(.+)$", table, re.M))
    for name in ("run_id", "file_id", "table_name", "source_row_num", "rule_code", "column_name", "severity"):
        assert "NOT NULL" in columns[name].split("--")[0], name
    assert columns["bad_value"].startswith("nvarchar(400)")
    assert "FK_audit_dq_error_rule REFERENCES audit.dq_rule (rule_code)" in table
    assert "FK_audit_dq_error_file REFERENCES audit.file_log (file_id)" in table


def test_the_rules_catalogue_document_matches_the_sql_seeds():
    documented = {
        code: (column, severity, meaning)
        for code, column, severity, meaning in re.findall(
            r"^\| `(\w+)` \| `(\w+)` \| (REJECT|WARN) \| (.+?) \|$", DOC, re.M
        )
    }
    seeded = {}
    for sql in (REJECT_SQL, WARN_SQL):
        seed = re.search(r"USING\s*\(VALUES(.*?)\)\s*AS\s+source", sql, re.S).group(1)
        for code, column, severity, meaning in re.findall(
            r"\('(\w+)',\s*'\w+',\s*'(\w+)',\s*'(\w+)',\s*N'((?:[^']|'')*)'\)", seed
        ):
            seeded[code] = (column, severity, meaning.replace("''", "'"))
    assert documented == seeded
    assert set(seeded) == set(catalogue(REJECT_SQL)) | set(catalogue(WARN_SQL))
