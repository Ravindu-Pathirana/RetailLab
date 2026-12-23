"""gold.dim_customer, SCD Type 2 with inferred members (Task 29, requirements 4.2 and 4.4, ADR 0022).

"Sales by loyalty tier show the tier at the time of purchase" (4.2): a change of tier, city or state closes
the current version the day before its landing date and opens a new one. "Once all days are loaded, no sale
points to an unknown customer" (4.4): a sale of a customer the CRM has not sent yet gets a placeholder
(inferred member), filled in place, same key, when the CRM sends the customer. "Sales without a customer are
kept and reported as walk-in" (4.5, Task 32, ADR 0025): one fixed walk-in member, key -1.

Run locally: pytest -m e2e tests/e2e/test_dim_customer.py
Each case runs in a transaction that is rolled back (fixture `db` in conftest.py): silver has no customer, and
one walk-in sale SO1 (no customer_id). The real dataset (5 late customers on 29 Nov) is checked in
tests/e2e/test_row_rules_real_data.py.
"""

from __future__ import annotations

from datetime import date

import pyodbc
import pytest

from tests.e2e.conftest import load_dim_customer
from tests.e2e.test_dim_store import new_run

pytestmark = pytest.mark.e2e

FIRST_DAY, OPEN_END = date(1900, 1, 1), date(9999, 12, 31)
NOTHING = dict(inserted=0, new_versions=0, updated=0, inferred=0, completed=0)


def counts(**found) -> dict[str, int]:
    return {**NOTHING, **found}


def add_customer(
    cur, make_file, run_id, customer_id: str = "C1", tier: str = "Silver", city: str | None = "Austin"
):
    cur.execute(
        "INSERT silver.customer (customer_id, first_name, last_name, email, phone, city, state, "
        "loyalty_tier, updated_at_source, landing_date, file_id, source_row_num, run_id) "
        "VALUES (?, 'Ana', 'Lee', 'ana@x.com', '555-0100', ?, 'TX', ?, '2026-11-27T09:00:00', "
        "'2026-11-27', ?, 1, ?)",
        customer_id,
        city,
        tier,
        make_file("crm_customers"),
        run_id,
    )


def change(cur, landing_date: str, customer_id: str = "C1", **values) -> None:
    """silver.customer after a later CRM delta changed the customer (what silver.usp_load_table does)."""
    sets = "".join(f"{column} = ?, " for column in values)
    cur.execute(
        f"UPDATE silver.customer SET {sets}landing_date = ?, updated_at_source = DATEADD(HOUR, 9, "
        "CAST(CAST(? AS date) AS datetime2(0))) WHERE customer_id = ?",
        *values.values(),
        landing_date,
        landing_date,
        customer_id,
    )


def add_sale(cur, make_file, run_id, order_id: str, customer_id: str | None, order_date: str = "2026-11-28"):
    cur.execute(
        "INSERT silver.sales_line (order_id, line_number, order_date, store_code, customer_id, product_sku, "
        "quantity, unit_price, discount_pct, payment_method, landing_date, file_id, source_row_num, run_id) "
        "VALUES (?, 1, ?, 'STR001', ?, 'SKU-1', 1, 2.00, 0, 'Card', ?, ?, 1, ?)",
        order_id,
        order_date,
        customer_id,
        order_date,
        make_file("pos_sales"),
        run_id,
    )


def versions(cur, customer_id: str = "C1") -> list[tuple]:
    """(key, version, first name, city, state, tier, inferred, from, to, current)."""
    rows = cur.execute(
        "SELECT customer_key, version_number, first_name, city, state, loyalty_tier, is_inferred, "
        "valid_from, valid_to, is_current FROM gold.dim_customer WHERE customer_id = ? "
        "ORDER BY version_number",
        customer_id,
    ).fetchall()
    return [tuple(r) for r in rows]


def tier_on(cur, order_date: str, customer_id: str = "C1") -> list[str]:
    """The tier a sale of that day finds (the fact load's lookup): exactly one."""
    rows = cur.execute(
        "SELECT loyalty_tier FROM gold.dim_customer "
        "WHERE customer_id = ? AND ? BETWEEN valid_from AND valid_to",
        customer_id,
        order_date,
    ).fetchall()
    return [r[0] for r in rows]


def test_a_crm_customer_gets_a_first_version_valid_for_every_earlier_sale(db):
    cur, make_file, run_id = db
    add_customer(cur, make_file, run_id)
    assert load_dim_customer(cur, run_id) == counts(inserted=1)
    ((_, *row),) = versions(cur)
    assert row == [1, "Ana", "Austin", "TX", "Silver", False, FIRST_DAY, OPEN_END, True]
    assert tier_on(cur, "2023-11-29") == ["Silver"]


def test_a_customer_sent_again_with_only_a_new_timestamp_is_not_touched(db):
    """13 CRM delta records re-send a customer with a new updated_at and the same data."""
    cur, make_file, run_id = db
    add_customer(cur, make_file, run_id)
    load_dim_customer(cur, run_id)
    before = versions(cur)
    change(cur, "2026-11-29")
    assert load_dim_customer(cur, new_run(cur)) == NOTHING
    assert versions(cur) == before


