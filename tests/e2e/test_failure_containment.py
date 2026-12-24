"""Containing failures (Task 38, brief 5.4, ADR 0033), end to end on the fixture days.

"If one step fails, steps that don't depend on it still run, and the run is marked as failed."

The failure here is a real one, not a monkeypatch: Day 0's sales file is held open with no sharing allowed,
as Excel holds a workbook it has open, so the pipeline cannot even read it to hash it. Then:
  - the other files load and are archived; the sales file is FAILED and stays in Landing;
  - stores, products and customers go on to silver and to their gold dimensions;
  - what needs the sales waits: the returns (checked against the sales), the customer dimension
    (placeholders for late customers), both facts; each SKIPPED with the reason;
  - the checks all run and pass: the waiting returns are counted as rows_waiting, not as lost, and are not
    scored yet; gold equals silver (neither has sales yet);
  - the run is FAILED, exit code 1, and a RUN_FAILED alert lists the file and the skipped steps;
  - once the file is closed, the next run loads it and everything that waited: the warehouse is the same
    as a Day 0 that never failed.

Run locally (SQL Server needed, not in CI): pytest -m e2e tests/e2e/test_failure_containment.py
"""

from __future__ import annotations

import ctypes
import json
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import pytest

from brightmart import pipeline
from brightmart.cli import main
from tests.e2e.test_one_day import _land_fixtures, calendar_kept  # noqa: F401 (calendar_kept: a fixture)
from tests.e2e.test_pipeline_layers import _gold_totals, _new_run, _steps

pytestmark = pytest.mark.e2e

SALES = Path("pos_sales", "2026", "11", "27", "sales_history_20231129_20261127.csv")
RETURNS = Path("returns", "2026", "11", "27", "returns_history_20261127.json")


