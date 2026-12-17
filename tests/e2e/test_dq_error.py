"""Rejected and warned rows logged to audit.dq_error (Task 21, requirement 3.2, ADR 0014).

"Each rejected row is stored with the rule it broke, the column, the bad value, and its source file."
silver.usp_log_row_rules writes the findings of one bronze table of one file; audit.v_dq_error shows them
with the rule's description and the file name.

Run locally: pytest -m e2e tests/e2e/test_dq_error.py
Each case runs in a transaction that is rolled back (fixture `db` in conftest.py). The real dataset is
logged in tests/e2e/test_row_rules_real_data.py.
"""

from __future__ import annotations

import pyodbc
import pytest

from tests.e2e.conftest import insert_rows, log_row_rules

pytestmark = pytest.mark.e2e

SALE = dict(
    order_id="SO9",
    line_number="1",
    order_date="2026-11-28",
    store_code="STR001",
    customer_id="",
    product_sku="SKU-1",
    quantity="1",
    unit_price="1.00",
    discount_pct="",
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
COLUMNS = "run_id, file_id, table_name, source_row_num, rule_code, column_name, bad_value, severity"


def _logged(cur, file_id: int, table: str | None = None) -> set[tuple]:
    sql = f"SELECT {COLUMNS} FROM audit.dq_error WHERE file_id = ?"
    params = [file_id]
    if table:
        sql += " AND table_name = ?"
        params.append(table)
    return {tuple(r) for r in cur.execute(sql, *params)}


def test_every_rule_a_row_breaks_is_stored_with_column_bad_value_and_file(db):
    cur, _, run_id = db
    file_id = insert_rows(
        db,
        "pos_sales",
        [
            SALE,  # clean: nothing logged
            {**SALE, "order_id": "SO10", "quantity": "", "store_code": "STR099"},  # two rules
            {**SALE, "order_id": "SO11", "unit_price": " $abc "},  # the raw value, spaces and all
        ],
        "pos_sales",
    )
    assert log_row_rules(cur, file_id, "pos_sales", run_id) == (2, 0)  # rows, not rules
    assert _logged(cur, file_id) == {
        (run_id, file_id, "pos_sales", 2, "SALES_QTY_MISSING", "quantity", "", "REJECT"),
        (run_id, file_id, "pos_sales", 2, "SALES_STORE_ORPHAN", "store_code", "STR099", "REJECT"),
        (run_id, file_id, "pos_sales", 3, "SALES_PRICE_INVALID", "unit_price", " $abc ", "REJECT"),
    }


def test_warnings_are_logged_with_their_severity_and_counted_apart(db):
    cur, _, run_id = db
    file_id = insert_rows(
        db,
        "crm_customer",
        [
            {**CUSTOMER, "address_city": None},  # loads, flagged
            {
                **CUSTOMER,
                "customer_id": "C000002",
                "address_city": None,
                "loyalty_tier": "Diamond",
            },  # rejected
        ],
        "crm_customers",
    )
    assert log_row_rules(cur, file_id, "crm_customer", run_id) == (1, 1)
    assert {(r[3], r[4], r[7]) for r in _logged(cur, file_id)} == {
        (1, "CUSTOMER_CITY_MISSING", "WARN"),
        (2, "CUSTOMER_TIER_UNKNOWN", "REJECT"),  # a rejected row is not warned (ADR 0013)
    }


def test_a_missing_value_is_logged_as_null(db):
    cur, _, run_id = db
    file_id = insert_rows(db, "crm_customer", [{**CUSTOMER, "updated_at": None}], "crm_customers")
    log_row_rules(cur, file_id, "crm_customer", run_id)
    assert {(r[4], r[6]) for r in _logged(cur, file_id)} == {("CUSTOMER_UPDATED_AT_MISSING", None)}


def test_logging_again_replaces_the_findings_and_keeps_the_latest_run(db):
    """A reprocessed file is never logged twice: the findings of the file and table are replaced."""
    cur, _, run_id = db
    file_id = insert_rows(db, "pos_sales", [{**SALE, "quantity": "-1"}], "pos_sales")
    log_row_rules(cur, file_id, "pos_sales", run_id)
    later_run = cur.execute(
        "INSERT audit.etl_run (as_of_date, trigger_type, status) OUTPUT inserted.run_id "
        "VALUES ('2026-11-29', 'TEST', 'RUNNING')"
    ).fetchone()[0]
    assert log_row_rules(cur, file_id, "pos_sales", later_run) == (1, 0)
    assert {(r[0], r[4]) for r in _logged(cur, file_id)} == {(later_run, "SALES_QTY_NOT_POSITIVE")}


def test_a_row_that_now_passes_disappears_when_logged_again(db):
    """The findings say what is wrong now: a sale whose product arrived since is no longer an orphan."""
    cur, _, run_id = db
    file_id = insert_rows(db, "pos_sales", [{**SALE, "product_sku": "SKU-2"}], "pos_sales")
    assert log_row_rules(cur, file_id, "pos_sales", run_id) == (1, 0)
    seed = cur.execute("SELECT file_id FROM silver.product WHERE sku = 'SKU-1'").fetchone()[0]
    cur.execute(
        "INSERT silver.product (sku, product_name, category_code, unit_cost, list_price, is_active, "
        "landing_date, file_id, source_row_num, run_id) "
        "VALUES ('SKU-2', 'Chips', 'BEV', 1.00, 2.00, 1, '2026-11-29', ?, 2, ?)",
        seed,
        run_id,
    )
    assert log_row_rules(cur, file_id, "pos_sales", run_id) == (0, 0)
    assert _logged(cur, file_id) == set()


def test_the_two_sheets_of_one_erp_file_are_logged_apart(db):
    """Row 1 of the Categories sheet and row 1 of the Products sheet are different rows of the same file."""
    cur, make_file, run_id = db
    file_id = make_file("erp_products")
    insert_rows(
        db, "erp_category", [dict(category_code="SNK", category_name="", department="Food")], "", file_id
    )
    insert_rows(
        db,
        "erp_product",
        [
            dict(
                sku="SKU-2",
                product_name="Chips",
                category_code="XXX",
                unit_cost="1.00",
                list_price="2.00",
                is_active="Y",
            )
        ],
        "",
        file_id,
    )
    log_row_rules(cur, file_id, "erp_category", run_id)
    log_row_rules(cur, file_id, "erp_product", run_id)
    log_row_rules(cur, file_id, "erp_category", run_id)  # logging one sheet again leaves the other alone
    assert {(r[2], r[3], r[4]) for r in _logged(cur, file_id)} == {
        ("erp_category", 1, "CATEGORY_NAME_MISSING"),
        ("erp_product", 1, "PRODUCT_CATEGORY_ORPHAN"),
    }


def test_the_view_shows_the_rule_description_and_the_source_file(db):
    cur, _, run_id = db
    file_id = insert_rows(db, "pos_sales", [{**SALE, "quantity": "", "store_code": "STR099"}], "pos_sales")
    log_row_rules(cur, file_id, "pos_sales", run_id)
    rows = cur.execute(
        "SELECT source_name, file_name, landing_date, rule_code, rule_description, is_first_rule_of_row "
        "FROM audit.v_dq_error WHERE file_id = ? ORDER BY rule_code",
        file_id,
    ).fetchall()
    assert [(r.source_name, r.file_name, str(r.landing_date), r.rule_code) for r in rows] == [
        ("pos_sales", "f", "2026-11-28", "SALES_QTY_MISSING"),
        ("pos_sales", "f", "2026-11-28", "SALES_STORE_ORPHAN"),
    ]
    assert [r.rule_description for r in rows] == ["Quantity is empty", "Store code is not a known store"]
    assert sum(r.is_first_rule_of_row for r in rows) == 1  # one row, two rules


def test_only_described_rules_can_be_logged(db):
    cur, _, run_id = db
    file_id = insert_rows(db, "pos_sales", [SALE], "pos_sales")
    with pytest.raises(pyodbc.IntegrityError, match="FK_audit_dq_error_rule"):
        cur.execute(
            f"INSERT audit.dq_error ({COLUMNS}) "
            "VALUES (?, ?, 'pos_sales', 1, 'NO_SUCH_RULE', 'x', 'x', 'REJECT')",
            run_id,
            file_id,
        )


@pytest.mark.parametrize(
    "table, status, message",
    [
        ("silver_sales", "LOADED", "must be a bronze table"),
        ("crm_extract", "LOADED", "must be a bronze table"),  # the CRM header row is not a data row
        ("pos_sales", "REJECTED", "must be a LOADED file"),
    ],
)
def test_wrong_arguments_are_refused(db, table, status, message):
    cur, make_file, run_id = db
    file_id = make_file("pos_sales")
    cur.execute(
        "UPDATE audit.file_log SET status = ?, reject_reason = 'x' WHERE file_id = ?", status, file_id
    )
    with pytest.raises(pyodbc.Error, match=message):
        log_row_rules(cur, file_id, table, run_id)