def test_a_tier_change_keeps_the_tier_at_the_time_of_purchase(db):
    """The brief: sales by loyalty tier show the tier at the time of purchase."""
    cur, make_file, run_id = db
    add_customer(cur, make_file, run_id)
    load_dim_customer(cur, run_id)
    change(cur, "2026-11-29", loyalty_tier="Gold")
    assert load_dim_customer(cur, new_run(cur)) == counts(new_versions=1)
    old, new = versions(cur)
    assert old[1:] == (1, "Ana", "Austin", "TX", "Silver", False, FIRST_DAY, date(2026, 11, 28), False)
    assert new[1:] == (2, "Ana", "Austin", "TX", "Gold", False, date(2026, 11, 29), OPEN_END, True)
    assert [tier_on(cur, d) for d in ("2026-11-27", "2026-11-28", "2026-11-29", "2026-12-04")] == [
        ["Silver"],
        ["Silver"],
        ["Gold"],
        ["Gold"],
    ]


@pytest.mark.parametrize(
    "values",
    [
        dict(loyalty_tier="Platinum"),
        dict(city="Dallas"),  # a customer moving
        dict(city="Dallas", state="NM"),
        dict(city=None),  # a missing city (a warning in silver) is a change too
        dict(city="AUSTIN"),  # case counts
    ],
    ids=lambda v: "+".join(f"{k}={v[k]}" for k in v),
)
def test_tier_city_and_state_make_a_new_version(db, values):
    cur, make_file, run_id = db
    add_customer(cur, make_file, run_id)
    load_dim_customer(cur, run_id)
    change(cur, "2026-11-29", **values)
    assert load_dim_customer(cur, new_run(cur)) == counts(new_versions=1)
    assert [v[1] for v in versions(cur)] == [1, 2]


def test_a_name_change_overwrites_every_version_without_a_new_one(db):
    cur, make_file, run_id = db
    add_customer(cur, make_file, run_id)
    load_dim_customer(cur, run_id)
    change(cur, "2026-11-29", loyalty_tier="Gold")
    load_dim_customer(cur, new_run(cur))
    change(cur, "2026-11-30", first_name="Anna")
    assert load_dim_customer(cur, new_run(cur)) == counts(updated=2)  # both versions
    assert [(v[1], v[2]) for v in versions(cur)] == [(1, "Anna"), (2, "Anna")]


def test_email_and_phone_are_not_copied_to_gold(db):
    cur, make_file, run_id = db
    add_customer(cur, make_file, run_id)
    load_dim_customer(cur, run_id)
    change(cur, "2026-11-29", email="new@x.com", phone="555-0199")
    assert load_dim_customer(cur, new_run(cur)) == NOTHING
    columns = {
        r[0]
        for r in cur.execute("SELECT name FROM sys.columns WHERE object_id = OBJECT_ID('gold.dim_customer')")
    }
    assert not columns & {"email", "phone"}


def test_a_second_change_on_the_same_landing_date_overwrites_that_days_version(db):
    cur, make_file, run_id = db
    add_customer(cur, make_file, run_id)
    load_dim_customer(cur, run_id)
    change(cur, "2026-11-29", loyalty_tier="Gold")
    load_dim_customer(cur, new_run(cur))
    change(cur, "2026-11-29", loyalty_tier="Platinum")
    assert load_dim_customer(cur, new_run(cur)) == counts(updated=1)
    assert [(v[1], v[5], v[7], v[8]) for v in versions(cur)] == [
        (1, "Silver", FIRST_DAY, date(2026, 11, 28)),
        (2, "Platinum", date(2026, 11, 29), OPEN_END),
    ]


def test_a_late_arriving_customer_gets_a_placeholder_then_is_filled_in_with_the_same_key(db):
    """The brief: "Sale kept, then linked to the right customer once they arrive". 5 customers in the real
    data: their sales land on 29 Nov, the CRM sends them on 30 Nov."""
    cur, make_file, run_id = db
    add_sale(cur, make_file, run_id, "SO7", "C9", "2026-11-29")
    assert load_dim_customer(cur, run_id) == counts(inferred=1)
    ((key, *placeholder),) = versions(cur, "C9")
    assert placeholder == [1, "Unknown", None, None, "Unknown", True, FIRST_DAY, OPEN_END, True]
    assert tier_on(cur, "2026-11-29", "C9") == ["Unknown"]  # the sale has a customer key already

    add_customer(cur, make_file, run_id, "C9", tier="Bronze")
    change(cur, "2026-11-30", "C9")
    assert load_dim_customer(cur, new_run(cur)) == counts(completed=1)
    assert versions(cur, "C9") == [
        (key, 1, "Ana", "Austin", "TX", "Bronze", False, FIRST_DAY, OPEN_END, True)
    ]
    assert tier_on(cur, "2026-11-29", "C9") == ["Bronze"]  # the same key, now the right customer
    assert cur.execute("SELECT COUNT(*) FROM gold.dim_customer WHERE is_inferred = 1").fetchone()[0] == 0


