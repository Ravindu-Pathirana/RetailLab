"""Reprocess one file, rebuild one month (Task 39, brief 2.5, ADR 0034), end to end on the fixture days.

"A single file can be reloaded and a single month rebuilt, with totals unchanged."

- reprocess-file: the Day 1 sales file goes through bronze, silver, gold and the checks again, from its
  archived copy, under the same file_id: every row is a duplicate, the gold totals are unchanged; bronze rows
  lost by accident come back; a numbered archived copy (`__2`) is found by its content
- rebuild-month: a month of gold facts is deleted and loaded again from silver: unchanged; a month that had
  drifted from silver (a fact row deleted by hand) comes back equal to silver; the watermarks do not move
- both: their own run (run_type), the lock, no FILE_MISSING / DQ alerts, clear refusals that change nothing

Run locally (SQL Server needed, not in CI): pytest -m e2e tests/e2e/test_recovery.py
"""

from __future__ import annotations

import pytest

from brightmart import pipeline, recovery
from brightmart.cli import main
from brightmart.config import load_settings
from brightmart.db import connect
from brightmart.lock import pipeline_lock
from tests.e2e.test_one_day import _land_fixtures, calendar_kept  # noqa: F401 (calendar_kept: a fixture)
from tests.e2e.test_pipeline_layers import _new_run, _steps

pytestmark = pytest.mark.e2e


FACT_ROWS = (
    "SELECT order_id, line_number, date_key, product_key, customer_key, net_sales FROM gold.fact_sales "
    "ORDER BY order_id, line_number"
)


def _rows(conn, sql: str, *params) -> list[tuple]:
    found = [tuple(r) for r in conn.cursor().execute(sql, *params).fetchall()]
    conn.commit()
    return found


def _one(conn, sql: str, *params):
    return _rows(conn, sql, *params)[0][0]


@pytest.fixture
def two_days(calendar_kept, test_db, env):  # noqa: F811
    """Day 0 and Day 1 of the fixtures, loaded by the CLI: (conn, run_ids, Day 1 sales file_id)."""
    conn, run_ids = test_db
    _land_fixtures(env / "Landing")
    for as_of in ("2026-11-27", "2026-11-28"):
        assert main(["run", "--as-of", as_of, "--trigger", "TEST"]) == pipeline.EXIT_OK
        _new_run(conn, run_ids)
    file_id = _one(conn, "SELECT file_id FROM audit.file_log WHERE file_name = 'sales_20261128.csv'")
    return conn, run_ids, file_id


def _run_row(conn, run_id: int) -> tuple:
    return _rows(conn, "SELECT run_type, status, message FROM audit.etl_run WHERE run_id = ?", run_id)[0]


def test_a_reprocessed_file_changes_no_totals(two_days):
    conn, run_ids, file_id = two_days
    before = recovery.gold_totals(conn)
    bronze = _one(conn, "SELECT COUNT(*) FROM bronze.pos_sales WHERE file_id = ?", file_id)

    assert main(["reprocess-file", str(file_id), "--trigger", "TEST"]) == pipeline.EXIT_OK
    run_id = _new_run(conn, run_ids)

    run_type, status, message = _run_row(conn, run_id)
    assert (run_type, status) == ("REPROCESS", "SUCCEEDED")
    assert f"Reprocess file_id {file_id} (pos_sales/sales_20261128.csv, landing date 2026-11-28)" in message
    assert "gold totals unchanged" in message
    steps = _rows(
        conn,
        "SELECT step_name, status, file_id FROM audit.step_log WHERE run_id = ? ORDER BY step_id",
        run_id,
    )
    assert steps[:3] == [
        ("reprocess", "SUCCEEDED", file_id),
        ("silver pos_sales", "SUCCEEDED", file_id),
        ("silver recheck_late_returns", "SUCCEEDED", None),
    ]
    assert all(status == "SUCCEEDED" for _, status, _ in steps)
    # the same rows back in bronze, under the same file_id, tagged with the reprocess run
    assert _rows(
        conn, "SELECT COUNT(*), MIN(run_id), MAX(run_id) FROM bronze.pos_sales WHERE file_id = ?", file_id
    ) == [(bronze, run_id, run_id)]
    # silver: every row seen before (duplicate or outdated), nothing written; the counts balance
    loads = _rows(
        conn,
        "SELECT rows_received, rows_rejected, rows_duplicate + rows_outdated, rows_inserted, rows_updated "
        "FROM audit.silver_load WHERE run_id = ? AND file_id = ?",
        run_id,
        file_id,
    )
    ((received, rejected, duplicates, inserted, updated),) = loads
    assert (received, inserted, updated) == (bronze, 0, 0) and rejected + duplicates == bronze
    assert _rows(conn, "SELECT is_balanced FROM audit.reconciliation WHERE run_id = ?", run_id) == [(True,)]
    assert recovery.gold_totals(conn) == before
    assert (
        _one(conn, "SELECT COUNT(*) FROM audit.alert_log WHERE run_id = ?", run_id) == 0
    )  # no DQ alert again


