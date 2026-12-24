"""Reconciliation per source per run against the real test database (Task 23, requirement 3.3, ADR 0016).

"For every source: rows received = rows rejected + duplicates removed + new rows loaded + updates applied.
An update is a row whose business key is already loaded, such as a corrected order line. Rows loaded with a
warning count as loaded." audit.usp_reconcile_run counts the rows received in bronze and explains them with
the silver load's own counts (audit.silver_load).

Run locally: pytest -m e2e tests/e2e/test_reconciliation.py
Each case runs in a transaction that is rolled back (fixture `db` in conftest.py). Silver is seeded with
store STR001, category BEV, product SKU-1, sale line SO1/1 (2 sold, landed 27 Nov) and return RT0; the seed
is one pos_sales file of the run with no bronze rows. The real dataset is reconciled in
tests/e2e/test_row_rules_real_data.py.
"""

from __future__ import annotations

import pyodbc
import pytest

from tests.e2e.conftest import insert_rows, load_table, recheck_late_returns, reconcile_run
from tests.e2e.test_silver_load import CUSTOMER, RETURN, SALE, load

pytestmark = pytest.mark.e2e

COLUMNS = [
    "files_loaded",
    "files_rejected",
    "files_skipped",
    "rows_received",
    "rows_rejected",
    "rows_duplicate",
    "rows_outdated",
    "duplicates_removed",
    "rows_inserted",
    "rows_updated",
    "rows_warned",
    "rows_late_loaded",
    "rows_waiting",
    "rows_unexplained",
    "is_balanced",
]


def reconciliation(cur, run_id: int) -> dict[str, dict[str, int]]:
    """audit.reconciliation of the run: source -> column -> value."""
    rows = cur.execute(
        f"SELECT source_name, {', '.join(COLUMNS)} FROM audit.reconciliation WHERE run_id = ?", run_id
    ).fetchall()
    return {r.source_name: {c: int(getattr(r, c)) for c in COLUMNS} for r in rows}


def expected(files_loaded: int = 1, **found) -> dict[str, int]:
    """The expected row: every count not named is 0; received is the sum of the outcomes, and balanced."""
    row = {c: found.get(c, 0) for c in COLUMNS}
    row["files_loaded"] = files_loaded
    outcomes = ("rows_rejected", "rows_duplicate", "rows_outdated", "rows_inserted", "rows_updated")
    row["rows_received"] = found.get("rows_received", sum(row[c] for c in outcomes))
    row["duplicates_removed"] = row["rows_duplicate"] + row["rows_outdated"]
    row["rows_unexplained"] = row["rows_received"] - sum(row[c] for c in outcomes) - row["rows_waiting"]
    row["is_balanced"] = int(row["rows_unexplained"] == 0)
    return row


def test_every_row_received_is_explained(db):
    """A correction, a new row, its exact copy and a row with no quantity: 4 = 1 + 1 + 1 + 1."""
    cur, _, run_id = db
    rows = [{**SALE, "quantity": "3"}, {**SALE, "order_id": "SO2"}, {**SALE, "order_id": "SO2"}]
    rows.append({**SALE, "order_id": "SO3", "quantity": ""})
    load(db, "pos_sales", rows, "pos_sales")
    assert reconcile_run(cur, run_id) == 0
    # the seed file is a second pos_sales file of the run, with no rows
    assert reconciliation(cur, run_id) == {
        "pos_sales": expected(2, rows_rejected=1, rows_duplicate=1, rows_inserted=1, rows_updated=1)
    }


def test_an_outdated_row_is_a_duplicate_removed(db):
    """A file of 26 Nov replayed after the 27 Nov version is in silver: removed, not loaded."""
    cur, _, run_id = db
    load(db, "pos_sales", [{**SALE, "quantity": "9"}], "pos_sales", "2026-11-26")
    reconcile_run(cur, run_id)
    row = reconciliation(cur, run_id)["pos_sales"]
    assert row == expected(2, rows_outdated=1)
    assert row["duplicates_removed"] == 1


def test_rows_loaded_with_a_warning_count_as_loaded(db):
    """A customer with no city is loaded and warned: it is one of the new rows, not a rejected one."""
    cur, _, run_id = db
    load(
        db,
        "crm_customer",
        [{**CUSTOMER, "address_city": None}, {**CUSTOMER, "customer_id": "C2"}],
        "crm_customers",
    )
    reconcile_run(cur, run_id)
    assert reconciliation(cur, run_id)["crm_customers"] == expected(rows_inserted=2, rows_warned=1)


def test_a_source_with_two_sheets_adds_them_up(db):
    """erp_products: the Categories and the Products sheet of one file, the CRM header is not a row."""
    cur, _, run_id = db
    category = dict(category_code="SNK", category_name="Snacks", department="Food")
    product = dict(
        sku="SKU-2", product_name="Chips", category_code="SNK", unit_cost="1", list_price="2", is_active="Y"
    )
    file_id = insert_rows(db, "erp_category", [category], "erp_products")
    insert_rows(
        db,
        "erp_product",
        [product, {**product, "sku": "SKU-3", "category_code": "XXX"}],
        "erp_products",
        file_id,
    )
    load_table(cur, file_id, "erp_category", run_id)
    load_table(cur, file_id, "erp_product", run_id)
    reconcile_run(cur, run_id)
    assert reconciliation(cur, run_id)["erp_products"] == expected(rows_inserted=2, rows_rejected=1)


