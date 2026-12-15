"""Bronze load against the real test database (Task 11).

Run locally: pytest -m e2e tests/e2e/test_bronze_load.py

Needs TEST_SQL_DATABASE (RetailDW_Test) built with scripts/build_database.ps1. Each test makes its own
audit.etl_run row and deletes everything that run wrote afterwards, so the database is left as found.
"""

from __future__ import annotations

from datetime import date

import pytest

from brightmart.config import load_settings
from brightmart.contracts import load_contracts
from brightmart.ingest import bronze_loader
from brightmart.ingest.process import process_file
from brightmart.paths import LandedFile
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
SALES_HEADER = ",".join(CONTRACTS["pos_sales"].required_columns["sales"])
SALES = (
    SALES_HEADER + "\n" + "".join(f"O{i},1,2026-11-28,STR001,,SKU-1,1,1.00,0,card\n" for i in range(1, 51))
)


@pytest.fixture
def db(env):
    from brightmart.db import connect

    settings = load_settings()
    conn = connect(settings, settings.test_sql_database)
    cur = conn.cursor()
    run_id = cur.execute(
        "INSERT audit.etl_run (as_of_date, trigger_type, status) OUTPUT inserted.run_id "
        "VALUES ('2026-11-28', 'TEST', 'RUNNING')"
    ).fetchone()[0]
    conn.commit()
    yield conn, run_id, settings
    conn.rollback()
    for table in BRONZE:
        cur.execute(f"DELETE bronze.{table} WHERE run_id = ?", run_id)
    cur.execute("DELETE audit.file_log WHERE run_id = ?", run_id)
    cur.execute("DELETE audit.etl_run WHERE run_id = ?", run_id)
    conn.commit()
    conn.close()


def _land(settings, name, content, source="pos_sales"):
    path = drop_file(settings.data_root, source, "20261128", name, content)
    return LandedFile(source, date(2026, 11, 28), path)


def _scalar(conn, sql, *params):
    return conn.cursor().execute(sql, *params).fetchone()[0]


def test_loaded_file_rows_and_status_commit_together_then_archive(db):
    conn, run_id, settings = db
    landed = _land(settings, "sales_20261128.csv", SALES)

    outcome = process_file(conn, landed, CONTRACTS["pos_sales"], run_id, settings.archive, settings.rejected)

    assert outcome.status == "LOADED" and outcome.rows == 50
    assert _scalar(conn, "SELECT COUNT(*) FROM bronze.pos_sales WHERE file_id = ?", outcome.file_id) == 50
    assert _scalar(conn, "SELECT status FROM audit.file_log WHERE file_id = ?", outcome.file_id) == "LOADED"
    assert _scalar(conn, "SELECT rows_read FROM audit.file_log WHERE file_id = ?", outcome.file_id) == 50
    first_last = (
        conn.cursor()
        .execute(
            "SELECT MIN(source_row_num), MAX(source_row_num) FROM bronze.pos_sales WHERE file_id = ?",
            outcome.file_id,
        )
        .fetchone()
    )
    assert tuple(first_last) == (1, 50)
    assert outcome.moved_to.exists() and not landed.path.exists()


def test_crash_mid_load_leaves_no_rows_and_the_file_in_landing(db, monkeypatch):
    conn, run_id, settings = db
    landed = _land(settings, "sales_20261128.csv", SALES)
    monkeypatch.setattr(bronze_loader, "BATCH_ROWS", 10)
    calls = {"n": 0}
    real = bronze_loader._bulk_insert

    def die_after_first_batches(cursor, table, df, run_id_, file_id):
        real(cursor, table, df.head(30), run_id_, file_id)  # 3 batches really reach SQL Server ...
        calls["n"] += 1
        raise ConnectionError("process killed")  # ... then the process "dies"

    monkeypatch.setattr(bronze_loader, "_bulk_insert", die_after_first_batches)

    outcome = process_file(conn, landed, CONTRACTS["pos_sales"], run_id, settings.archive, settings.rejected)

    assert calls["n"] == 1 and outcome.status == "FAILED" and "process killed" in outcome.reason
    assert _scalar(conn, "SELECT COUNT(*) FROM bronze.pos_sales WHERE run_id = ?", run_id) == 0
    assert _scalar(conn, "SELECT status FROM audit.file_log WHERE file_id = ?", outcome.file_id) == "FAILED"
    assert (
        _scalar(conn, "SELECT COUNT(*) FROM audit.file_log WHERE run_id = ? AND status <> 'FAILED'", run_id)
        == 0
    )
    assert landed.path.exists() and outcome.moved_to is None  # tried again on the next run


def test_value_too_long_fails_the_whole_file(db):
    conn, run_id, settings = db
    long_store = SALES.replace("O50,1,2026-11-28,STR001", "O50,1,2026-11-28," + "S" * 201)
    landed = _land(settings, "sales_20261128.csv", long_store)

    outcome = process_file(conn, landed, CONTRACTS["pos_sales"], run_id, settings.archive, settings.rejected)

    assert outcome.status == "FAILED"
    assert "bronze.pos_sales.store_code: 201 characters at source row 50" in outcome.reason
    assert _scalar(conn, "SELECT COUNT(*) FROM bronze.pos_sales WHERE run_id = ?", run_id) == 0


def test_rejected_file_is_logged_and_moved_to_rejected(db):
    conn, run_id, settings = db
    landed = _land(settings, "sales_20261128.csv", SALES_HEADER.replace(",quantity", "") + "\n")

    outcome = process_file(conn, landed, CONTRACTS["pos_sales"], run_id, settings.archive, settings.rejected)

    assert outcome.status == "REJECTED" and outcome.moved_to.parent.name == "28"
    row = (
        conn.cursor()
        .execute("SELECT status, reject_reason FROM audit.file_log WHERE file_id = ?", outcome.file_id)
        .fetchone()
    )
    assert row[0] == "REJECTED" and "missing required columns: ['quantity']" in row[1]


def test_same_content_cannot_be_loaded_twice(db):
    """Until Task 12 skips it earlier, the unique hash index stops a second load; the first stays intact."""
    conn, run_id, settings = db
    first = process_file(
        conn, _land(settings, "sales_20261128.csv", SALES), CONTRACTS["pos_sales"], run_id, settings.archive,
        settings.rejected,
    )  # fmt: skip
    again = process_file(
        conn, _land(settings, "sales_20261128.csv", SALES), CONTRACTS["pos_sales"], run_id, settings.archive,
        settings.rejected,
    )  # fmt: skip

    assert first.status == "LOADED" and again.status == "FAILED"
    assert "UX_audit_file_log_hash_loaded" in again.reason
    assert _scalar(conn, "SELECT COUNT(*) FROM bronze.pos_sales WHERE run_id = ?", run_id) == 50