def test_bronze_rows_lost_by_accident_come_back_from_the_archived_copy(two_days, env):
    conn, run_ids, file_id = two_days
    bronze = _one(conn, "SELECT COUNT(*) FROM bronze.pos_sales WHERE file_id = ?", file_id)
    conn.cursor().execute("DELETE bronze.pos_sales WHERE file_id = ? AND source_row_num <= 2", file_id)
    conn.commit()
    # and the archived copy got a number when it was archived (a name clash, ADR 0006): found by its content
    archived = next((env / "Archive" / "pos_sales").rglob("sales_20261128.csv"))
    archived.rename(archived.with_name("sales_20261128__2.csv"))

    assert main(["reprocess-file", "sales_20261128.csv", "--trigger", "TEST"]) == pipeline.EXIT_OK
    run_id = _new_run(conn, run_ids)

    assert _one(conn, "SELECT COUNT(*) FROM bronze.pos_sales WHERE file_id = ?", file_id) == bronze
    assert "from sales_20261128__2.csv" in _run_row(conn, run_id)[2]
    assert main(["check-counts", "--as-of", "2026-11-28"]) == pipeline.EXIT_OK


def test_a_rebuilt_month_comes_back_unchanged_and_the_marks_stay(two_days):
    conn, run_ids, _ = two_days
    month = _one(
        conn,
        "SELECT TOP 1 date_key / 100 FROM gold.fact_sales GROUP BY date_key / 100 ORDER BY COUNT(*) DESC",
    )
    label = f"{month // 100}-{month % 100:02d}"
    rows_before = _rows(
        conn,
        FACT_ROWS,
    )
    before, month_before = recovery.gold_totals(conn), recovery.gold_totals(conn, month)
    marks = _rows(conn, "SELECT process_name, last_run_id FROM audit.watermark ORDER BY 1")
    assert month_before.sales_lines > 0

    assert main(["rebuild-month", label, "--trigger", "TEST"]) == pipeline.EXIT_OK
    run_id = _new_run(conn, run_ids)

    run_type, status, message = _run_row(conn, run_id)
    assert (run_type, status) == ("REBUILD", "SUCCEEDED")
    assert f"month {label} totals unchanged" in message and "gold totals unchanged" in message
    assert f"{month_before.sales_lines:,} sale lines and" in message
    assert _rows(
        conn, "SELECT step_name, status FROM audit.step_log WHERE run_id = ? ORDER BY step_id", run_id
    ) == [
        ("gold rebuild_month", "SUCCEEDED"),
        ("check reconcile_gold", "SUCCEEDED"),
    ]
    assert recovery.gold_totals(conn, month) == month_before and recovery.gold_totals(conn) == before
    # the same rows, keys and amounts; now written by the rebuild run
    assert (
        _rows(
            conn,
            FACT_ROWS,
        )
        == rows_before
    )
    assert (
        _one(conn, "SELECT COUNT(*) FROM gold.fact_sales WHERE inserted_run_id = ?", run_id)
        == month_before.sales_lines
    )
    assert _rows(conn, "SELECT process_name, last_run_id FROM audit.watermark ORDER BY 1") == marks
    # the next daily run goes on from the marks as if nothing happened
    assert main(["run", "--as-of", "2026-11-28", "--trigger", "TEST"]) == pipeline.EXIT_OK
    again = _new_run(conn, run_ids)
    assert all(s == "SUCCEEDED" for _, s, _ in _steps(conn, again))
    assert recovery.gold_totals(conn) == before


