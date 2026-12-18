"""Every messy value found in Docs/data_profile.md, through the real silver load (Task 25, requirement 8.3).

Each case is one bronze row built from a finding of the data profile. It goes through
silver.usp_load_table, the same procedure the pipeline calls: rules logged to audit.dq_error, then the row
cleaned and loaded. The case then says what must come out:

- the row loads and silver holds the cleaned value (a cleaning rule, ADR 0010 and 0011);
- the row loads with a warning (ADR 0013);
- the row is rejected by the named rule and is not in silver (ADR 0012).

The rules one by one, with made-up values, are in test_cleaning_rules.py, test_date_parser.py,
test_reject_rules.py and test_warning_rules.py. Duplicates, corrections and "latest landing date wins" are in
test_silver_load.py. The real files are checked in test_row_rules_real_data.py.
tests/unit/test_rule_coverage.py checks that every value of the profile table in Docs/dq_rules.md is used
here or in those files, and that every rule of the catalogue has a case.

Run locally: pytest -m e2e tests/e2e/test_data_profile_cases.py
Each case runs in a transaction that is rolled back (fixture `db` in conftest.py).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest

from tests.e2e.conftest import insert_rows, load_table

pytestmark = pytest.mark.e2e

# bronze table -> (source, silver table, a valid row as delivered)
BASE = {
    "store_master": (
        "store_master",
        "store",
        dict(
            store_code="STR013",
            store_name="BrightMart Denver",
            city="Denver",
            state="CO",
            region="West",
            open_date="2026-11-30",
        ),
    ),
    "erp_product": (
        "erp_products",
        "product",
        dict(
            sku="SKU-10001",
            product_name="Northfield Popcorn Small",
            category_code="BEV",
            unit_cost="1.20",
            list_price="3.31",
            is_active="TRUE",
        ),
    ),
    "crm_customer": (
        "crm_customers",
        "customer",
        dict(
            customer_id="C000877",
            name_first="Lindsey",
            name_last="Lee",
            contact_email="lindsey.lee877@gmail.com",
            contact_phone="(350) 534-9419",
            address_city="Portland",
            address_state="OR",
            loyalty_tier="Gold",
            updated_at="2026-11-28T16:07:55",
        ),
    ),
    "pos_sales": (
        "pos_sales",
        "sales_line",
        dict(
            order_id="SO00074722",
            line_number="1",
            order_date="2026-11-28",
            store_code="STR001",
            customer_id="",
            product_sku="SKU-1",
            quantity="1",
            unit_price="2.00",
            discount_pct="0.05",
            payment_method="Card",
        ),
    ),
    # SO1 line 1 is in silver with 2 sold and 1 already returned (fixture `db`): 1 unit is left
    "returns": (
        "returns",
        "return_line",
        dict(
            return_id="RT2026112800001",
            order_id="SO1",
            line_number="1",
            return_date="2026-11-28",
            quantity="1",
            reason="Damaged",
        ),
    ),
}


def loads(**silver):
    """The row loads, with no finding; silver holds these values."""
    return ("LOADS", None, silver)


def warns(rule, **silver):
    """The row loads, flagged with this warning; silver holds these values."""
    return ("WARN", rule, silver)


def rejects(rule):
    """The row is rejected by this rule and does not reach silver."""
    return ("REJECT", rule, {})


# (bronze table, profile finding, what differs from BASE, expected)
CASES = [
    # --- store_master -----------------------------------------------------------------------------------
    ("store_master", "state mixed case", {"state": "ny"}, loads(state="NY")),
    ("store_master", "state mixed case", {"state": "Wa"}, loads(state="WA")),
    ("store_master", "state mixed case", {"state": "Or"}, loads(state="OR")),
    ("store_master", "state mixed case", {"state": "fl"}, loads(state="FL")),
    ("store_master", "state spaces", {"state": " MN "}, loads(state="MN")),
    ("store_master", "state spaces", {"state": " CO "}, loads(state="CO")),
    ("store_master", "region spaces", {"region": " East "}, loads(region="East")),
    ("store_master", "region spaces", {"region": " West "}, loads(region="West")),
    ("store_master", "ISO open_date", {"open_date": "2016-03-11"}, loads(open_date=date(2016, 3, 11))),
    ("store_master", "day-first open_date", {"open_date": "19/10/2021"}, loads(open_date=date(2021, 10, 19))),
    (
        "store_master",
        "name changes between files",
        {"store_code": "STR005", "store_name": "BrightMart Atlanta Midtown"},
        loads(store_name="BrightMart Atlanta Midtown"),
    ),
    # --- erp_products: Products sheet -------------------------------------------------------------------
    ("erp_product", "SKU mixed case", {"sku": "sku-10001"}, loads(sku="SKU-10001")),
    ("erp_product", "SKU mixed case", {"sku": "Sku-10001"}, loads(sku="SKU-10001")),
    ("erp_product", "SKU spaces", {"sku": " SKU-10001 "}, loads(sku="SKU-10001")),
    ("erp_product", "unknown category", {"category_code": "XXX"}, rejects("PRODUCT_CATEGORY_ORPHAN")),
    ("erp_product", "unit cost as text", {"unit_cost": "1.20"}, loads(unit_cost=Decimal("1.20"))),
    ("erp_product", "list price with $", {"list_price": "$3.31"}, loads(list_price=Decimal("3.31"))),
    ("erp_product", "Is Active yes", {"is_active": "TRUE"}, loads(is_active=True)),
    ("erp_product", "Is Active yes", {"is_active": "1"}, loads(is_active=True)),
    ("erp_product", "Is Active yes", {"is_active": "Yes"}, loads(is_active=True)),
    ("erp_product", "Is Active yes", {"is_active": "Y"}, loads(is_active=True)),
    ("erp_product", "Is Active yes", {"is_active": "y"}, loads(is_active=True)),
    ("erp_product", "Is Active no", {"is_active": "0"}, loads(is_active=False)),
    ("erp_product", "Is Active no", {"is_active": "N"}, loads(is_active=False)),
    # --- crm_customers ----------------------------------------------------------------------------------
    (
        "crm_customer",
        "e-mail upper case",
        {"contact_email": "LINDSEY.LEE877@GMAIL.COM"},
        loads(email="lindsey.lee877@gmail.com"),
    ),
    ("crm_customer", "city null", {"address_city": None}, warns("CUSTOMER_CITY_MISSING", city=None)),
    ("crm_customer", "state mixed case", {"address_state": "or"}, loads(state="OR")),
    ("crm_customer", "state mixed case", {"address_state": "Mn"}, loads(state="MN")),
    ("crm_customer", "state mixed case", {"address_state": "fl"}, loads(state="FL")),
    ("crm_customer", "state spaces", {"address_state": " OR "}, loads(state="OR")),
    ("crm_customer", "loyalty tier spellings", {"loyalty_tier": "BRONZE"}, loads(loyalty_tier="Bronze")),
    ("crm_customer", "loyalty tier spellings", {"loyalty_tier": "bronze"}, loads(loyalty_tier="Bronze")),
    ("crm_customer", "loyalty tier spellings", {"loyalty_tier": " Bronze "}, loads(loyalty_tier="Bronze")),
    (
        "crm_customer",
        "updated_at ISO timestamp",
        {"updated_at": "2026-11-28T16:07:55"},
        loads(updated_at_source=datetime(2026, 11, 28, 16, 7, 55)),
    ),
    # --- pos_sales --------------------------------------------------------------------------------------
    ("pos_sales", "ISO order_date", {"order_date": "2026-11-28"}, loads(order_date=date(2026, 11, 28))),
    ("pos_sales", "compact order_date", {"order_date": "20261128"}, loads(order_date=date(2026, 11, 28))),
    ("pos_sales", "day-first order_date", {"order_date": "28/11/2026"}, loads(order_date=date(2026, 11, 28))),
    (
        "pos_sales",
        "slash date is day first",
        {"order_date": "05/06/2025"},
        loads(order_date=date(2025, 6, 5)),
    ),
    ("pos_sales", "2-digit year", {"order_date": "12-03-26"}, rejects("SALES_DATE_INVALID")),
    ("pos_sales", "order_date N/A", {"order_date": "N/A"}, rejects("SALES_DATE_INVALID")),
    ("pos_sales", "order_date empty", {"order_date": ""}, rejects("SALES_DATE_MISSING")),
    ("pos_sales", "impossible date", {"order_date": "2026-02-30"}, rejects("SALES_DATE_INVALID")),
    ("pos_sales", "impossible date", {"order_date": "31/31/2026"}, rejects("SALES_DATE_INVALID")),
    ("pos_sales", "store_code spaces", {"store_code": " STR004 "}, loads(store_code="STR004")),
    ("pos_sales", "store_code mixed case", {"store_code": "str012"}, loads(store_code="STR012")),
    ("pos_sales", "store_code mixed case", {"store_code": "Str010"}, loads(store_code="STR010")),
    ("pos_sales", "unknown store", {"store_code": "STR099"}, rejects("SALES_STORE_ORPHAN")),
    ("pos_sales", "walk-in sale", {"customer_id": ""}, loads(customer_id=None)),
    ("pos_sales", "customer not sent yet", {"customer_id": "C000769"}, loads(customer_id="C000769")),
    ("pos_sales", "unknown product", {"product_sku": "SKU-99999"}, rejects("SALES_PRODUCT_ORPHAN")),
    ("pos_sales", "unknown product", {"product_sku": "SKU-12345"}, rejects("SALES_PRODUCT_ORPHAN")),
    ("pos_sales", "unknown product", {"product_sku": "SKU-00000"}, rejects("SALES_PRODUCT_ORPHAN")),
    ("pos_sales", "quantity empty", {"quantity": ""}, rejects("SALES_QTY_MISSING")),
    ("pos_sales", "quantity negative", {"quantity": "-1"}, rejects("SALES_QTY_NOT_POSITIVE")),
    ("pos_sales", "unit price with $", {"unit_price": "$3.31"}, loads(unit_price=Decimal("3.31"))),
    ("pos_sales", "unit price empty", {"unit_price": ""}, rejects("SALES_PRICE_MISSING")),
    ("pos_sales", "discount empty", {"discount_pct": ""}, loads(discount_pct=Decimal("0"))),
    ("pos_sales", "discount 0 and 0.00", {"discount_pct": "0"}, loads(discount_pct=Decimal("0"))),
    ("pos_sales", "discount 0 and 0.00", {"discount_pct": "0.00"}, loads(discount_pct=Decimal("0"))),
    ("pos_sales", "payment spellings", {"payment_method": "card"}, loads(payment_method="Card")),
    ("pos_sales", "payment spellings", {"payment_method": "CARD"}, loads(payment_method="Card")),
    ("pos_sales", "payment spellings", {"payment_method": " Card "}, loads(payment_method="Card")),
    # --- returns ----------------------------------------------------------------------------------------
    ("returns", "return_id history format", {"return_id": "RTH00001"}, loads(return_id="RTH00001")),
    (
        "returns",
        "return_id daily format",
        {"return_id": "RT2026112800001"},
        loads(return_id="RT2026112800001"),
    ),
    (
        "returns",
        "return_id one digit shorter",
        {"return_id": "RT202611289001"},
        loads(return_id="RT202611289001"),
    ),
    ("returns", "unknown order", {"order_id": "SO99999999"}, rejects("RETURN_ORDER_ORPHAN")),
    ("returns", "return_date yesterday", {"return_date": "yesterday"}, rejects("RETURN_DATE_INVALID")),
    ("returns", "more than sold", {"quantity": "2"}, rejects("RETURN_QTY_EXCEEDS_SOLD")),
    ("returns", "reason spellings", {"reason": "damaged"}, loads(reason="Damaged")),
    ("returns", "reason spellings", {"reason": "DAMAGED"}, loads(reason="Damaged")),
    ("returns", "reason spellings", {"reason": " Damaged "}, loads(reason="Damaged")),
    ("returns", "reason spellings", {"reason": "Wrong Item"}, loads(reason="Wrong item")),
    ("returns", "reason null", {"reason": None}, warns("RETURN_REASON_MISSING", reason=None)),
]


@pytest.fixture
def profile_db(db):
    """`db` plus what the profile's sales refer to: stores STR004, STR010, STR012 (not STR099)."""
    cur, _, run_id = db
    file_id = cur.execute("SELECT file_id FROM silver.store WHERE store_code = 'STR001'").fetchone()[0]
    for i, code in enumerate(("STR004", "STR010", "STR012"), start=2):
        cur.execute(
            "INSERT silver.store (store_code, store_name, city, state, region, open_date, landing_date, "
            "file_id, source_row_num, run_id) "
            "VALUES (?, 'BrightMart', 'Austin', 'TX', 'South', '2016-03-11', '2026-11-27', ?, ?, ?)",
            code,
            file_id,
            i,
            run_id,
        )
    return db