def test_a_file_that_reached_bronze_but_not_silver_is_waiting(db):
    """Its silver load was skipped (a step it needs failed) or failed itself: the rows are received and
    wait in bronze for the next run (failure containment, Task 38, ADR 0033). Counted, not unexplained."""
    cur, _, run_id = db
    insert_rows(db, "returns", [RETURN, {**RETURN, "return_id": "RT2"}], "returns")
    assert reconcile_run(cur, run_id) == 0
    row = reconciliation(cur, run_id)["returns"]
    found = (row["rows_received"], row["rows_waiting"], row["rows_unexplained"], row["is_balanced"])
    assert found == (2, 2, 0, 1)


def test_rows_that_differ_from_their_silver_load_are_unexplained(db):
    """The silver load's own counts no longer match bronze (a row deleted after the load): not balanced."""
    cur, _, run_id = db
    file_id = insert_rows(db, "returns", [RETURN, {**RETURN, "return_id": "RT2"}], "returns")
    load_table(cur, file_id, "returns", run_id)
    cur.execute("DELETE bronze.[returns] WHERE file_id = ? AND source_row_num = 2", file_id)
    assert reconcile_run(cur, run_id) == 1
    row = reconciliation(cur, run_id)["returns"]
    found = (row["rows_received"], row["rows_waiting"], row["rows_unexplained"], row["is_balanced"])
    assert found == (1, 0, -1, 0)


def test_whole_files_rejected_or_skipped_are_counted_as_files_not_rows(db):
    """They never reach bronze (wrong columns, or the same bytes sent again), so they add no rows."""
    cur, make_file, run_id = db
    rejected, skipped = make_file("returns"), make_file("returns")
    cur.execute(
        "UPDATE audit.file_log SET status = 'REJECTED', reject_reason = 'Wrong columns: x' WHERE file_id = ?",
        rejected,
    )
    cur.execute(
        "UPDATE audit.file_log SET status = 'SKIPPED_DUPLICATE', duplicate_of_file_id = ? WHERE file_id = ?",
        rejected,
        skipped,
    )
    assert reconcile_run(cur, run_id) == 0
    assert reconciliation(cur, run_id)["returns"] == expected(0, files_rejected=1, files_skipped=1)


def test_a_file_loaded_twice_in_one_run_is_counted_once(db):
    """Reprocessing (2.5): the second load replaces the first one's counts; rows are not received twice."""
    cur, _, run_id = db
    file_id = insert_rows(
        db, "pos_sales", [{**SALE, "order_id": "SO2"}, {**SALE, "quantity": "-1"}], "pos_sales"
    )
    load_table(cur, file_id, "pos_sales", run_id)
    reconcile_run(cur, run_id)
    assert reconciliation(cur, run_id)["pos_sales"] == expected(2, rows_inserted=1, rows_rejected=1)
    load_table(cur, file_id, "pos_sales", run_id)
    assert reconcile_run(cur, run_id) == 0  # the run's rows are replaced, not added
    assert reconciliation(cur, run_id)["pos_sales"] == expected(2, rows_duplicate=1, rows_rejected=1)


def test_a_late_return_counts_in_the_run_that_loads_it_but_outside_the_balance(db):
    """Received and rejected (no sale yet) by one run, loaded by the next one once its sale arrives."""
    cur, _, run_id = db
    returns = insert_rows(db, "returns", [{**RETURN, "return_id": "RT2", "order_id": "SO2"}], "returns")
    load_table(cur, returns, "returns", run_id)
    reconcile_run(cur, run_id)

    next_run = cur.execute(
        "INSERT audit.etl_run (as_of_date, trigger_type, status) OUTPUT inserted.run_id "
        "VALUES ('2026-11-29', 'TEST', 'RUNNING')"
    ).fetchone()[0]
    sales = insert_rows(db, "pos_sales", [{**SALE, "order_id": "SO2"}], "pos_sales")
    cur.execute(
        "UPDATE audit.file_log SET run_id = ?, landing_date = '2026-11-29' WHERE file_id = ?", next_run, sales
    )
    load_table(cur, sales, "pos_sales", next_run)
    assert recheck_late_returns(cur, next_run) == 1
    assert reconcile_run(cur, next_run) == 0
    assert reconciliation(cur, next_run) == {
        "pos_sales": expected(rows_inserted=1),
        "returns": expected(0, rows_late_loaded=1),  # no file and no row received in this run
    }
    # the first run keeps what it saw, even when reconciled again
    reconcile_run(cur, run_id)
    assert reconciliation(cur, run_id)["returns"] == expected(rows_rejected=1)


def test_an_unknown_run_is_refused(db):
    with pytest.raises(pyodbc.Error, match="does not exist"):
        reconcile_run(db[0], -1)