def test_a_month_that_drifted_from_silver_comes_back_equal_to_silver(two_days):
    conn, run_ids, _ = two_days
    before = recovery.gold_totals(conn)
    # a sale line deleted from gold by hand (with its returns): gold no longer equals silver
    order_id, line, month = _rows(
        conn,
        "SELECT TOP 1 order_id, line_number, date_key / 100 FROM gold.fact_sales f "
        "WHERE NOT EXISTS (SELECT 1 FROM gold.fact_returns r WHERE r.order_id = f.order_id "
        "AND r.line_number = f.line_number) ORDER BY order_id",
    )[0]
    conn.cursor().execute("DELETE gold.fact_sales WHERE order_id = ? AND line_number = ?", order_id, line)
    conn.commit()
    damaged = recovery.gold_totals(conn, month)

    assert (
        main(["rebuild-month", f"{month // 100}-{month % 100:02d}", "--trigger", "TEST"]) == pipeline.EXIT_OK
    )
    run_id = _new_run(conn, run_ids)

    assert recovery.gold_totals(conn) == before
    assert recovery.gold_totals(conn, month).sales_lines == damaged.sales_lines + 1
    message = _run_row(conn, run_id)[2]
    assert "totals CHANGED" in message and "gold equals silver" in message


@pytest.mark.parametrize(
    ("args", "error"),
    [
        (["reprocess-file", "999999999"], "No file '999999999' in audit.file_log"),
        (["reprocess-file", "returns 20261128 (copy).json"], "was never loaded (status REJECTED)"),
    ],
)
def test_a_file_that_cannot_be_reprocessed_is_refused_and_nothing_changes(two_days, capsys, args, error):
    conn, _, _ = two_days
    runs = _one(conn, "SELECT COUNT(*) FROM audit.etl_run")

    assert main([*args, "--trigger", "TEST"]) == pipeline.EXIT_CONFIG

    assert error in capsys.readouterr().err
    assert _one(conn, "SELECT COUNT(*) FROM audit.etl_run") == runs


def test_a_dry_run_finds_and_checks_the_file_and_changes_nothing(two_days, capsys):
    conn, _, file_id = two_days
    runs = _one(conn, "SELECT COUNT(*) FROM audit.etl_run")

    assert main(["reprocess-file", str(file_id), "--dry-run"]) == pipeline.EXIT_OK
    assert main(["rebuild-month", "2026-11", "--dry-run"]) == pipeline.EXIT_OK

    out = capsys.readouterr().out
    assert f"file_id {file_id}  pos_sales/sales_20261128.csv" in out and "rows would be loaded again" in out
    assert "2026-11: " in out and "sale lines" in out
    assert _one(conn, "SELECT COUNT(*) FROM audit.etl_run") == runs


def test_both_wait_for_no_one_while_a_run_holds_the_lock(two_days, capsys):
    conn, _, file_id = two_days
    settings = load_settings()
    runs = _one(conn, "SELECT COUNT(*) FROM audit.etl_run")
    holder = connect(settings, settings.test_sql_database)
    try:
        with pipeline_lock(holder):
            assert main(["reprocess-file", str(file_id)]) == pipeline.EXIT_ALREADY_RUNNING
            assert main(["rebuild-month", "2026-11"]) == pipeline.EXIT_ALREADY_RUNNING
    finally:
        holder.close()
    assert "Another pipeline run is active" in capsys.readouterr().out
    assert _one(conn, "SELECT COUNT(*) FROM audit.etl_run") == runs


def test_the_runs_show_their_type_in_the_health_view(two_days):
    conn, run_ids, file_id = two_days
    assert main(["reprocess-file", str(file_id), "--trigger", "TEST"]) == pipeline.EXIT_OK
    reprocess = _new_run(conn, run_ids)
    assert main(["rebuild-month", "2026-11", "--trigger", "TEST"]) == pipeline.EXIT_OK
    rebuild = _new_run(conn, run_ids)

    shown = _rows(
        conn,
        "SELECT run_id, run_type, is_on_time, is_last_success FROM gold.vw_pipeline_run "
        "WHERE run_id >= ? ORDER BY run_id",
        run_ids[0],
    )
    assert shown == [
        (run_ids[0], "DAILY", False, False),  # 2026: long past its 07:00 deadline when the test runs
        (run_ids[1], "DAILY", False, True),  # the last successful DAILY run, not the rebuild
        (reprocess, "REPROCESS", False, False),
        (rebuild, "REBUILD", False, False),
    ]
