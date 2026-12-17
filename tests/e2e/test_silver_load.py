"""The silver load against the real test database (Task 22, requirement 3.1, ADR 0015).

"Exact duplicate rows: one row per business key"; "corrections: the existing row updated, not duplicated;
the version from the latest landing date wins"; late-arriving orders "loaded correctly whenever they arrive"
(brief, data-quality problems). silver.usp_load_table loads one bronze table of one file and counts every
row once: received = rejected + duplicate + outdated + inserted + updated.

Run locally: pytest -m e2e tests/e2e/test_silver_load.py
Each case runs in a transaction that is rolled back (fixture `db` in conftest.py). Silver is seeded with
store STR001, category BEV, product SKU-1, sale line SO1/1 (2 sold, landed 27 Nov) and return RT0 (1 unit).
The real dataset is loaded in tests/e2e/test_row_rules_real_data.py.
"""

from __future__ import annotations

import pyodbc
import pytest

from tests.e2e.conftest import insert_rows, load_table, recheck_late_returns

pytestmark = pytest.mark.e2e

SALE = dict(
    order_id="SO1",
    line_number="1",
    order_date="2026-11-20",
    store_code="STR001",
    customer_id="",
    product_sku="SKU-1",
    quantity="2",
    unit_price="2.00",
    discount_pct="0",
    payment_method="Card",
)
CUSTOMER = dict(
    customer_id="C000001",
    name_first="Ann",
    name_last="Lee",
    contact_email="ann.lee@gmail.com",
    contact_phone="(350) 534-9419",
    address_city="Seattle",
    address_state="WA",
    loyalty_tier="Gold",
    updated_at="2026-11-28T16:07:55",
)
RETURN = dict(
    return_id="RT1", order_id="SO1", line_number="1", return_date="2026-11-28", quantity="1", reason="Damaged"
)


def counts(**found) -> dict[str, int]:
    """The expected counts: every outcome not named is 0, received is their sum (warned rows are loaded)."""
    outcomes = {k: found.get(k, 0) for k in ("rejected", "duplicate", "outdated", "inserted", "updated")}
    return {"received": sum(outcomes.values()), "warned": found.get("warned", 0), **outcomes}


def load(db, bronze: str, rows: list[dict], source: str, landing_date: str = "2026-11-28") -> dict[str, int]:
    """The rows as one new bronze file landed on landing_date, loaded into silver; returns the counts."""
    cur, _, run_id = db
    file_id = insert_rows(db, bronze, rows, source)
    cur.execute("UPDATE audit.file_log SET landing_date = ? WHERE file_id = ?", landing_date, file_id)
    return load_table(cur, file_id, bronze, run_id)


def sale(db, order_id: str = "SO1", line_number: int = 1):
    return (
        db[0]
        .execute(
            "SELECT quantity, payment_method, landing_date, run_id, updated_at FROM silver.sales_line "
            "WHERE order_id = ? AND line_number = ?",
            order_id,
            line_number,
        )
        .fetchone()
    )


# ------------------------------------------------------------------------------------------------------
# Exact duplicates and corrections
# ------------------------------------------------------------------------------------------------------


def test_new_rows_are_inserted_with_their_lineage(db):
    cur, _, run_id = db
    assert load(
        db, "pos_sales", [{**SALE, "order_id": "SO2"}, {**SALE, "order_id": "SO3"}], "pos_sales"
    ) == counts(inserted=2)
    row = cur.execute(
        "SELECT landing_date, source_row_num, run_id, updated_at FROM silver.sales_line "
        "WHERE order_id = 'SO3'"
    ).fetchone()
    assert (str(row.landing_date), row.source_row_num, row.run_id, row.updated_at) == (
        "2026-11-28",
        2,
        run_id,
        None,
    )


def test_an_exact_duplicate_in_one_file_becomes_one_row(db):
    """The data has 1,683 of them in the sales files (SKU-10001 and C000006 twice in their Day-0 files)."""
    rows = [{**SALE, "order_id": "SO2"}, {**SALE, "order_id": "SO2"}]
    assert load(db, "pos_sales", rows, "pos_sales") == counts(inserted=1, duplicate=1)
    assert db[0].execute("SELECT COUNT(*) FROM silver.sales_line WHERE order_id = 'SO2'").fetchone()[0] == 1


def test_copies_that_differ_only_in_spelling_are_still_exact_duplicates(db):
    """Duplicates are compared after cleaning: ' str001 ' and 'STR001' are the same store."""
    rows = [
        {**SALE, "order_id": "SO2"},
        {**SALE, "order_id": " so2 ", "store_code": " str001 ", "payment_method": "CARD"},
    ]
    assert load(db, "pos_sales", rows, "pos_sales") == counts(inserted=1, duplicate=1)


def test_two_versions_of_a_key_in_one_file_the_last_row_wins(db):
    """Not in the data, but possible: the earlier version counts as an update, overwritten by the later
    one."""
    rows = [{**SALE, "order_id": "SO2", "quantity": "1"}, {**SALE, "order_id": "SO2", "quantity": "3"}]
    assert load(db, "pos_sales", rows, "pos_sales") == counts(inserted=1, updated=1)
    assert sale(db, "SO2").quantity == 3