def test_a_placeholder_waits_as_long_as_the_crm_does_and_is_made_once(db):
    cur, make_file, run_id = db
    add_sale(cur, make_file, run_id, "SO7", "C9")
    load_dim_customer(cur, run_id)
    later = new_run(cur)
    add_sale(cur, make_file, later, "SO8", "C9", "2026-11-30")
    assert load_dim_customer(cur, later) == NOTHING
    assert len(versions(cur, "C9")) == 1


def test_walk_in_sales_share_one_walk_in_member_and_make_no_placeholder(db):
    """SO1 of the fixture has no customer_id: a walk-in sale. The load adds the walk-in member once (not
    counted as a customer); it is valid on every date and its tier is 'Walk-in'."""
    cur, _, run_id = db
    assert load_dim_customer(cur, run_id) == NOTHING
    walk_in = [(-1, 1, "Walk-in", None, None, "Walk-in", False, FIRST_DAY, OPEN_END, True)]
    assert versions(cur, "WALK-IN") == walk_in
    assert cur.execute("SELECT COUNT(*) FROM gold.dim_customer").fetchone()[0] == 1  # no placeholder
    assert load_dim_customer(cur, new_run(cur)) == NOTHING
    assert versions(cur, "WALK-IN") == walk_in  # made once, never changed


@pytest.mark.parametrize("sent_by", ["crm", "sale"])
def test_the_walk_in_id_is_reserved_a_customer_with_it_stops_the_load(db, sent_by):
    """'WALK-IN' never mixes a real customer with walk-in sales: the CHECK fails the whole load, whether the
    CRM sends that id or a sale uses it (which would make a placeholder)."""
    cur, make_file, run_id = db
    load_dim_customer(cur, run_id)
    later = new_run(cur)
    if sent_by == "crm":
        add_customer(cur, make_file, later, "WALK-IN")
    else:
        add_sale(cur, make_file, later, "SO7", "WALK-IN")
    # the placeholder hits the member's id (unique key) or its CHECK: refused either way
    with pytest.raises(
        pyodbc.IntegrityError, match="CK_gold_dim_customer_walk_in|UQ_gold_dim_customer_version"
    ):
        load_dim_customer(cur, later)


@pytest.mark.parametrize(
    "change_sql, where",
    [
        ("loyalty_tier = 'Gold'", "customer_key = -1"),  # the member's values are fixed
        ("city = 'Austin'", "customer_key = -1"),
        ("loyalty_tier = 'Walk-in'", "customer_id = 'C1'"),  # a customer cannot look like a walk-in
    ],
)
def test_the_walk_in_member_cannot_change_and_no_customer_can_look_like_it(db, change_sql, where):
    cur, make_file, run_id = db
    add_customer(cur, make_file, run_id)
    load_dim_customer(cur, run_id)
    with pytest.raises(pyodbc.IntegrityError, match="CK_gold_dim_customer_walk_in"):
        cur.execute(f"UPDATE gold.dim_customer SET {change_sql} WHERE {where}")


def test_a_customer_missing_from_silver_is_never_deleted(db):
    cur, make_file, run_id = db
    add_customer(cur, make_file, run_id)
    load_dim_customer(cur, run_id)
    cur.execute("DELETE silver.customer")
    assert load_dim_customer(cur, new_run(cur)) == NOTHING
    assert len(versions(cur)) == 1


def test_a_load_without_a_run_is_refused(db):
    cur, _, _ = db
    with pytest.raises(pyodbc.Error, match="50091"):
        load_dim_customer(cur, None)


def test_a_placeholder_cannot_carry_a_real_tier_or_a_later_version(db):
    cur, make_file, run_id = db
    add_sale(cur, make_file, run_id, "SO7", "C9")
    load_dim_customer(cur, run_id)
    for change_sql in ("loyalty_tier = 'Gold'", "valid_from = '2026-11-29'"):
        with pytest.raises(pyodbc.IntegrityError, match="CK_gold_dim_customer_inferred"):
            cur.execute(f"UPDATE gold.dim_customer SET {change_sql} WHERE customer_id = 'C9'")


def test_a_customer_has_at_most_one_current_version(db):
    cur, make_file, run_id = db
    add_customer(cur, make_file, run_id)
    load_dim_customer(cur, run_id)
    with pytest.raises(pyodbc.IntegrityError, match="UX_gold_dim_customer_current"):
        cur.execute(
            "INSERT gold.dim_customer (customer_id, version_number, first_name, last_name, loyalty_tier, "
            "is_inferred, valid_from, valid_to, is_current, inserted_run_id) "
            "SELECT customer_id, 2, first_name, last_name, loyalty_tier, 0, '2026-11-29', valid_to, 1, "
            "inserted_run_id FROM gold.dim_customer WHERE customer_id = 'C1'"
        )
