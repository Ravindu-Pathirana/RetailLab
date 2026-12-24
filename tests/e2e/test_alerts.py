"""End-to-end: alerts after real runs against the TEST database (Task 37, brief 5.3).

"A failed run, a missing expected file or a low data-quality score sends an e-mail."

The CLI runs the fixture days (tests/fixtures/landing) in this process; the mails go to the in-process fake
server of tests/fake_smtp.py, and every alert must also be in audit.alert_log with status SENT.

Run locally (SQL Server needed, not in CI): pytest -m e2e tests/e2e/test_alerts.py
"""

from __future__ import annotations

import pytest

from brightmart import pipeline, transform
from brightmart.cli import main
from tests.e2e.test_one_day import _land_fixtures, calendar_kept  # noqa: F401 (calendar_kept: a fixture)
from tests.fake_smtp import smtp  # noqa: F401 (a fixture)

pytestmark = pytest.mark.e2e


def _run(conn, run_ids: list[int], as_of: str, expected_code: int = pipeline.EXIT_OK) -> int:
    assert main(["run", "--as-of", as_of, "--trigger", "TEST"]) == expected_code
    run_id = conn.cursor().execute("SELECT MAX(run_id) FROM audit.etl_run").fetchone()[0]
    conn.commit()
    run_ids.append(run_id)  # test_db deletes what the run wrote, alert_log included
    return run_id


def _logged(conn, run_id: int) -> list[tuple[str, str, str]]:
    rows = conn.cursor().execute(
        "SELECT alert_type, status, recipients, subject FROM audit.alert_log "
        "WHERE run_id = ? ORDER BY alert_id",
        run_id,
    )
    found = [(r.alert_type, r.status, r.recipients, r.subject) for r in rows.fetchall()]
    conn.commit()
    return found


def _subjects(smtp) -> list[str]:  # noqa: F811
    return [m["Subject"].removeprefix("[BrightMart pipeline] ") for m in smtp.messages]


def test_low_scores_on_day_0_and_a_missing_file_on_day_1(calendar_kept, test_db, env, smtp):  # noqa: F811
    conn, run_ids = test_db
    _land_fixtures(env / "Landing")
    for name in ("returns_20261128.json", "returns 20261128 (copy).json"):  # Day 1's returns never come
        (env / "Landing" / "returns" / "2026" / "11" / "28" / name).unlink()

    day0 = _run(conn, run_ids, "2026-11-27")
    day0_mails = _subjects(smtp)
    day1 = _run(conn, run_ids, "2026-11-28")

    # Day 0: every source arrived; four score below 0.95 on the fixture's messy rows
    logged = _logged(conn, day0)
    assert [(t, s, r) for t, s, r, _ in logged] == [("DQ_SCORE_LOW", "SENT", "ops@brightmart.local")]
    assert day0_mails == [logged[0][3]]
    assert logged[0][3].startswith(f"Low data-quality score for 2026-11-27 (run {day0}): ")
    body = smtp.messages[0].get_content()
    for line in ("crm_customers: 0.6667", "pos_sales: 0.5000", "returns: 0.5000", "store_master: 0.8333"):
        assert f"  - {line} (" in body
    assert "SALES_DATE_INVALID 2" in body

    # Day 1: no returns file; stores and products are on_change (loaded on Day 0), so not missing
    logged = _logged(conn, day1)
    assert ("FILE_MISSING", "SENT") in [(t, s) for t, s, _, _ in logged]
    assert f"Missing file for 2026-11-28 (run {day1}): returns" in _subjects(smtp)
    assert "RUN_FAILED" not in [t for t, _, _, _ in logged]
    assert len(smtp.messages) == 1 + len(logged)


def test_a_rerun_of_a_date_does_not_report_its_files_missing(calendar_kept, test_db, env, smtp):  # noqa: F811
    """The files of the date were processed by the first run (they are in Archive now, and in file_log)."""
    conn, run_ids = test_db
    _land_fixtures(env / "Landing")
    _run(conn, run_ids, "2026-11-27")
    again = _run(conn, run_ids, "2026-11-27")

    assert _logged(conn, again) == []  # no files this time, nothing missing, nothing new to score


def test_a_source_never_loaded_is_missing_even_if_it_is_not_daily(calendar_kept, test_db, env, smtp):  # noqa: F811
    conn, run_ids = test_db
    _land_fixtures(env / "Landing")
    (env / "Landing" / "store_master" / "2026" / "11" / "27" / "stores_20261127.csv").unlink()

    day0 = _run(conn, run_ids, "2026-11-27")

    assert f"Missing file for 2026-11-27 (run {day0}): store_master" in _subjects(smtp)
    mail = next(m for m in smtp.messages if "Missing file" in m["Subject"])
    assert "store_master: a first full snapshot (none was ever loaded)" in mail.get_content()


def test_a_failed_run_sends_its_failed_steps(calendar_kept, test_db, env, smtp, monkeypatch):  # noqa: F811
    conn, run_ids = test_db
    _land_fixtures(env / "Landing")
    real = transform._out

    def dim_store_breaks(cur, proc, params, outputs):
        if proc == "gold.usp_load_dim_store":
            raise ConnectionError("SQL Server stopped")
        return real(cur, proc, params, outputs)

    monkeypatch.setattr(transform, "_out", dim_store_breaks)
    day0 = _run(conn, run_ids, "2026-11-27", pipeline.EXIT_FAILED)

    assert [t for t, _, _, _ in _logged(conn, day0)] == ["RUN_FAILED", "DQ_SCORE_LOW"]
    mail = smtp.messages[0]
    assert mail["Subject"] == f"[BrightMart pipeline] Run FAILED for 2026-11-27 (run {day0})"
    body = mail.get_content()
    assert "gold dim_store: FAILED - ConnectionError: SQL Server stopped" in body
    assert "gold fact_sales: SKIPPED - waits for gold dim_store (FAILED)" in body
    assert "check reconcile_gold: FAILED" in body