@contextmanager
def held_open(path: Path):
    """Open the file the way Excel does: no other program may read, write or move it until it is closed."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = ctypes.c_void_p
    generic_read, no_sharing, open_existing = 0x80000000, 0, 3
    handle = kernel32.CreateFileW(str(path), generic_read, no_sharing, None, open_existing, 0, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def _rows(conn, sql: str, *params) -> list[tuple]:
    found = [tuple(r) for r in conn.cursor().execute(sql, *params).fetchall()]
    conn.commit()
    return found


def test_a_file_held_open_fails_alone_and_the_next_run_finishes_the_day(calendar_kept, test_db, env):  # noqa: F811
    conn, run_ids = test_db
    landing = env / "Landing"
    _land_fixtures(landing)
    returns_received = len(json.loads((landing / RETURNS).read_text(encoding="utf-8")))

    with held_open(landing / SALES):
        assert main(["run", "--as-of", "2026-11-27", "--trigger", "TEST"]) == pipeline.EXIT_FAILED
    failed = _new_run(conn, run_ids)

    # bronze: only the sales file failed; it is still in Landing, the others are archived
    files = dict(_rows(conn, "SELECT source_name, status FROM audit.file_log WHERE run_id = ?", failed))
    assert files == {
        "store_master": "LOADED",
        "erp_products": "LOADED",
        "crm_customers": "LOADED",
        "returns": "LOADED",
    }  # a file that cannot be read has no hash, so no file_log row: its bronze step says why
    (bronze_error,) = _rows(
        conn,
        "SELECT error_message FROM audit.step_log "
        "WHERE run_id = ? AND step_name = 'bronze' AND status = 'FAILED'",
        failed,
    )
    assert bronze_error[0].startswith("PermissionError:")
    assert (landing / SALES).exists() and not (landing / RETURNS).exists()

    # silver, gold and the checks: what does not need the sales ran, the rest waits, the checks pass
    steps = _steps(conn, failed)
    assert [(name, status) for name, status, _ in steps] == [
        ("silver store_master", "SUCCEEDED"),
        ("silver erp_category", "SUCCEEDED"),
        ("silver erp_product", "SUCCEEDED"),
        ("silver crm_customer", "SUCCEEDED"),
        ("silver recheck_late_returns", "SKIPPED"),
        ("silver returns", "SKIPPED"),
        ("gold dim_date", "SUCCEEDED"),
        ("gold dim_store", "SUCCEEDED"),
        ("gold dim_product", "SUCCEEDED"),
        ("gold dim_customer", "SKIPPED"),
        ("gold fact_sales", "SKIPPED"),
        ("gold fact_returns", "SKIPPED"),
        ("check reconcile_run", "SUCCEEDED"),
        ("check dq_score", "SUCCEEDED"),
        ("check reconcile_gold", "SUCCEEDED"),
    ]
    errors = {name: error for name, _, error in steps}
    assert errors["silver returns"] == (
        "waits for silver pos_sales (a pos_sales file FAILED in bronze), "
        "silver recheck_late_returns (skipped)"
    )
    assert errors["gold dim_customer"] == "waits for silver pos_sales (a pos_sales file FAILED in bronze)"
    assert errors["gold fact_returns"] == "waits for silver returns (skipped), gold fact_sales (skipped)"
    counts = _rows(
        conn, "SELECT COUNT(*) FROM gold.dim_store UNION ALL SELECT COUNT(*) FROM gold.dim_product"
    )
    assert [c for (c,) in counts] == [3, 3]
    assert _gold_totals(conn) == (0, None, 0, None)

    # the returns are waiting in bronze, not lost: balanced, and not scored until they are checked
    reconciliation = _rows(
        conn,
        "SELECT source_name, rows_received, rows_waiting, is_balanced FROM audit.reconciliation "
        "WHERE run_id = ? ORDER BY source_name",
        failed,
    )
    assert ("returns", returns_received, returns_received, True) in reconciliation
    assert all(balanced for *_, balanced in reconciliation)
    scored = [s for (s,) in _rows(conn, "SELECT source_name FROM audit.dq_score WHERE run_id = ?", failed)]
    assert "returns" not in scored and "store_master" in scored

    # the run is FAILED, and says why; the alert lists the file and the steps that waited
    status, message = _rows(conn, "SELECT status, message FROM audit.etl_run WHERE run_id = ?", failed)[0]
    assert status == "FAILED"
    assert "FAILED pos_sales/sales_history_20231129_20261127.csv: PermissionError" in message
    assert "SKIPPED gold fact_sales: waits for" in message
    alerts = dict(_rows(conn, "SELECT alert_type, body FROM audit.alert_log WHERE run_id = ?", failed))
    assert sorted(alerts) == ["DQ_SCORE_LOW", "RUN_FAILED"]  # not FILE_MISSING: the file is there
    assert "sales_history_20231129_20261127.csv" in alerts["RUN_FAILED"]
    assert "gold fact_sales" in alerts["RUN_FAILED"]

    # the file is closed: the next run loads it and everything that waited, and every step succeeds
    assert main(["run", "--as-of", "2026-11-27", "--trigger", "TEST"]) == pipeline.EXIT_OK
    again = _new_run(conn, run_ids)
    assert all(status == "SUCCEEDED" for _, status, _ in _steps(conn, again))
    assert not (landing / SALES).exists()
    # the same warehouse as a Day 0 that never failed (test_pipeline_layers, test_one_day)
    assert _gold_totals(conn) == (3, Decimal("22.30"), 1, Decimal("3.15"))
    reconciliation = _rows(
        conn,
        "SELECT source_name, rows_received, rows_waiting, is_balanced FROM audit.reconciliation "
        "WHERE run_id = ? ORDER BY source_name",
        again,
    )
    assert ("returns", returns_received, 0, True) in reconciliation
    assert all(balanced for *_, balanced in reconciliation)
    assert _rows(
        conn, "SELECT COUNT(*) FROM audit.alert_log WHERE run_id = ? AND alert_type = 'RUN_FAILED'", again
    ) == [(0,)]
