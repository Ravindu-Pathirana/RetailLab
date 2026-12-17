"""Reject rules against the real test database (Task 19, requirement 3.1, ADR 0012).

"Rows without quantity or price rejected", "-1 quantity: impossible values rejected", "a sale for a product
or store that doesn't exist; a product with an unknown category; a return for an order that never existed or
for more than was sold: row rejected" (brief, data-quality problems). Cases come from Docs/data_profile.md.

Run locally: pytest -m e2e tests/e2e/test_reject_rules.py
Each hand-made case runs in a transaction that is rolled back. The last test replays the real dataset into
RetailDW_Test and applies the rules day by day in load order (about 30 s); it is skipped without a dataset.
"""

from __future__ import annotations

import collections
import time

import pytest

from brightmart import pipeline
from brightmart.config import load_settings
from tests.e2e.conftest import copy_dataset, needs_dataset

pytestmark = pytest.mark.e2e

# Silver load order within one business date (ADR 0012): what a row is checked against must load first.
SOURCE_ORDER = ["store_master", "erp_products", "crm_customers", "pos_sales", "returns"]
# source -> [(bronze table = clean view suffix, silver table, business key, silver columns from the view)]
LOADS = {
    "store_master": [
        (
            "store_master",
            "store",
            ["store_code"],
            ["store_code", "store_name", "city", "state", "region", "open_date"],
        )
    ],
    "erp_products": [  # the Categories sheet before the Products sheet of the same file
        ("erp_category", "category", ["category_code"], ["category_code", "category_name", "department"]),
        (
            "erp_product",
            "product",
            ["sku"],
            ["sku", "product_name", "category_code", "unit_cost", "list_price", "is_active"],
        ),
    ],
    "crm_customers": [
        (
            "crm_customer",
            "customer",
            ["customer_id"],
            [
                "customer_id",
                "first_name",
                "last_name",
                "email",
                "phone",
                "city",
                "state",
                "loyalty_tier",
                "updated_at_source",
            ],
        )
    ],
    "pos_sales": [
        (
            "pos_sales",
            "sales_line",
            ["order_id", "line_number"],
            [
                "order_id",
                "line_number",
                "order_date",
                "store_code",
                "customer_id",
                "product_sku",
                "quantity",
                "unit_price",
                "discount_pct",
                "payment_method",
            ],
        )
    ],
    "returns": [
        (
            "returns",
            "return_line",
            ["return_id"],
            ["return_id", "order_id", "line_number", "return_date", "quantity", "reason"],
        )
    ],
}


def load_valid_rows(cur, file_id: int, bronze: str, silver: str, key: list[str], columns: list[str]) -> None:
    """A stand-in for the silver load procedures (Task 22), so orphans can be checked on real data: the
    rows of one file with no reject go into silver, the last row per key wins, an existing key is replaced."""
    lineage = ["landing_date", "file_id", "source_row_num", "run_id"]
    file_id = int(
        file_id
    )  # inlined, not a parameter: a parameterized SELECT INTO #temp drops the table at once
    cur.execute(
        f"SELECT v.* INTO #valid FROM (SELECT c.*, ROW_NUMBER() OVER (PARTITION BY {', '.join(key)} "
        f"ORDER BY c.source_row_num DESC) AS rn FROM silver.v_clean_{bronze} AS c "
        f"WHERE c.file_id = {file_id} "
        f"AND NOT EXISTS (SELECT 1 FROM silver.fn_reject_{bronze}({file_id}) AS r "
        f"WHERE r.source_row_num = c.source_row_num)) AS v WHERE v.rn = 1"
    )
    on = " AND ".join(f"t.{k} = v.{k}" for k in key)
    cur.execute(f"DELETE t FROM silver.{silver} AS t JOIN #valid AS v ON {on}")
    cols = ", ".join(columns + lineage)
    cur.execute(f"INSERT silver.{silver} ({cols}) SELECT {cols} FROM #valid")
    cur.execute("DROP TABLE #valid")


