"""The data-quality score per source per run against the real test database (Task 24, requirement 3.4,
ADR 0017).

"A data-quality score per source per run is stored and shown in the report." audit.usp_score_run scores each
source of a run from its reconciliation: (rows checked - rejected - 0.5 x warned) / rows checked, 0 when the
source's files were all rejected whole; below the threshold (DQ_SCORE_ALERT_THRESHOLD) it alerts.

Run locally: pytest -m e2e tests/e2e/test_dq_score.py
Each case runs in a transaction that is rolled back (fixture `db` in conftest.py); the seed is one pos_sales
file of the run with no rows. The real dataset is scored in tests/e2e/test_row_rules_real_data.py.
"""

from __future__ import annotations

from decimal import Decimal

import pyodbc
import pytest

from tests.e2e.conftest import reconcile_run, score_run
from tests.e2e.test_silver_load import CUSTOMER, SALE, load

pytestmark = pytest.mark.e2e


def scores(cur, run_id: int) -> dict[str, tuple]:
    """audit.v_dq_score of the run: source -> (checked, rejected, warned, files rejected, score, below)."""
    rows = cur.execute(
        "SELECT source_name, rows_checked, rows_rejected, rows_warned, files_rejected, score, "
        "is_below_threshold FROM audit.v_dq_score WHERE run_id = ?",
        run_id,
    ).fetchall()
    return {r.source_name: (*tuple(r)[1:6], bool(r.is_below_threshold)) for r in rows}


def score(cur, run_id: int, threshold: float = 0.95) -> int:
    reconcile_run(cur, run_id)
    return score_run(cur, run_id, threshold)


def test_rejected_rows_count_nothing_and_warned_rows_count_half(db):
    cur, _, run_id = db
    sales = [{**SALE, "order_id": f"SO{n}"} for n in range(2, 5)] + [
        {**SALE, "order_id": "SO9", "quantity": ""}
    ]
    load(db, "pos_sales", sales, "pos_sales")
    customers = [{**CUSTOMER, "customer_id": f"C{n}"} for n in range(3)]
    load(db, "crm_customer", customers + [{**CUSTOMER, "address_city": ""}], "crm_customers")
    assert score(cur, run_id) == 2  # both below 0.95
    assert scores(cur, run_id) == {
        "pos_sales": (4, 1, 0, 0, Decimal("0.7500"), True),  # 3 of 4 rows usable
        "crm_customers": (4, 0, 1, 0, Decimal("0.8750"), True),  # (4 - 0.5) / 4
    }


def test_a_clean_source_scores_1_and_duplicates_removed_do_not_lower_it(db):
    """Stores and products are full snapshots: most rows come again unchanged every time, by design."""
    cur, _, run_id = db
    load(db, "pos_sales", [{**SALE, "order_id": "SO2"}, {**SALE, "order_id": "SO2"}, SALE], "pos_sales")
    assert score(cur, run_id) == 0
    assert scores(cur, run_id)["pos_sales"] == (3, 0, 0, 0, Decimal("1.0000"), False)


def test_the_score_is_rounded_to_4_decimals(db):
    cur, _, run_id = db
    load(db, "pos_sales", [{**SALE, "order_id": "SO2"}, SALE, {**SALE, "quantity": "-1"}], "pos_sales")
    score(cur, run_id)
    assert scores(cur, run_id)["pos_sales"][4] == Decimal("0.6667")  # 2 / 3


def test_a_source_whose_file_was_rejected_whole_scores_0(db):
    """Nothing usable arrived (wrong columns, unreadable): 0, with the rejected file as the reason. A source
    with only a re-sent file skipped has nothing to score."""
    cur, make_file, run_id = db
    rejected, skipped = make_file("returns"), make_file("store_master")
    cur.execute(
        "UPDATE audit.file_log SET status = 'REJECTED', reject_reason = 'Wrong columns: x' WHERE file_id = ?",
        rejected,
    )
    cur.execute(
        "UPDATE audit.file_log SET status = 'SKIPPED_DUPLICATE', duplicate_of_file_id = ? WHERE file_id = ?",
        rejected,
        skipped,
    )
    load(db, "pos_sales", [SALE], "pos_sales")
    assert score(cur, run_id) == 1
    assert scores(cur, run_id) == {
        "returns": (0, 0, 0, 1, Decimal("0.0000"), True),
        "pos_sales": (1, 0, 0, 0, Decimal("1.0000"), False),
    }


def test_the_threshold_is_stored_with_the_score_and_a_score_equal_to_it_passes(db):
    cur, _, run_id = db
    load(db, "pos_sales", [{**SALE, "order_id": "SO2"}, SALE, {**SALE, "quantity": "-1"}, SALE], "pos_sales")
    assert score(cur, run_id, 0.75) == 0  # 3 / 4 = 0.75: not below
    assert score(cur, run_id, 0.8) == 1  # scored again: replaced, not added
    row = cur.execute(
        "SELECT COUNT(*), MAX(threshold) FROM audit.dq_score WHERE run_id = ?", run_id
    ).fetchone()
    assert tuple(row) == (1, Decimal("0.8000"))


@pytest.mark.parametrize("threshold", [1.5, -0.1, None])
def test_a_threshold_outside_0_to_1_is_refused(db, threshold):
    with pytest.raises(pyodbc.Error, match="between 0 and 1"):
        score_run(db[0], db[2], threshold)


def test_an_unknown_run_is_refused(db):
    with pytest.raises(pyodbc.Error, match="does not exist"):
        score_run(db[0], -1)
