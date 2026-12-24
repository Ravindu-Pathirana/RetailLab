"""Reconciliation (Task 23, requirement 3.3, ADR 0016) without SQL Server.

The silver load writes its counts to audit.silver_load (sql/silver/210); audit.usp_reconcile_run
(sql/silver/220) adds them up per source per run beside the rows received, counted in bronze. These checks
keep the pieces in step: every bronze table with data rows is counted, and the balance is the same five
terms everywhere. Behaviour against SQL Server: tests/e2e/test_reconciliation.py and
tests/e2e/test_row_rules_real_data.py.
"""

import re
from pathlib import Path

from tests.e2e.conftest import SOURCE_TABLES

REPO = Path(__file__).resolve().parents[2]
AUDIT = (REPO / "sql" / "audit" / "010_audit_tables.sql").read_text(encoding="utf-8")
LOAD = (REPO / "sql" / "silver" / "210_silver_procs.sql").read_text(encoding="utf-8")
RECONCILE = (REPO / "sql" / "silver" / "220_reconciliation.sql").read_text(encoding="utf-8")

TERMS = {"rows_rejected", "rows_duplicate", "rows_outdated", "rows_inserted", "rows_updated"}


def _table(name: str) -> str:
    return AUDIT.split(f"CREATE TABLE audit.{name} (", 1)[1].split("\nGO", 1)[0]


def _proc(text: str, name: str) -> str:
    return text.split(f"CREATE OR ALTER PROCEDURE {name}", 1)[1].split("\nGO", 1)[0]


def _terms(expression: str) -> set[str]:
    return set(re.findall(r"rows_\w+", expression)) - {"rows_received"}


def test_every_bronze_table_with_data_rows_is_counted_once():
    """The CRM header (crm_extract) is one row about the file, not a customer."""
    body = _proc(RECONCILE, "audit.usp_reconcile_run")
    counted = re.findall(r"FROM bronze\.\[?(\w+)\]? WHERE file_id IN", body)
    assert sorted(counted) == sorted(t for tables in SOURCE_TABLES.values() for t in tables)
    assert "crm_extract" not in body


def test_the_balance_is_the_same_five_terms_everywhere():
    reconciliation = _table("reconciliation")
    unexplained = reconciliation.split("rows_unexplained   AS (", 1)[1].split("PERSISTED", 1)[0]
    balanced = reconciliation.split("is_balanced        AS (", 1)[1].split("PERSISTED", 1)[0]
    # plus the rows a skipped or failed silver load left waiting for the next run (Task 38, ADR 0033)
    assert _terms(unexplained) == _terms(balanced) == TERMS | {"rows_waiting"}
    # the upgrade block of older databases makes the same two columns
    upgrade = AUDIT.split("IF COL_LENGTH(N'audit.reconciliation', N'rows_waiting') IS NULL", 1)[1]
    upgrade = upgrade.split("\nGO", 1)[0]
    for column in ("rows_unexplained AS (", "is_balanced AS ("):
        assert _terms(upgrade.split(column, 1)[1].split("PERSISTED", 1)[0]) == TERMS | {"rows_waiting"}
    duplicates = reconciliation.split("duplicates_removed AS (", 1)[1].split("PERSISTED", 1)[0]
    assert _terms(duplicates) == {"rows_duplicate", "rows_outdated"}  # brief: "duplicates removed"
    silver_load = _table("silver_load").split("CK_audit_silver_load_balanced CHECK (", 1)[1]
    assert _terms(silver_load.split(")\n", 1)[0]) == TERMS
    # the silver load refuses to commit a file whose rows do not add up (THROW 50033)
    check = _proc(LOAD, "silver.usp_load_table").split("IF @rows_received <> ", 1)[1].split("\n", 1)[0]
    assert {t.replace("@", "") for t in re.findall(r"@rows_\w+", check)} == TERMS


def test_the_silver_load_records_its_counts_in_its_own_transaction():
    body = _proc(LOAD, "silver.usp_load_table")
    transaction = body.split("BEGIN TRANSACTION;", 1)[1].split("COMMIT TRANSACTION;", 1)[0]
    counts = transaction.split("IF @log_rules = 1\n    BEGIN", 1)[1]  # not again for the late-return re-check
    assert "UPDATE audit.silver_load" in counts and "INSERT audit.silver_load" in counts
    assert "rows_late_loaded" not in counts  # the re-check's count is kept when the file is loaded again
    recheck = _proc(LOAD, "silver.usp_recheck_late_returns")
    assert "rows_late_loaded += @inserted" in recheck


def test_reconciling_a_run_again_replaces_its_rows():
    body = _proc(RECONCILE, "audit.usp_reconcile_run")
    transaction = body.split("BEGIN TRANSACTION;", 1)[1].split("COMMIT TRANSACTION;", 1)[0]
    assert transaction.index("DELETE audit.reconciliation WHERE run_id = @run_id;") < transaction.index(
        "INSERT audit.reconciliation"
    )
