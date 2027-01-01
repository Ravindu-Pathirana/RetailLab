"""The expected-file calendar in the database (Task 69, brief 5.3 and 7.4, ADR 0037).

  - expected_files.sync copies the contracts' calendar into audit.expected_file;
  - gold.vw_expected_file says, per business date and expected source: ON_TIME, LATE, NOT_LOADED, MISSING or
    NOT_DUE, on audit rows with known times (one transaction, rolled back);
  - a real run copies the calendar, and the view follows the files the run saw.

Run locally: pytest -m e2e tests/e2e/test_expected_files.py
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from brightmart import expected_files, pipeline
from brightmart.config import load_settings
from brightmart.contracts import load_contracts
from tests.e2e.test_one_day import _land_fixtures, calendar_kept  # noqa: F401

pytestmark = pytest.mark.e2e

CONTRACTS = load_contracts()


@pytest.fixture
def conn(env):
    from brightmart.db import connect

    settings = load_settings()
    c = connect(settings, settings.test_sql_database)
    yield c
    try:
        expected_files.sync(c, CONTRACTS)  # the real calendar back, whatever a test synced
    finally:
        c.close()


def _table(conn) -> list[tuple]:
    rows = [
        tuple(r)
        for r in conn.cursor()
        .execute("SELECT source_name, arrival, weekdays, due_minutes FROM audit.expected_file ORDER BY 1")
        .fetchall()
    ]
    conn.commit()
    return rows


def test_sync_copies_the_calendar_from_the_contracts(conn):
    expected_files.sync(conn, CONTRACTS)

    assert _table(conn) == [
        ("crm_customers", "daily", None, 1860),
        ("erp_products", "on_change", None, 1860),
        ("pos_sales", "daily", None, 1860),
        ("returns", "daily", None, 1860),
        ("store_master", "on_change", None, 1860),
    ]


def test_sync_follows_a_changed_calendar_and_keeps_unchanged_rows(conn):
    expected_files.sync(conn, CONTRACTS)
    before = dict(conn.cursor().execute("SELECT source_name, changed_at FROM audit.expected_file").fetchall())
    conn.commit()
    changed = dict(CONTRACTS)
    changed["returns"] = replace(CONTRACTS["returns"], arrival="weekly", weekdays=(1, 4), due_minutes=1500)
    del changed["store_master"]  # a contract removed from config

    expected_files.sync(conn, changed)

    assert ("returns", "weekly", "1,4", 1500) in _table(conn)
    assert "store_master" not in {r[0] for r in _table(conn)}
    after = dict(conn.cursor().execute("SELECT source_name, changed_at FROM audit.expected_file").fetchall())
    conn.commit()
    assert after["pos_sales"] == before["pos_sales"] and after["returns"] > before["returns"]


# --- the view, on audit rows with known times --------------------------------------------------------------

MON, TUE = date(2026, 11, 30), date(2026, 12, 1)  # 2026-11-30 is a Monday


def _view_rows(cur) -> dict[tuple, tuple]:
    rows = cur.execute(
        "SELECT business_date, source_name, is_scheduled, status, hours_late, files_arrived, files_loaded "
        "FROM gold.vw_expected_file"
    ).fetchall()
    return {(r.business_date, r.source_name): tuple(r)[2:] for r in rows}


def test_the_view_says_on_time_late_missing_not_loaded_and_not_due(conn):
    cur = conn.cursor()
    try:
        today = cur.execute("SELECT CAST(SYSDATETIME() AS date)").fetchone()[0]
        monday_after = MON + timedelta(days=7)
        # the view takes its dates from the calendar, which a run widens; a new build starts at this year
        cur.execute("EXEC gold.usp_fill_dim_date '2026-01-01', '2026-12-31'")
        # the calendar: sales daily, returns on Mondays, stores a snapshot on change; all due D+1 07:00
        cur.execute("DELETE audit.expected_file")
        cur.execute(
            "INSERT audit.expected_file (source_name, arrival, weekdays, due_minutes) VALUES "
            "('pos_sales', 'daily', NULL, 1860), ('returns', 'weekly', '1', 1860), "
            "('store_master', 'on_change', NULL, 1860)"
        )
        run = cur.execute(
            "INSERT audit.etl_run (as_of_date, trigger_type, status) OUTPUT inserted.run_id "
            "VALUES (?, 'TEST', 'SUCCEEDED')",
            today,  # the newest daily run: the view's dates end today
        ).fetchone()[0]

        def file(source, day, status, finished, n):
            cur.execute(
                "INSERT audit.file_log (run_id, source_name, file_name, relative_path, landing_date, "
                "file_hash, file_size_bytes, status, reject_reason, started_at, finished_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)",
                run, source, f"f{n}", f"{source}\\f{n}", day, f"{n:064d}", status,
                "Wrong columns" if status == "REJECTED" else None, finished, finished,
            )  # fmt: skip

        file("pos_sales", MON, "LOADED", datetime(2026, 12, 1, 6, 30), 1)  # 30 min before 07:00 next day
        file("pos_sales", TUE, "LOADED", datetime(2026, 12, 3, 10, 0), 2)  # 27 h after its due time
        file("returns", MON, "REJECTED", datetime(2026, 12, 1, 6, 30), 3)  # arrived, not loadable
        file("store_master", TUE, "LOADED", datetime(2026, 12, 2, 6, 40), 4)  # the first snapshot
        rows = _view_rows(cur)
    finally:
        conn.rollback()

    # (is_scheduled, status, hours_late, files_arrived, files_loaded)
    assert rows[(MON, "pos_sales")] == (True, "ON_TIME", Decimal("0"), 1, 1)
    assert rows[(TUE, "pos_sales")] == (True, "LATE", Decimal("27"), 1, 1)
    assert rows[(MON, "returns")] == (True, "NOT_LOADED", Decimal("0"), 1, 0)
    assert (TUE, "returns") not in rows  # not a Monday: not expected, nothing came
    assert rows[(monday_after, "returns")][:2] == (True, "MISSING")
    assert rows[(monday_after, "returns")][2] > 24 * 7  # hours since it was due, so far
    assert rows[(MON, "store_master")][:2] == (True, "MISSING")  # expected until the first one is loaded
    assert rows[(TUE, "store_master")][:2] == (
        True,
        "ON_TIME",
    )  # still expected the day it came; 06:40 < 07:00
    assert (TUE + timedelta(days=1), "store_master") not in rows  # loaded once: only expected on change
    assert rows[(today, "pos_sales")][:2] == (True, "NOT_DUE")  # due tomorrow at 07:00
    assert min(d for d, _ in rows) == MON  # the dates start at the first landing date


# --- a real run -------------------------------------------------------------------------------------------


def test_a_run_copies_the_calendar_and_the_view_follows_its_files(calendar_kept, test_db, env, conn):  # noqa: F811
    db, run_ids = test_db
    db.cursor().execute("DELETE audit.expected_file")
    db.commit()
    _land_fixtures(env / "Landing")

    for day in (date(2026, 11, 27), date(2026, 11, 28)):
        code, (result,) = pipeline.run(load_settings(), day, trigger="TEST")
        run_ids.append(result.run_id)
        assert code == pipeline.EXIT_OK

    assert len(_table(db)) == len(CONTRACTS)  # the run synced it first
    rows = _view_rows(db.cursor())
    db.commit()
    # Day 0: all five sources expected and loaded; Day 1: the daily ones, and the store file that came anyway
    # The fixture days are long past their due time, so every loaded file was late (a replay).
    assert sorted((s, v[0], v[1]) for (d, s), v in rows.items() if d == date(2026, 11, 27)) == [
        (source, True, "LATE") for source in sorted(CONTRACTS)
    ]
    assert sorted((s, v[0], v[1]) for (d, s), v in rows.items() if d == date(2026, 11, 28)) == [
        ("crm_customers", True, "LATE"),
        ("pos_sales", True, "LATE"),
        ("returns", True, "LATE"),  # its rejected "(copy)" file does not matter: one file loaded
        ("store_master", False, "NOT_LOADED"),  # a re-sent copy of Day 0's file (SKIPPED_DUPLICATE)
    ]