def load_day_by_day(cur, run_ids: list[int]) -> tuple[collections.Counter, dict]:
    """Every loaded file of the runs, by landing date and in SOURCE_ORDER: count its rejects, load the rest.
    Returns (rejects per rule, seconds per reject function call)."""
    files = cur.execute(
        f"SELECT file_id, source_name, landing_date FROM audit.file_log "
        f"WHERE status = 'LOADED' AND run_id IN ({', '.join(str(int(r)) for r in run_ids)})"
    ).fetchall()
    files.sort(key=lambda f: (f.landing_date, SOURCE_ORDER.index(f.source_name), f.file_id))
    counts: collections.Counter = collections.Counter()
    timings = {}
    for f in files:
        for bronze, silver, key, columns in LOADS[f.source_name]:
            started = time.perf_counter()
            rejects = cur.execute(f"SELECT rule_code FROM silver.fn_reject_{bronze}(?)", f.file_id).fetchall()
            timings[f"{bronze} {f.landing_date}"] = round(time.perf_counter() - started, 2)
            counts.update(r.rule_code for r in rejects)
            load_valid_rows(cur, f.file_id, bronze, silver, key, columns)
    return counts, timings


# ------------------------------------------------------------------------------------------------------
# Hand-made rows: each case is one bronze row; the rules it breaks must be exactly the expected set.
# ------------------------------------------------------------------------------------------------------


@pytest.fixture
def db(env):
    """(cursor, make_file) inside one transaction that is always rolled back. Silver already holds store
    STR001, category BEV, product SKU-1, sale line SO1/1 with quantity 2 and return RT0 of 1 unit of it."""
    from brightmart.db import connect

    settings = load_settings()
    conn = connect(settings, settings.test_sql_database)
    cur = conn.cursor()
    try:
        run_id = cur.execute(
            "INSERT audit.etl_run (as_of_date, trigger_type, status) OUTPUT inserted.run_id "
            "VALUES ('2026-11-28', 'TEST', 'RUNNING')"
        ).fetchone()[0]

        def make_file(source: str = "pos_sales") -> int:
            return cur.execute(
                # file_hash must be unique: only one LOADED file per content hash
                "INSERT audit.file_log (run_id, source_name, file_name, relative_path, landing_date, "
                "file_hash, file_size_bytes, status) OUTPUT inserted.file_id "
                "VALUES (?, ?, 'f', 'x', '2026-11-28', "
                "LOWER(REPLACE(CONCAT(NEWID(), NEWID()), '-', '')), 1, 'LOADED')",
                run_id,
                source,
            ).fetchone()[0]

        seed = make_file()
        lineage = f"'2026-11-27', {seed}, 1, {run_id}"
        cols = "landing_date, file_id, source_row_num, run_id"
        cur.execute(
            f"INSERT silver.store (store_code, store_name, city, state, region, open_date, {cols}) "
            f"VALUES ('STR001', 'BrightMart A', 'Austin', 'TX', 'South', '2016-03-11', {lineage})"
        )
        cur.execute(
            f"INSERT silver.category (category_code, category_name, department, {cols}) "
            f"VALUES ('BEV', 'Beverages', 'Food', {lineage})"
        )
        cur.execute(
            "INSERT silver.product (sku, product_name, category_code, unit_cost, list_price, is_active, "
            f"{cols}) "
            f"VALUES ('SKU-1', 'Cola', 'BEV', 1.00, 2.00, 1, {lineage})"
        )
        cur.execute(
            "INSERT silver.sales_line (order_id, line_number, order_date, store_code, customer_id, "
            f"product_sku, quantity, unit_price, discount_pct, payment_method, {cols}) "
            f"VALUES ('SO1', 1, '2026-11-20', 'STR001', NULL, 'SKU-1', 2, 2.00, 0, 'Card', {lineage})"
        )
        cur.execute(
            "INSERT silver.return_line (return_id, order_id, line_number, return_date, quantity, reason, "
            f"{cols}) "
            f"VALUES ('RT0', 'SO1', 1, '2026-11-21', 1, 'Damaged', {lineage})"
        )
        yield cur, make_file, run_id
    finally:
        conn.rollback()  # never leave a transaction open: it would block the next test
        conn.close()


def _rejects(db, bronze: str, rows: list[dict], source: str) -> list[set[str]]:
    """Insert rows as one bronze file and return the rules each row breaks, in row order."""
    cur, make_file, run_id = db
    file_id = make_file(source)
    for i, row in enumerate(rows, start=1):
        cur.execute(
            f"INSERT bronze.{bronze} (run_id, file_id, source_row_num, {', '.join(row)}) "
            f"VALUES (?, ?, ?, {', '.join('?' * len(row))})",
            run_id,
            file_id,
            i,
            *row.values(),
        )
    found: list[set[str]] = [set() for _ in rows]
    for r in cur.execute(f"SELECT source_row_num, rule_code FROM silver.fn_reject_{bronze}(?)", file_id):
        found[r.source_row_num - 1].add(r.rule_code)
    return found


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


