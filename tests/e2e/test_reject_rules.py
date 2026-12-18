"""Reject rules against the real test database (Task 19, requirement 3.1, ADR 0012).

"Rows without quantity or price rejected", "-1 quantity: impossible values rejected", "a sale for a product
or store that doesn't exist; a product with an unknown category; a return for an order that never existed or
for more than was sold: row rejected" (brief, data-quality problems). Cases come from Docs/data_profile.md.

Run locally: pytest -m e2e tests/e2e/test_reject_rules.py
Each hand-made case runs in a transaction that is rolled back (fixture `db` in conftest.py). The real
dataset is checked in tests/e2e/test_row_rules_real_data.py.
"""

from __future__ import annotations

import pytest

from tests.e2e.conftest import SOURCE_ORDER, check_rows

pytestmark = pytest.mark.e2e


def _rejects(db, bronze: str, rows: list[dict], source: str) -> list[set[str]]:
    """Insert rows as one bronze file and return the reject rules each row breaks, in row order."""
    return check_rows(db, bronze, rows, source)[0]


# ------------------------------------------------------------------------------------------------------
# Hand-made rows: each case is one bronze row; the rules it breaks must be exactly the expected set.
# ------------------------------------------------------------------------------------------------------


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


@pytest.mark.parametrize(
    "first",
    [
        {"quantity": "6"},  # too big on its own (the data's RTyyyymmdd9002)
        {"return_date": "yesterday"},  # rejected for its date
        {"reason": "Lost"},  # rejected for its reason
        {"return_id": ""},  # rejected for its id
    ],
)
def test_a_rejected_return_takes_nothing_from_what_is_left(db, first):
    """Fix of 2026-12-17: only accepted returns count in the running total of a sale line. Sold 2, 1 already
    returned: after a rejected return the next return of 1 unit still fits (it used to be rejected too)."""
    rows = [{**RETURN, "return_id": "RT1", **first}, {**RETURN, "return_id": "RT2"}]
    rejects_first, rejects_second = _rejects(db, "returns", rows, "returns")
    assert rejects_first  # the first return is rejected ...
    assert rejects_second == set()  # ... and the second one still fits


def test_accepted_and_rejected_returns_of_one_line_in_file_order(db):
    """Sold 2, 1 already returned, so 1 unit is left: RT1 (2) is too big, RT2 (1) takes the last unit, RT3 (1)
    finds nothing left, RT4 (1, a bad date) is rejected for its date and also exceeds."""
    rows = [
        {**RETURN, "return_id": "RT1", "quantity": "2"},
        {**RETURN, "return_id": "RT2"},
        {**RETURN, "return_id": "RT3"},
        {**RETURN, "return_id": "RT4", "return_date": "N/A"},
    ]
    assert _rejects(db, "returns", rows, "returns") == [
        {"RETURN_QTY_EXCEEDS_SOLD"},
        set(),
        {"RETURN_QTY_EXCEEDS_SOLD"},
        {"RETURN_QTY_EXCEEDS_SOLD", "RETURN_DATE_INVALID"},
    ]


def test_running_totals_of_different_sale_lines_are_apart(db):
    """A too-big return of line 1 says nothing about line 2 of the same order (sold 3, nothing returned)."""
    cur, _, _ = db
    seed = cur.execute("SELECT file_id, run_id FROM silver.sales_line WHERE order_id = 'SO1'").fetchone()
    cur.execute(
        "INSERT silver.sales_line (order_id, line_number, order_date, store_code, product_sku, quantity, "
        "unit_price, discount_pct, payment_method, landing_date, file_id, source_row_num, run_id) "
        "VALUES ('SO1', 2, '2026-11-20', 'STR001', 'SKU-1', 3, 1.00, 0, 'Cash', '2026-11-27', ?, 2, ?)",
        seed.file_id,
        seed.run_id,
    )
    rows = [
        {**RETURN, "return_id": "RT1", "quantity": "5"},
        {**RETURN, "return_id": "RT2", "line_number": "2", "quantity": "3"},
        {**RETURN, "return_id": "RT3"},
    ]
    assert _rejects(db, "returns", rows, "returns") == [{"RETURN_QTY_EXCEEDS_SOLD"}, set(), set()]


@pytest.mark.parametrize(
    "returned_on_earlier_days, expected",
    [
        (0, [set(), {"RETURN_QTY_EXCEEDS_SOLD"}]),  # sold 2: RT1 takes both units, RT2 finds none left
        (1, [{"RETURN_QTY_EXCEEDS_SOLD"}, set()]),  # RT0 (earlier file) took 1: RT1 (2) too big, RT2 (1) fits
        (2, [{"RETURN_QTY_EXCEEDS_SOLD"}, {"RETURN_QTY_EXCEEDS_SOLD"}]),  # nothing left at all
    ],
)
def test_the_running_total_starts_from_returns_accepted_on_earlier_days(
    db, returned_on_earlier_days, expected
):
    """The total of a sale line does not start from zero: it starts from the returns silver already holds,
    i.e. returns accepted from earlier files (RT0 here). Rejected returns of earlier files never reach silver,
    so they count for nothing."""
    cur, _, _ = db
    if returned_on_earlier_days == 0:
        cur.execute("DELETE silver.return_line WHERE return_id = 'RT0'")
    else:
        cur.execute(
            "UPDATE silver.return_line SET quantity = ? WHERE return_id = 'RT0'", returned_on_earlier_days
        )
    rows = [{**RETURN, "return_id": "RT1", "quantity": "2"}, {**RETURN, "return_id": "RT2"}]
    assert _rejects(db, "returns", rows, "returns") == expected