def test_a_correction_from_a_later_landing_date_updates_the_row_in_place(db):
    """SO00074885/1 lands on 30 Nov with quantity 4 and again on 1 Dec with 5: one row, quantity 5."""
    cur, _, run_id = db
    assert load(db, "pos_sales", [{**SALE, "quantity": "5"}], "pos_sales") == counts(updated=1)
    row = sale(db)
    assert (row.quantity, str(row.landing_date), row.run_id) == (5, "2026-11-28", run_id)
    assert row.updated_at is not None
    assert cur.execute("SELECT COUNT(*) FROM silver.sales_line WHERE order_id = 'SO1'").fetchone()[0] == 1


def test_a_re_sent_row_with_no_change_is_a_duplicate_and_silver_is_not_touched(db):
    assert load(db, "pos_sales", [SALE], "pos_sales") == counts(duplicate=1)
    row = sale(db)
    assert (str(row.landing_date), row.updated_at) == ("2026-11-27", None)  # still the seeded row


def test_a_change_of_case_is_a_change(db):
    """The database collation ignores case; the comparison does not ('BrightMart A' -> 'BRIGHTMART A')."""
    store = dict(
        store_code="STR001",
        store_name="BRIGHTMART A",
        city="Austin",
        state="TX",
        region="South",
        open_date="2016-03-11",
    )
    assert load(db, "store_master", [store], "store_master") == counts(updated=1)
    name = db[0].execute("SELECT store_name FROM silver.store WHERE store_code = 'STR001'").fetchone()[0]
    assert name == "BRIGHTMART A"


def test_a_customer_re_sent_with_only_a_new_timestamp_is_a_duplicate(db):
    """updated_at is the CRM's own clock, not customer data (row_hash leaves it out, ADR 0009)."""
    assert load(db, "crm_customer", [CUSTOMER], "crm_customers", "2026-11-28") == counts(inserted=1)
    later = {**CUSTOMER, "updated_at": "2026-11-29T09:00:00"}
    assert load(db, "crm_customer", [later], "crm_customers", "2026-11-29") == counts(duplicate=1)
    moved = {**later, "address_city": "Portland", "address_state": "OR"}
    assert load(db, "crm_customer", [moved], "crm_customers", "2026-11-30") == counts(updated=1)


def test_an_older_landing_date_never_overwrites_a_newer_one(db):
    """The latest landing date wins whatever order the files are processed in: a file of 26 Nov replayed
    after the row of 27 Nov is OUTDATED, and silver keeps the newer version."""
    assert load(db, "pos_sales", [{**SALE, "quantity": "9"}], "pos_sales", "2026-11-26") == counts(outdated=1)
    assert sale(db).quantity == 2
    # the same landing date is not older: a second file of the same day wins (it was processed last)
    assert load(db, "pos_sales", [{**SALE, "quantity": "9"}], "pos_sales", "2026-11-27") == counts(updated=1)
    assert sale(db).quantity == 9


def test_a_rejected_correction_leaves_the_loaded_row_as_it_is(db):
    """SO00074886/2 is re-sent on 1 Dec with an empty quantity: rejected, so the 30 Nov version stays."""
    assert load(db, "pos_sales", [{**SALE, "quantity": ""}], "pos_sales") == counts(rejected=1)
    assert sale(db).quantity == 2


def test_warned_rows_are_loaded_and_counted_as_loaded(db):
    no_city = {**CUSTOMER, "address_city": None}
    assert load(db, "crm_customer", [no_city], "crm_customers") == counts(inserted=1, warned=1)


def test_loading_the_same_file_again_changes_nothing(db):
    """Reprocessing (2.5): the second load finds every row already there."""
    cur, _, run_id = db
    rows = [{**SALE, "order_id": "SO2"}, {**SALE, "order_id": "SO2"}, {**SALE, "quantity": "-1"}]
    file_id = insert_rows(db, "pos_sales", rows, "pos_sales")
    assert load_table(cur, file_id, "pos_sales", run_id) == counts(inserted=1, duplicate=1, rejected=1)
    before = cur.execute("SELECT COUNT(*), MAX(updated_at) FROM silver.sales_line").fetchone()
    assert load_table(cur, file_id, "pos_sales", run_id) == counts(duplicate=2, rejected=1)
    assert tuple(cur.execute("SELECT COUNT(*), MAX(updated_at) FROM silver.sales_line").fetchone()) == tuple(
        before
    )
    errors = cur.execute("SELECT COUNT(*) FROM audit.dq_error WHERE file_id = ?", file_id).fetchone()[0]
    assert errors == 1  # logged once, not twice