@pytest.mark.parametrize(
    "change, expected",
    [
        ({}, set()),
        (
            {"store_code": " str001 ", "unit_price": "$1.00", "payment_method": " CARD "},
            set(),
        ),  # cleaned, valid
        ({"customer_id": "C999999"}, set()),  # a customer the CRM has not sent yet: kept (late-arriving)
        ({"quantity": ""}, {"SALES_QTY_MISSING"}),
        ({"quantity": "-1"}, {"SALES_QTY_NOT_POSITIVE"}),
        ({"quantity": "0"}, {"SALES_QTY_NOT_POSITIVE"}),
        ({"quantity": "two"}, {"SALES_QTY_INVALID"}),
        ({"quantity": "1.5"}, {"SALES_QTY_INVALID"}),
        ({"unit_price": ""}, {"SALES_PRICE_MISSING"}),
        ({"unit_price": "-1.00"}, {"SALES_PRICE_INVALID"}),
        ({"unit_price": "abc"}, {"SALES_PRICE_INVALID"}),
        ({"store_code": "STR099"}, {"SALES_STORE_ORPHAN"}),
        ({"store_code": ""}, {"SALES_STORE_MISSING"}),
        ({"product_sku": "SKU-99999"}, {"SALES_PRODUCT_ORPHAN"}),
        ({"product_sku": " "}, {"SALES_PRODUCT_MISSING"}),
        ({"order_date": ""}, {"SALES_DATE_MISSING"}),
        ({"order_date": "N/A"}, {"SALES_DATE_INVALID"}),
        ({"order_date": "2026-02-30"}, {"SALES_DATE_INVALID"}),
        ({"order_date": "12-03-26"}, {"SALES_DATE_INVALID"}),
        ({"payment_method": ""}, {"SALES_PAYMENT_MISSING"}),
        ({"payment_method": "Bitcoin"}, {"SALES_PAYMENT_UNKNOWN"}),
        ({"discount_pct": "1.5"}, {"SALES_DISCOUNT_INVALID"}),
        ({"discount_pct": "ten"}, {"SALES_DISCOUNT_INVALID"}),
        ({"line_number": "0"}, {"SALES_LINE_NUMBER_INVALID"}),
        ({"line_number": ""}, {"SALES_LINE_NUMBER_INVALID"}),
        ({"order_id": ""}, {"SALES_ORDER_ID_MISSING"}),
        ({"order_id": "S" * 21}, {"SALES_ORDER_ID_INVALID"}),
        ({"customer_id": "C" * 21}, {"SALES_CUSTOMER_INVALID"}),
        ({"store_code": "S" * 21}, {"SALES_STORE_ORPHAN"}),  # too long to be a store
        ({"quantity": "", "store_code": "STR099"}, {"SALES_QTY_MISSING", "SALES_STORE_ORPHAN"}),  # every rule
    ],
)
def test_sales_rules(db, change, expected):
    assert _rejects(db, "pos_sales", [{**SALE, **change}], "pos_sales") == [expected]


RETURN = dict(
    return_id="RT1", order_id="SO1", line_number="1", return_date="2026-11-28", quantity="1", reason="Damaged"
)


@pytest.mark.parametrize(
    "change, expected",
    [
        ({}, set()),  # 1 already returned + 1 = 2 sold
        ({"reason": None}, set()),  # no reason given: not a reject
        ({"order_id": " so1 ", "reason": "DAMAGED"}, set()),
        ({"quantity": "2"}, {"RETURN_QTY_EXCEEDS_SOLD"}),  # 1 + 2 > 2
        ({"return_id": "RT0", "quantity": "2"}, set()),  # a correction of RT0 replaces its 1: 2 <= 2
        ({"return_id": "RT0", "quantity": "3"}, {"RETURN_QTY_EXCEEDS_SOLD"}),
        ({"order_id": "SO99999999"}, {"RETURN_ORDER_ORPHAN"}),
        ({"line_number": "2"}, {"RETURN_ORDER_ORPHAN"}),  # the order exists, that line does not
        ({"order_id": ""}, {"RETURN_ORDER_MISSING"}),
        ({"line_number": "x"}, {"RETURN_LINE_NUMBER_INVALID"}),
        ({"return_date": "yesterday"}, {"RETURN_DATE_INVALID"}),
        ({"return_date": ""}, {"RETURN_DATE_MISSING"}),
        ({"quantity": ""}, {"RETURN_QTY_MISSING"}),
        ({"quantity": "one"}, {"RETURN_QTY_INVALID"}),
        ({"quantity": "0"}, {"RETURN_QTY_NOT_POSITIVE"}),
        ({"reason": "Lost"}, {"RETURN_REASON_UNKNOWN"}),
        ({"return_id": ""}, {"RETURN_ID_MISSING"}),
        ({"return_id": "R" * 21}, {"RETURN_ID_INVALID"}),
    ],
)
def test_return_rules(db, change, expected):
    assert _rejects(db, "returns", [{**RETURN, **change}], "returns") == [expected]


