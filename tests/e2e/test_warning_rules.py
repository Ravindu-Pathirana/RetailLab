"""Warning rules against the real test database (Task 20, requirement 3.1, ADR 0013).

"Missing city flagged as a warning"; "rows loaded with a warning count as loaded" (brief). A warning row
still loads, and only a row that loads is warned: a rejected row reports its rejects only.

Run locally: pytest -m e2e tests/e2e/test_warning_rules.py
Each case runs in a transaction that is rolled back (fixture `db` in conftest.py). The real dataset is
checked in tests/e2e/test_row_rules_real_data.py.
"""

from __future__ import annotations

import pytest

from tests.e2e.conftest import check_rows

pytestmark = pytest.mark.e2e

STORE = dict(
    store_code="STR013",
    store_name="BrightMart Denver",
    city="Denver",
    state="CO",
    region="West",
    open_date="2026-11-30",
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
# Silver holds sale line SO1/1 with 2 sold and return RT0 of 1 unit: one more unit may be returned.
RETURN = dict(
    return_id="RT1", order_id="SO1", line_number="1", return_date="2026-11-28", quantity="1", reason="Damaged"
)


@pytest.mark.parametrize(
    "bronze, source, base, change, expected",
    [
        ("store_master", "store_master", STORE, {}, set()),
        ("store_master", "store_master", STORE, {"city": ""}, {"STORE_CITY_MISSING"}),
        ("store_master", "store_master", STORE, {"city": "   "}, {"STORE_CITY_MISSING"}),  # spaces only
        ("store_master", "store_master", STORE, {"city": None}, {"STORE_CITY_MISSING"}),
        ("crm_customer", "crm_customers", CUSTOMER, {}, set()),
        ("crm_customer", "crm_customers", CUSTOMER, {"address_city": None}, {"CUSTOMER_CITY_MISSING"}),
        ("crm_customer", "crm_customers", CUSTOMER, {"address_city": " "}, {"CUSTOMER_CITY_MISSING"}),
        ("crm_customer", "crm_customers", CUSTOMER, {"address_city": " seattle "}, set()),  # cleaned, kept
        # other contact details may be empty without a warning: the brief names only the city
        ("crm_customer", "crm_customers", CUSTOMER, {"contact_email": None, "address_state": None}, set()),
        ("returns", "returns", RETURN, {}, set()),
        ("returns", "returns", RETURN, {"reason": None}, {"RETURN_REASON_MISSING"}),
        ("returns", "returns", RETURN, {"reason": "  "}, {"RETURN_REASON_MISSING"}),
    ],
)
def test_warning_rows_load(db, bronze, source, base, change, expected):
    """A warned row has no reject: it loads, flagged."""
    rejects, warnings = check_rows(db, bronze, [{**base, **change}], source)
    assert rejects == [set()]
    assert warnings == [expected]


@pytest.mark.parametrize(
    "bronze, source, base, change, rejects",
    [
        ("store_master", "store_master", STORE, {"region": "Central"}, {"STORE_REGION_UNKNOWN"}),
        ("crm_customer", "crm_customers", CUSTOMER, {"loyalty_tier": "Diamond"}, {"CUSTOMER_TIER_UNKNOWN"}),
        ("returns", "returns", RETURN, {"order_id": "SO99999999"}, {"RETURN_ORDER_ORPHAN"}),
        ("returns", "returns", RETURN, {"quantity": "2"}, {"RETURN_QTY_EXCEEDS_SOLD"}),
    ],
)
def test_a_rejected_row_is_not_warned(db, bronze, source, base, change, rejects):
    """The missing city / reason is not reported for a row that does not load: its rejects say why."""
    city_or_reason = {"store_master": "city", "crm_customer": "address_city", "returns": "reason"}[bronze]
    found = check_rows(db, bronze, [{**base, **change, city_or_reason: None}], source)
    assert found == ([rejects], [set()])


def test_only_the_rows_that_need_it_are_warned(db):
    """One file, three customers: only the one without a city is warned, by row number."""
    rows = [
        CUSTOMER,
        {**CUSTOMER, "customer_id": "C000002", "address_city": None},
        {**CUSTOMER, "customer_id": "C000003"},
    ]
    assert check_rows(db, "crm_customer", rows, "crm_customers") == (
        [set(), set(), set()],
        [set(), {"CUSTOMER_CITY_MISSING"}, set()],
    )


def test_warning_reports_the_raw_value(db):
    cur, _, _ = db
    check_rows(db, "returns", [{**RETURN, "reason": "   "}], "returns")
    file_id = cur.execute("SELECT MAX(file_id) FROM bronze.returns").fetchone()[0]
    row = cur.execute("SELECT * FROM silver.fn_warn_returns(?)", file_id).fetchone()
    assert (row.source_row_num, row.rule_code, row.column_name, row.bad_value) == (
        1,
        "RETURN_REASON_MISSING",
        "reason",
        "   ",
    )


def test_a_store_and_a_return_without_city_or_reason_fit_silver(db):
    """silver.store.city and silver.return_line.reason allow NULL, so a warned row can be stored; a
    store without a city still has a row_hash, different from the same store with a city."""
    cur, _, run_id = db
    file_id = cur.execute("SELECT MIN(file_id) FROM audit.file_log WHERE run_id = ?", run_id).fetchone()[0]
    for code, city in (("STR013", None), ("STR014", "Denver")):
        cur.execute(
            "INSERT silver.store (store_code, store_name, city, state, region, open_date, landing_date, "
            "file_id, source_row_num, run_id) VALUES (?, 'X', ?, 'CO', 'West', '2026-11-30', '2026-11-30', "
            "?, 1, ?)",
            code,
            city,
            file_id,
            run_id,
        )
    hashes = [
        r.row_hash for r in cur.execute("SELECT row_hash FROM silver.store WHERE store_code > 'STR012'")
    ]
    assert len(hashes) == 2 and None not in hashes and hashes[0] != hashes[1]


def test_warning_rules_are_in_the_catalogue(db):
    cur, _, _ = db
    rules = {
        r.rule_code: (r.source_name, r.column_name)
        for r in cur.execute(
            "SELECT rule_code, source_name, column_name FROM audit.dq_rule WHERE severity = 'WARN'"
        )
    }
    assert rules == {
        "STORE_CITY_MISSING": ("store_master", "city"),
        "CUSTOMER_CITY_MISSING": ("crm_customers", "address_city"),
        "RETURN_REASON_MISSING": ("returns", "reason"),
    }
