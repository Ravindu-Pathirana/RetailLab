"""The wired pipeline (Task 67, brief 1.1 and 5.4): one command takes a day from Landing to gold.

- a run that stopped after bronze leaves its files waiting; the next run loads them into silver first
- a gold step that fails skips only the steps that need it, the checks still run, the run is FAILED;
  the next run finishes the work and every check passes
- the real dataset, replayed with the one command `run-all`, ends with silver and gold equal to the
  numbers proved procedure by procedure in test_row_rules_real_data

Run locally (SQL Server needed, not in CI): pytest -m e2e tests/e2e/test_pipeline_layers.py
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from brightmart import pipeline, transform
from brightmart.cli import main
from brightmart.config import load_settings
from tests.e2e.conftest import copy_dataset, needs_dataset
from tests.e2e.test_one_day import _land_fixtures, calendar_kept  # noqa: F401 (calendar_kept: a fixture)

pytestmark = pytest.mark.e2e


def _new_run(conn, run_ids: list[int]) -> int:
    run_id = conn.cursor().execute("SELECT MAX(run_id) FROM audit.etl_run").fetchone()[0]
    run_ids.append(run_id)  # test_db deletes everything the run wrote, in every layer
    return run_id


def _steps(conn, run_id: int) -> list[tuple]:
    rows = conn.cursor().execute(
        "SELECT step_name, status, error_message FROM audit.step_log "
        "WHERE run_id = ? AND step_name NOT IN ('discover', 'bronze') ORDER BY step_id",
        run_id,
    )
    return [tuple(r) for r in rows.fetchall()]


def _gold_totals(conn) -> tuple:
    return tuple(
        conn.cursor()
        .execute(
            "SELECT (SELECT COUNT(*) FROM gold.fact_sales), (SELECT SUM(net_sales) FROM gold.fact_sales), "
            "(SELECT COUNT(*) FROM gold.fact_returns), (SELECT SUM(returned_value) FROM gold.fact_returns)"
        )
        .fetchone()
    )


def test_files_left_in_bronze_by_a_stopped_run_are_loaded_by_the_next_run(calendar_kept, test_db, env):  # noqa: F811
    conn, run_ids = test_db
    _land_fixtures(env / "Landing")

    # Day 0 stops after bronze (as if the process was killed there): nothing reaches silver
    assert main(["run", "--as-of", "2026-11-27", "--trigger", "TEST", "--bronze-only"]) == 0
    day0 = _new_run(conn, run_ids)
    assert _steps(conn, day0) == []
    assert main(["run", "--as-of", "2026-11-28", "--trigger", "TEST"]) == 0
    day1 = _new_run(conn, run_ids)

    loads = conn.cursor().execute(
        """SELECT f.landing_date, s.step_name FROM audit.step_log AS s
           JOIN audit.file_log AS f ON f.file_id = s.file_id
           WHERE s.run_id = ? AND s.step_name LIKE 'silver %' ORDER BY s.step_id""",
        day1,
    )
    assert [(str(r[0]), r[1]) for r in loads.fetchall()] == [
        ("2026-11-27", "silver store_master"),  # Day 0's files first, in load order ...
        ("2026-11-27", "silver erp_category"),
        ("2026-11-27", "silver erp_product"),
        ("2026-11-27", "silver crm_customer"),
        ("2026-11-27", "silver pos_sales"),
        ("2026-11-27", "silver returns"),
        ("2026-11-28", "silver crm_customer"),  # ... then Day 1's
        ("2026-11-28", "silver pos_sales"),
        ("2026-11-28", "silver returns"),
    ]
    # the same warehouse as two complete days (test_one_day), and every check passes
    assert _gold_totals(conn) == (5, Decimal("57.18"), 2, Decimal("6.65"))
    assert all(status == "SUCCEEDED" for _, status, _ in _steps(conn, day1))
    # but one gold load saw both days: C002's Day 0 version (Silver, no city) is not in the history
    tiers = conn.cursor().execute(
        "SELECT loyalty_tier FROM gold.dim_customer WHERE customer_id = 'C002' ORDER BY version_number"
    )
    assert [r[0] for r in tiers.fetchall()] == ["Gold"]


def test_a_failed_gold_step_skips_what_needs_it_and_the_next_run_finishes(
    calendar_kept,  # noqa: F811
    test_db,
    env,
    monkeypatch,
):
    conn, run_ids = test_db
    _land_fixtures(env / "Landing")
    real = transform._out

    def dim_store_breaks(cur, proc, params, outputs):
        if proc == "gold.usp_load_dim_store":
            raise ConnectionError("SQL Server stopped")
        return real(cur, proc, params, outputs)

    monkeypatch.setattr(transform, "_out", dim_store_breaks)
    assert main(["run", "--as-of", "2026-11-27", "--trigger", "TEST"]) == pipeline.EXIT_FAILED
    day0 = _new_run(conn, run_ids)

    steps = _steps(conn, day0)
    assert [(name, status) for name, status, _ in steps if not name.startswith("silver ")] == [
        ("gold dim_date", "SUCCEEDED"),
        ("gold dim_store", "FAILED"),
        ("gold dim_product", "SUCCEEDED"),  # does not need the stores
        ("gold dim_customer", "SUCCEEDED"),
        ("gold fact_sales", "SKIPPED"),
        ("gold fact_returns", "SKIPPED"),
        ("check reconcile_run", "SUCCEEDED"),  # silver is complete and balanced
        ("check dq_score", "SUCCEEDED"),
        ("check reconcile_gold", "FAILED"),  # and gold is behind silver: that is shown, not hidden
    ]
    errors = {name: error for name, _, error in steps}
    assert errors["gold dim_store"] == "ConnectionError: SQL Server stopped"
    assert errors["gold fact_sales"] == "waits for gold dim_store (FAILED)"
    status, message = (
        conn.cursor().execute("SELECT status, message FROM audit.etl_run WHERE run_id = ?", day0).fetchone()
    )
    assert status == "FAILED" and "FAILED gold dim_store: ConnectionError: SQL Server stopped" in message
    assert _gold_totals(conn) == (0, None, 0, None)

    # SQL Server is back: the next run (no new files) loads what was skipped, and gold equals silver
    monkeypatch.setattr(transform, "_out", real)
    assert main(["run", "--as-of", "2026-11-27", "--trigger", "TEST"]) == pipeline.EXIT_OK
    again = _new_run(conn, run_ids)
    assert all(status == "SUCCEEDED" for _, status, _ in _steps(conn, again))
    assert _gold_totals(conn) == (3, Decimal("22.30"), 1, Decimal("3.15"))  # 6.30 + 12.50 + 3.50; RT001
    stores = conn.cursor().execute("SELECT COUNT(*) FROM gold.dim_store").fetchone()[0]
    assert stores == 3


@needs_dataset
def test_the_real_dataset_from_landing_to_gold_with_one_command(calendar_kept, test_db, env):  # noqa: F811
    conn, run_ids = test_db
    copy_dataset(env)

    code, days = pipeline.run_all(load_settings(), trigger="TEST")
    run_ids += [d.run_id for d in days]

    assert code == pipeline.EXIT_OK and len(days) == 8
    assert all(d.ok and not d.layers.failed for d in days)
    assert [(d.layers.sources_unbalanced, d.layers.gold_checks_failed) for d in days] == [(0, 0)] * 8
    below = [d.layers.sources_below_threshold for d in days]
    cur = conn.cursor()
    silver = cur.execute(
        "SELECT (SELECT COUNT(*) FROM silver.store), (SELECT COUNT(*) FROM silver.product), "
        "(SELECT COUNT(*) FROM silver.customer), (SELECT COUNT(*) FROM silver.sales_line), "
        "(SELECT COUNT(*) FROM silver.return_line)"
    ).fetchone()
    dims = cur.execute(
        "SELECT (SELECT COUNT(*) FROM gold.dim_store), "
        "(SELECT COUNT(*) FROM gold.dim_product), "
        "(SELECT SUM(CAST(is_current AS int)) FROM gold.dim_product), "
        "(SELECT COUNT(*) FROM gold.dim_customer WHERE customer_key <> -1), "
        "(SELECT SUM(CAST(is_current AS int)) FROM gold.dim_customer WHERE customer_key <> -1), "
        "(SELECT COUNT(*) FROM gold.dim_customer WHERE is_inferred = 1)"
    ).fetchone()
    failed_steps = cur.execute(
        f"SELECT COUNT(*) FROM audit.step_log WHERE status IN ('FAILED', 'RUNNING') "
        f"AND run_id IN ({', '.join(map(str, run_ids))})"
    ).fetchone()[0]

    # the numbers test_row_rules_real_data proves procedure by procedure, day by day
    assert tuple(silver) == (13, 147, 2592, 166_865, 3_277)
    assert _gold_totals(conn) == (166_865, Decimal("4980576.86"), 3_277, Decimal("73810.68"))
    assert tuple(dims) == (13, 161, 147, 2_754, 2_592, 0)  # the 5 placeholders of 29 Nov were filled
    assert below == [0, 1, 1, 1, 1, 1, 1, 1]  # returns score below 0.95 on every daily drop: they alert
    assert failed_steps == 0  # SKIPPED only by design: re-sent and rejected files