def test_returns_of_one_line_in_one_file_add_up(db):
    """Sold 2, 1 already returned: the first new return of 1 fits, the second one does not."""
    rows = [{**RETURN, "return_id": "RT1"}, {**RETURN, "return_id": "RT2"}]
    assert _rejects(db, "returns", rows, "returns") == [set(), {"RETURN_QTY_EXCEEDS_SOLD"}]


def test_a_return_that_lands_before_its_sale_passes_when_checked_again(db):
    """Late-arriving order (SO00074844: returned on 30 Nov, the sale lands on 2 Dec). The rules look at silver
    as it is when they run, so checking the same file again once the sale is in silver accepts the return."""
    cur, _, _ = db
    (first,) = _rejects(db, "returns", [{**RETURN, "order_id": "SO2"}], "returns")
    assert first == {"RETURN_ORDER_ORPHAN"}
    file_id = cur.execute("SELECT MAX(file_id) FROM bronze.returns").fetchone()[0]

    seed = cur.execute("SELECT file_id, run_id FROM silver.sales_line WHERE order_id = 'SO1'").fetchone()
    cur.execute(
        "INSERT silver.sales_line (order_id, line_number, order_date, store_code, product_sku, quantity, "
        "unit_price, discount_pct, payment_method, landing_date, file_id, source_row_num, run_id) "
        "VALUES ('SO2', 1, '2026-11-29', 'STR001', 'SKU-1', 1, 1.00, 0, 'Cash', '2026-12-02', ?, 2, ?)",
        seed.file_id,
        seed.run_id,
    )
    assert cur.execute("SELECT COUNT(*) FROM silver.fn_reject_returns(?)", file_id).fetchone()[0] == 0


PRODUCT = dict(
    sku="SKU-2",
    product_name="Chips",
    category_code="BEV",
    unit_cost="1.00",
    list_price="$3.31",
    is_active="Y",
)


@pytest.mark.parametrize(
    "change, expected",
    [
        ({}, set()),
        ({"category_code": "XXX"}, {"PRODUCT_CATEGORY_ORPHAN"}),
        ({"category_code": " bev "}, set()),
        ({"category_code": ""}, {"PRODUCT_CATEGORY_MISSING"}),
        ({"is_active": "maybe"}, {"PRODUCT_ACTIVE_UNKNOWN"}),
        ({"is_active": ""}, {"PRODUCT_ACTIVE_MISSING"}),
        ({"unit_cost": ""}, {"PRODUCT_COST_MISSING"}),
        ({"unit_cost": "1.234"}, {"PRODUCT_COST_INVALID"}),
        ({"list_price": "-3.31"}, {"PRODUCT_PRICE_INVALID"}),
        ({"list_price": ""}, {"PRODUCT_PRICE_MISSING"}),
        ({"sku": ""}, {"PRODUCT_SKU_MISSING"}),
        ({"product_name": "x" * 201}, {"PRODUCT_NAME_INVALID"}),
    ],
)
def test_product_rules(db, change, expected):
    assert _rejects(db, "erp_product", [{**PRODUCT, **change}], "erp_products") == [expected]


def test_category_rules(db):
    rows = [
        dict(category_code="SNK", category_name="Snacks", department="Food"),
        dict(category_code="", category_name="X", department="Food"),
        dict(category_code="DAI", category_name="", department=""),
    ]
    assert _rejects(db, "erp_category", rows, "erp_products") == [
        set(),
        {"CATEGORY_CODE_MISSING"},
        {"CATEGORY_NAME_MISSING", "CATEGORY_DEPARTMENT_MISSING"},
    ]


STORE = dict(
    store_code="STR013",
    store_name="BrightMart Denver",
    city="Denver",
    state=" co ",
    region=" West ",
    open_date="30/11/2026",
)