def test_file_order_is_the_row_number_saved_at_load(db):
    """Earlier in the file means a lower source_row_num (part of the bronze primary key, so never a tie),
    not the order rows were inserted in or the return id. Row 1 (RT9) takes the last unit, row 2 (RT1) is
    too many, although RT1 was inserted first and sorts first."""
    cur, make_file, run_id = db
    file_id = make_file("returns")
    for row_num, return_id in ((2, "RT1"), (1, "RT9")):  # inserted in reverse
        cur.execute(
            "INSERT bronze.returns (run_id, file_id, source_row_num, return_id, order_id, line_number, "
            "return_date, quantity, reason) VALUES (?, ?, ?, ?, 'SO1', '1', '2026-11-28', '1', 'Damaged')",
            run_id,
            file_id,
            row_num,
            return_id,
        )
    for _ in range(2):  # the same answer every time
        found = cur.execute(
            "SELECT source_row_num, rule_code FROM silver.fn_reject_returns(?)", file_id
        ).fetchall()
        assert [tuple(r) for r in found] == [(2, "RETURN_QTY_EXCEEDS_SOLD")]


def test_more_than_100_returns_of_one_sale_line_in_one_file(db):
    """The running total is a recursive CTE, one level per return of the same sale line in the same file.
    SQL Server stops a recursion at 100 levels by default; the function lifts that with
    OPTION (MAXRECURSION 0) (allowed in a multi-statement function, not in an inline one), so 150 returns of
    one line still load."""
    rows = [{**RETURN, "return_id": f"RT{i}"} for i in range(1, 151)]
    rejects = _rejects(db, "returns", rows, "returns")
    assert rejects[0] == set()  # the one unit left
    assert all(r == {"RETURN_QTY_EXCEEDS_SOLD"} for r in rejects[1:])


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
        ({"product_name": " "}, {"PRODUCT_NAME_MISSING"}),
        ({"sku": "SKU-" + "1" * 17}, {"PRODUCT_SKU_INVALID"}),
    ],
)
def test_product_rules(db, change, expected):
    assert _rejects(db, "erp_product", [{**PRODUCT, **change}], "erp_products") == [expected]


def test_category_rules(db):
    rows = [
        dict(category_code="SNK", category_name="Snacks", department="Food"),
        dict(category_code="", category_name="X", department="Food"),
        dict(category_code="DAI", category_name="", department=""),
        dict(category_code="C" * 21, category_name="X", department="Food"),
        dict(category_code="PRD", category_name="x" * 201, department="Food"),
    ]
    assert _rejects(db, "erp_category", rows, "erp_products") == [
        set(),
        {"CATEGORY_CODE_MISSING"},
        {"CATEGORY_NAME_MISSING", "CATEGORY_DEPARTMENT_MISSING"},
        {"CATEGORY_CODE_INVALID"},
        {"CATEGORY_NAME_INVALID"},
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
        ({"city": ""}, set()),  # missing city: a warning (Task 20), not a reject
        ({"store_name": ""}, {"STORE_NAME_MISSING"}),
        ({"store_name": "x" * 201}, {"STORE_NAME_INVALID"}),
        ({"store_code": "  "}, {"STORE_CODE_MISSING"}),
        ({"store_code": "S" * 21}, {"STORE_CODE_INVALID"}),
        ({"region": ""}, {"STORE_REGION_MISSING"}),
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
        ({"customer_id": "C" * 21}, {"CUSTOMER_ID_INVALID"}),
        ({"name_last": None}, {"CUSTOMER_LAST_NAME_MISSING"}),
        ({"contact_email": "a" * 311 + "@gmail.com"}, {"CUSTOMER_EMAIL_INVALID"}),  # 321 characters
    ],
)
def test_customer_rules(db, change, expected):
    assert _rejects(db, "crm_customer", [{**CUSTOMER, **change}], "crm_customers") == [expected]


def test_every_rule_used_is_in_the_catalogue(db):
    cur, _, _ = db
    catalogue = {
        r.rule_code: r.source_name for r in cur.execute("SELECT rule_code, source_name FROM audit.dq_rule")
    }
    assert len(catalogue) >= 71  # 68 reject + 3 warning rules
    assert set(catalogue.values()) == set(SOURCE_ORDER)