def _id(case) -> str:
    bronze, finding, change, _ = case
    return f"{bronze}: {finding} {list(change.values())}"


@pytest.mark.parametrize("bronze, finding, change, expected", CASES, ids=[_id(c) for c in CASES])
def test_profile_case_through_the_silver_load(profile_db, bronze, finding, change, expected):
    cur, _, run_id = profile_db
    source, silver_table, base = BASE[bronze]
    outcome, rule, values = expected

    file_id = insert_rows(profile_db, bronze, [{**base, **change}], source)
    counts = load_table(cur, file_id, bronze, run_id)
    findings = {
        (r.severity, r.rule_code)
        for r in cur.execute("SELECT severity, rule_code FROM audit.dq_error WHERE file_id = ?", file_id)
    }
    row = cur.execute(f"SELECT * FROM silver.{silver_table} WHERE file_id = ?", file_id).fetchone()

    if outcome == "REJECT":
        assert findings == {("REJECT", rule)}  # rejected by this rule and no other
        assert counts["rejected"] == 1
        assert row is None  # not in silver
        return
    assert findings == (set() if outcome == "LOADS" else {("WARN", rule)})
    assert counts["inserted"] == 1 and counts["warned"] == (outcome == "WARN")
    assert row is not None
    found = {column: getattr(row, column) for column in values}
    assert found == values
