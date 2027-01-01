"""The runbook's queries run, and the one procedure no other test covers works: a file that can never load.

Rerun, reprocess, rebuild, crash and missing files: test_daily_replay, test_recovery, test_crash_recovery and
test_alerts. Run locally (SQL Server needed, not in CI): pytest -m e2e tests/e2e/test_runbook.py
"""

from __future__ import annotations

import pytest

from brightmart import pipeline
from brightmart.cli import main
from tests.e2e.test_one_day import _land_fixtures, calendar_kept  # noqa: F401 (calendar_kept: a fixture)
from tests.e2e.test_pipeline_layers import _new_run
from tests.unit.test_runbook import blocks

pytestmark = pytest.mark.e2e

# the others are about the job (msdb) or about the two databases of a replay
QUERIES = [q for q in blocks("sql") if "msdb" not in q and "RetailDW" not in q]


@pytest.mark.parametrize("query", QUERIES, ids=range(len(QUERIES)))
def test_every_query_runs(db, query):
    cur, _, _ = db
    assert cur.execute(query).description


def test_there_are_queries_to_run():
    assert len(QUERIES) >= 8


def test_a_file_that_can_never_load_is_taken_out_and_replaced_later(calendar_kept, test_db, env, tmp_path):  # noqa: F811
    conn, run_ids = test_db
    _land_fixtures(env / "Landing")
    sales = env / "Landing" / "pos_sales" / "2026" / "11" / "28" / "sales_20261128.csv"
    good = sales.read_bytes()
    lines = good.split(b"\n")
    lines[1] = b"X" * 300 + lines[1]  # the order number: longer than the bronze column
    sales.write_bytes(b"\n".join(lines))
    command = ["run", "--as-of", "2026-11-29", "--catch-up", "--trigger", "TEST"]

    def days() -> list[tuple[str, str]]:
        """(date, status) of the runs the command made."""
        found = conn.cursor().execute(
            "SELECT run_id, as_of_date, status FROM audit.etl_run WHERE run_id > ? ORDER BY run_id",
            max(run_ids, default=0),
        )
        rows = found.fetchall()
        conn.commit()
        run_ids.extend(r.run_id for r in rows)
        return [(str(r.as_of_date), r.status) for r in rows]

    assert main(["run", "--as-of", "2026-11-27", "--trigger", "TEST"]) == pipeline.EXIT_OK
    _new_run(conn, run_ids)

    assert main(command) == pipeline.EXIT_FAILED
    assert days() == [("2026-11-28", "FAILED")]  # 29 Nov waits for it
    assert main(command) == pipeline.EXIT_FAILED  # and it fails again every time
    assert days() == [("2026-11-28", "FAILED")]

    sales.rename(tmp_path / "hold.csv")
    assert main(command) == pipeline.EXIT_OK
    assert days() == [("2026-11-28", "SUCCEEDED"), ("2026-11-29", "SUCCEEDED")]
    status = "SELECT status FROM gold.vw_expected_file WHERE business_date = '2026-11-28' AND source_name = ?"
    assert conn.cursor().execute(status, "pos_sales").fetchone()[0] == "NOT_LOADED"
    alerts = "SELECT COUNT(*) FROM audit.alert_log WHERE alert_type = 'FILE_MISSING' AND as_of_date = ?"
    assert conn.cursor().execute(alerts, "2026-11-28").fetchone()[0] == 0  # the page warns: no reminder

    sales.parent.mkdir(parents=True, exist_ok=True)
    sales.write_bytes(good)
    assert main(command) == pipeline.EXIT_OK
    assert days() == [("2026-11-28", "SUCCEEDED"), ("2026-11-29", "SUCCEEDED")]
    lines, net = conn.cursor().execute("SELECT COUNT(*), SUM(net_sales) FROM gold.fact_sales").fetchone()
    assert (lines, str(net)) == (5, "57.18")  # as in test_one_day: nothing lost, nothing twice