def test_the_categories_of_a_products_file_load_before_its_products(db):
    """Both sheets of one ERP file: the category is in silver when the product is checked for orphans."""
    cur, _, run_id = db
    file_id = insert_rows(
        db,
        "erp_category",
        [dict(category_code="snk", category_name="Snacks", department="Food")],
        "erp_products",
    )
    insert_rows(
        db,
        "erp_product",
        [
            dict(
                sku="sku-2",
                product_name="Chips",
                category_code=" SNK ",
                unit_cost="1.00",
                list_price="$2.50",
                is_active="Y",
            )
        ],
        "erp_products",
        file_id,
    )
    assert load_table(cur, file_id, "erp_category", run_id) == counts(inserted=1)
    assert load_table(cur, file_id, "erp_product", run_id) == counts(inserted=1)
    product = cur.execute(
        "SELECT category_code, list_price, is_active FROM silver.product WHERE sku = 'SKU-2'"
    )
    assert tuple(product.fetchone()) == ("SNK", 2.5, True)


@pytest.mark.parametrize(
    "table, file_status, message",
    [("pos_salez", "LOADED", "bronze table"), ("pos_sales", "STARTED", "LOADED file")],
)
def test_a_wrong_table_or_a_file_that_is_not_loaded_is_refused(db, table, file_status, message):
    cur, make_file, run_id = db
    file_id = make_file("pos_sales")
    cur.execute("UPDATE audit.file_log SET status = ? WHERE file_id = ?", file_status, file_id)
    with pytest.raises(pyodbc.Error, match=message):
        load_table(cur, file_id, table, run_id)


# ------------------------------------------------------------------------------------------------------
# Late-arriving orders: a return that lands before its sale
# ------------------------------------------------------------------------------------------------------


def _late_return_setup(db):
    """A returns file: RT1 (1 unit of SO1/1, fits) and RT2 (SO2/1, whose sale has not landed yet)."""
    cur, _, run_id = db
    file_id = insert_rows(
        db, "returns", [RETURN, {**RETURN, "return_id": "RT2", "order_id": "SO2"}], "returns"
    )
    assert load_table(cur, file_id, "returns", run_id) == counts(inserted=1, rejected=1)
    return file_id


def test_a_return_that_lands_before_its_sale_is_loaded_once_the_sale_arrives(db):
    """SO00074844 / SO00074942 in the data: 3 returns land on 30 Nov and 1 Dec, their sales on 2 and 3 Dec."""
    cur, _, run_id = db
    file_id = _late_return_setup(db)
    assert recheck_late_returns(cur, run_id) == 0  # the sale is still missing: nothing to do

    assert load(db, "pos_sales", [{**SALE, "order_id": "SO2"}], "pos_sales", "2026-11-30") == counts(
        inserted=1
    )
    assert recheck_late_returns(cur, run_id) == 1
    assert cur.execute("SELECT COUNT(*) FROM silver.return_line WHERE return_id = 'RT2'").fetchone()[0] == 1
    rejects = cur.execute(
        "SELECT COUNT(*) FROM audit.dq_error WHERE file_id = ? AND severity = 'REJECT'", file_id
    ).fetchone()[0]
    assert rejects == 0
    assert recheck_late_returns(cur, run_id) == 0  # done once


def test_the_recheck_looks_only_at_the_waiting_returns(db):
    """RT1 is loaded; a later return of the same line fills it up (RT0 1 + RT1 1 + RT9 ... of 2 sold). The
    recheck of RT2 must not check RT1 again, or RT1 would be counted against a return that came after it."""
    cur, _, run_id = db
    file_id = _late_return_setup(db)
    cur.execute("UPDATE silver.sales_line SET quantity = 3 WHERE order_id = 'SO1'")
    assert load(db, "returns", [{**RETURN, "return_id": "RT9"}], "returns", "2026-11-29") == counts(
        inserted=1
    )
    cur.execute("UPDATE silver.sales_line SET quantity = 2 WHERE order_id = 'SO1'")  # a correction lowered it

    assert load(db, "pos_sales", [{**SALE, "order_id": "SO2"}], "pos_sales", "2026-11-30") == counts(
        inserted=1
    )
    assert recheck_late_returns(cur, run_id) == 1
    rt1 = cur.execute(
        "SELECT COUNT(*) FROM audit.dq_error WHERE file_id = ? AND source_row_num = 1", file_id
    ).fetchone()[0]
    assert rt1 == 0  # RT1 keeps its clean record and stays in silver
    assert cur.execute("SELECT COUNT(*) FROM silver.return_line WHERE return_id = 'RT1'").fetchone()[0] == 1


def test_a_late_return_that_now_breaks_another_rule_stays_rejected(db):
    """The sale arrives, but with 1 unit sold and RT2 asking for 2: rejected again, for its quantity."""
    cur, _, run_id = db
    file_id = insert_rows(
        db, "returns", [{**RETURN, "return_id": "RT2", "order_id": "SO2", "quantity": "2"}], "returns"
    )
    load_table(cur, file_id, "returns", run_id)
    load(db, "pos_sales", [{**SALE, "order_id": "SO2", "quantity": "1"}], "pos_sales", "2026-11-30")
    assert recheck_late_returns(cur, run_id) == 0
    rules = {
        r.rule_code for r in cur.execute("SELECT rule_code FROM audit.dq_error WHERE file_id = ?", file_id)
    }
    assert rules == {"RETURN_QTY_EXCEEDS_SOLD"}
