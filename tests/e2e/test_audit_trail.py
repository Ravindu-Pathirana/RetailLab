"""The audit trail against the real test database (Task 65, requirement 5.2).

"Every run, file, step, row count and error is recorded and can be queried": one day with a loaded,
a re-sent, a rejected and a failed file, read back through audit.v_run_log and audit.v_run_summary.

Run locally: pytest -m e2e tests/e2e/test_audit_trail.py
"""

from __future__ import annotations

from datetime import date

import pytest

from brightmart import pipeline
from brightmart.config import load_settings
from brightmart.contracts import load_contracts
from brightmart.ingest import bronze_loader
from brightmart.lock import close_abandoned_runs
from tests.conftest import drop_file

pytestmark = pytest.mark.e2e

CONTRACTS = load_contracts()
BRONZE = [
    "store_master",
    "erp_product",
    "erp_category",
    "crm_extract",
    "crm_customer",
    "pos_sales",
    "returns",
]
HEADER = ",".join(CONTRACTS["pos_sales"].required_columns["sales"])
SALES = HEADER + "\n" + "".join(f"O{i},1,2026-11-28,STR001,,SKU-1,1,1.00,0,card\n" for i in range(12))
RETURNS = (
    '[{"return_id": "R1", "order_id": "O1", "line_number": 1, "return_date": "2026-11-28",'
    ' "quantity": 1, "reason": "x"}]'
)
STORES = "store_code,store_name,city,state,region,open_date\nSTR001,Main,Denver,CO,West,2020-01-01\n"


@pytest.fixture
def test_db(env, monkeypatch):
    from brightmart.db import connect

    settings = load_settings()
    monkeypatch.setenv("SQL_DATABASE", settings.test_sql_database)
    conn = connect(settings, settings.test_sql_database)
    run_ids: list[int] = []
    yield conn, run_ids
    try:
        conn.rollback()
        cur = conn.cursor()
        for run_id in reversed(run_ids):  # newest first: a re-sent file points at an older run's file
            for table in BRONZE:
                cur.execute(f"DELETE bronze.{table} WHERE run_id = ?", run_id)
            cur.execute("DELETE audit.alert_log WHERE run_id = ?", run_id)  # Task 37
            cur.execute("DELETE audit.step_log WHERE run_id = ?", run_id)
            cur.execute("DELETE audit.file_log WHERE run_id = ?", run_id)
            cur.execute("DELETE audit.etl_run WHERE run_id = ?", run_id)
        conn.commit()
    except Exception:
        conn.rollback()  # never leave a transaction open: it would block the next test
        raise
    finally:
        conn.close()


def _rows(conn, sql, *params):
    cursor = conn.cursor().execute(sql, *params)
    names = [c[0] for c in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def test_a_day_is_recorded_step_by_step_and_can_be_queried(test_db, env, monkeypatch):
    conn, run_ids = test_db
    drop_file(env, "pos_sales", "20261127", "sales_history_20231129_20261127.csv", SALES)
    _, day0 = pipeline.run(load_settings(), date(2026, 11, 27), trigger="TEST", bronze_only=True)
    run_ids.append(day0[0].run_id)

    drop_file(env, "pos_sales", "20261128", "sales_20261128.csv", SALES)  # same bytes: re-sent
    drop_file(env, "returns", "20261128", "returns_20261128.json", RETURNS)  # loads
    drop_file(env, "returns", "20261128", "returns-final.json", RETURNS)  # wrong name: rejected
    drop_file(env, "store_master", "20261128", "stores_20261128.csv", STORES)  # will fail to load
    real = bronze_loader._bulk_insert

    def stores_fail(cursor, table, df, run_id, file_id):
        if table == "bronze.store_master":
            raise ConnectionError("SQL Server stopped")
        real(cursor, table, df, run_id, file_id)

    monkeypatch.setattr(bronze_loader, "_bulk_insert", stores_fail)
    code, day1 = pipeline.run(load_settings(), date(2026, 11, 28), trigger="TEST", bronze_only=True)
    run_id = day1[0].run_id
    run_ids.append(run_id)
    assert code == pipeline.EXIT_FAILED

    log = _rows(
        conn,
        """SELECT step_name, source_name, step_status, rows_affected, error_message, file_name, file_status
           FROM audit.v_run_log WHERE run_id = ? ORDER BY step_id""",
        run_id,
    )
    got = [
        (
            r["step_name"],
            r["source_name"],
            r["step_status"],
            r["rows_affected"],
            r["file_name"],
            r["file_status"],
        )
        for r in log
    ]
    assert got == [
        ("discover", None, "SUCCEEDED", 4, None, None),
        ("bronze", "pos_sales", "SKIPPED", 0, "sales_20261128.csv", "SKIPPED_DUPLICATE"),
        ("bronze", "returns", "SKIPPED", 0, "returns-final.json", "REJECTED"),
        ("bronze", "returns", "SUCCEEDED", 1, "returns_20261128.json", "LOADED"),
        ("bronze", "store_master", "FAILED", 0, "stores_20261128.csv", "FAILED"),
    ]
    errors = [r["error_message"] for r in log]
    assert errors[0] is None and errors[3] is None
    assert errors[1].startswith(f"Same content as file_id {day0[0].files[0].file_id}")
    assert errors[2].startswith("Rejected: Wrong file name")
    assert errors[4] == "ConnectionError: SQL Server stopped"
    assert all(r["step_name"] for r in log)  # every step closed: none left RUNNING

    (summary,) = _rows(conn, "SELECT * FROM audit.v_run_summary WHERE run_id = ?", run_id)
    assert summary["status"] == "FAILED" and summary["trigger_type"] == "TEST"
    assert (summary["files_received"], summary["files_loaded"], summary["files_skipped_duplicate"]) == (
        4,
        1,
        1,
    )
    assert (summary["files_rejected"], summary["files_failed"], summary["rows_loaded"]) == (1, 1, 1)
    assert (summary["steps"], summary["steps_failed"]) == (5, 1)
    assert (
        summary["finished_at"] is not None and "FAILED store_master/stores_20261128.csv" in summary["message"]
    )


def test_a_step_left_running_by_a_killed_run_is_closed_by_the_next(test_db):
    conn, run_ids = test_db
    from brightmart import audit

    run_id = audit.start_run(conn, date(2026, 11, 28), "TEST")
    run_ids.append(run_id)
    step_id = audit.start_step(conn, run_id, "bronze", "pos_sales")  # ... and then the process "dies"

    close_abandoned_runs(conn)  # what the next run does once it holds the lock

    (step,) = _rows(
        conn, "SELECT status, error_message, finished_at FROM audit.step_log WHERE step_id = ?", step_id
    )
    assert step["status"] == "FAILED" and step["error_message"].startswith("Abandoned")
    assert step["finished_at"] is not None