@pytest.mark.parametrize(
    "change, expected",
    [
        ({}, set()),
        ({"state": "Colorado"}, {"STORE_STATE_INVALID"}),
        ({"state": ""}, {"STORE_STATE_MISSING"}),
        ({"region": "Central"}, {"STORE_REGION_UNKNOWN"}),
        ({"open_date": "31/31/2026"}, {"STORE_OPEN_DATE_INVALID"}),
        ({"open_date": ""}, {"STORE_OPEN_DATE_MISSING"}),
        ({"city": ""}, {"STORE_CITY_MISSING"}),
        ({"store_name": ""}, {"STORE_NAME_MISSING"}),
    ],
)
def test_store_rules(db, change, expected):
    assert _rejects(db, "store_master", [{**STORE, **change}], "store_master") == [expected]


CUSTOMER = dict(
    customer_id="C000001",
    name_first="Ann",
    name_last="Lee",
    contact_email="ANN.LEE@GMAIL.COM",
    contact_phone="(350) 534-9419",
    address_city="Seattle",
    address_state=" wa ",
    loyalty_tier=" gold ",
    updated_at="2026-11-28T16:07:55",
)


@pytest.mark.parametrize(
    "change, expected",
    [
        ({}, set()),
        ({"address_city": None}, set()),  # missing city: a warning (Task 20), not a reject
        ({"loyalty_tier": "Diamond"}, {"CUSTOMER_TIER_UNKNOWN"}),
        ({"loyalty_tier": ""}, {"CUSTOMER_TIER_MISSING"}),
        ({"updated_at": "2026-11-28"}, {"CUSTOMER_UPDATED_AT_INVALID"}),
        ({"updated_at": None}, {"CUSTOMER_UPDATED_AT_MISSING"}),
        ({"address_state": "Washington"}, {"CUSTOMER_STATE_INVALID"}),
        ({"customer_id": ""}, {"CUSTOMER_ID_MISSING"}),
        ({"name_first": ""}, {"CUSTOMER_FIRST_NAME_MISSING"}),
        ({"contact_phone": "1" * 31}, {"CUSTOMER_PHONE_INVALID"}),
    ],
)
def test_customer_rules(db, change, expected):
    assert _rejects(db, "crm_customer", [{**CUSTOMER, **change}], "crm_customers") == [expected]


def test_every_rule_used_is_in_the_catalogue(db):
    cur, _, _ = db
    catalogue = {
        r.rule_code: r.source_name for r in cur.execute("SELECT rule_code, source_name FROM audit.dq_rule")
    }
    assert len(catalogue) >= 69
    assert set(catalogue.values()) == set(SOURCE_ORDER)


# ------------------------------------------------------------------------------------------------------
# The whole real dataset, day by day in load order.
# ------------------------------------------------------------------------------------------------------


@needs_dataset
def test_real_data_rejects(test_db, env):
    conn, run_ids = test_db
    copy_dataset(env)
    code, days = pipeline.run_all(load_settings(), trigger="TEST")
    run_ids += [d.run_id for d in days]
    assert code == 0
    cur = conn.cursor()
    try:
        counts, _ = load_day_by_day(cur, run_ids)
    finally:
        conn.rollback()  # the silver rows were only needed for the orphan checks

    assert dict(counts) == REAL_DATA_REJECTS


# Rejects in the provided dataset (all 28 files), checked against Docs/data_profile.md and an independent
# Python count over the raw files (ADR 0012).
REAL_DATA_REJECTS = {
    "SALES_DATE_INVALID": 545,  # 12-03-26 x140, 2026-02-30 x139, N/A x134, 31/31/2026 x132
    "SALES_DATE_MISSING": 133,
    "SALES_QTY_MISSING": 579,  # 576 in the history file + 3 in the daily files
    "SALES_QTY_NOT_POSITIVE": 318,  # quantity -1
    "SALES_PRICE_MISSING": 354,  # 351 + 3
    "SALES_STORE_ORPHAN": 2,  # STR099
    "SALES_PRODUCT_ORPHAN": 4,  # SKU-99999, SKU-12345, SKU-00000
    "PRODUCT_CATEGORY_ORPHAN": 1,  # XXX
    "RETURN_DATE_INVALID": 7,  # yesterday
    # 7 x SO99999999 (never existed), 29 for sale lines that were themselves rejected, and 3 that land before
    # their late-arriving sale (re-checked by later runs, ADR 0012)
    "RETURN_ORDER_ORPHAN": 39,
    "RETURN_QTY_EXCEEDS_SOLD": 66,  # 7 more than sold on their own, 59 together with earlier returns
}
