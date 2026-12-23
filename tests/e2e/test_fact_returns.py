"""gold.fact_returns, one row per return line (Task 31, requirement 4.1, ADR 0024).

The fact copies every cleaned return line once, with the key of the return date and, from the returned sale
line in gold.fact_sales, the store and the product and customer VERSIONS valid on the order date. Returned
value (brief metric) = returned quantity x the original line's net sales per unit, rounded to the cent half
away from zero. A correction of the return, or of its sale line, updates the row in place.

Run locally: pytest -m e2e tests/e2e/test_fact_returns.py
Each case runs in a transaction that is rolled back (fixture `db` in conftest.py): silver holds store STR001,
product SKU-1, the walk-in sale SO1/1 of 2026-11-20 (2 x 2.00, net 4.00) and its return RT0 of 1 unit on
2026-11-21, reason Damaged. The real dataset is checked in tests/e2e/test_row_rules_real_data.py.
"""

from __future__ import annotations

from decimal import Decimal

import pyodbc
import pytest

from tests.e2e.conftest import load_fact_returns
from tests.e2e.test_dim_customer import add_customer
from tests.e2e.test_dim_customer import change as change_customer
from tests.e2e.test_dim_product import change as change_product
from tests.e2e.test_dim_store import new_run
from tests.e2e.test_fact_sales import add_sale, load_gold

pytestmark = pytest.mark.e2e


def load_all(cur, run_id: int, as_of: str = "2026-11-28") -> tuple[int, int]:
    """The gold part of a run: dimensions, sales, then returns; returns the returns' (inserted, updated)."""
    load_gold(cur, run_id, as_of)
    return load_fact_returns(cur, run_id)


def add_return(cur, make_file, run_id, return_id: str, order_id: str, quantity: int, **values) -> None:
    row = dict(return_date="2026-11-29", reason="Changed mind", landing_date="2026-11-29") | values
    cur.execute(
        "INSERT silver.return_line (return_id, order_id, line_number, return_date, quantity, reason, "
        "landing_date, file_id, source_row_num, run_id) VALUES (?, ?, 1, ?, ?, ?, ?, ?, 1, ?)",
        return_id,
        order_id,
        row["return_date"],
        quantity,
        row["reason"],
        row["landing_date"],
        make_file("returns"),
        run_id,
    )


def returned(cur, return_id: str = "RT0", columns: str = "quantity, returned_value") -> tuple:
    return tuple(
        cur.execute(f"SELECT {columns} FROM gold.fact_returns AS r WHERE return_id = ?", return_id).fetchone()
    )


def test_a_return_line_is_one_row_with_the_keys_of_its_sale_line(db):
    cur, _, run_id = db
    assert load_all(cur, run_id) == (1, 0)
    assert returned(cur, "RT0", "date_key, order_id, line_number, reason, quantity, returned_value") == (
        20261121,  # the RETURN date
        "SO1",
        1,
        "Damaged",
        1,
        Decimal("2.00"),  # 1 x 4.00 / 2
    )
    same = cur.execute(
        "SELECT COUNT(*) FROM gold.fact_returns AS r JOIN gold.fact_sales AS s ON s.order_id = r.order_id "
        "AND s.line_number = r.line_number AND s.store_key = r.store_key AND s.product_key = r.product_key "
        "AND s.is_walk_in = r.is_walk_in AND r.customer_key = -1 AND s.customer_key = -1"
    ).fetchone()[0]
    assert same == 1


@pytest.mark.parametrize(
    "sold, unit_price, discount_pct, net_sales, quantity, returned_value",
    [
        (2, "0.05", "0.5", "0.05", 1, "0.03"),  # 0.025: half away from zero, not to even (0.02)
        (4, "2.50", "0.15", "8.50", 1, "2.13"),  # 2.125
        (4, "2.50", "0.15", "8.50", 3, "6.38"),  # 6.375; rounding the unit value first would give 6.39
        (3, "3.33", "0.1", "8.99", 1, "3.00"),  # 2.99666...
        (3, "3.33", "0.1", "8.99", 2, "5.99"),  # 5.99333...
        (3, "3.33", "0.1", "8.99", 3, "8.99"),  # the whole line: exactly its net sales
    ],
)
def test_returned_value_is_the_quantity_times_the_net_sales_per_unit_rounded_half_away_from_zero(
    db, sold, unit_price, discount_pct, net_sales, quantity, returned_value
):
    cur, make_file, run_id = db
    add_sale(cur, make_file, run_id, "SO2", quantity=sold, unit_price=Decimal(unit_price),
             discount_pct=Decimal(discount_pct))  # fmt: skip
    add_return(cur, make_file, run_id, "RT2", "SO2", quantity)
    assert load_all(cur, run_id) == (2, 0)
    sale = cur.execute("SELECT net_sales FROM gold.fact_sales WHERE order_id = 'SO2'").fetchone()[0]
    assert (sale, returned(cur, "RT2")) == (Decimal(net_sales), (quantity, Decimal(returned_value)))


def test_a_return_points_at_the_versions_of_its_sale_not_of_the_return_date(db):
    """Returns by category or loyalty tier group like the sales they undo: the versions of the order date."""
    cur, make_file, run_id = db
    add_customer(cur, make_file, run_id, "C1", tier="Silver")
    add_sale(cur, make_file, run_id, "SO2", customer_id="C1", order_date="2026-11-28")
    load_all(cur, run_id)
    change_product(cur, "2026-11-29", unit_cost=Decimal("1.50"))
    change_customer(cur, "2026-11-29", "C1", loyalty_tier="Gold")
    later = new_run(cur)  # silver stamps the rows it writes with its run: the watermark finds them
    add_return(cur, make_file, later, "RT2", "SO2", 1, return_date="2026-11-30", landing_date="2026-11-30")
    assert load_all(cur, later, "2026-11-30") == (1, 0)
    found = returned(
        cur,
        "RT2",
        "(SELECT version_number FROM gold.dim_product AS p WHERE p.product_key = r.product_key), "
        "(SELECT loyalty_tier FROM gold.dim_customer AS c WHERE c.customer_key = r.customer_key), "
        "r.is_walk_in, r.date_key",
    )
    assert found == (1, "Silver", False, 20261130)


def test_a_correction_of_the_return_updates_the_row_in_place(db):
    cur, _, run_id = db
    load_all(cur, run_id)
    later = new_run(cur)
    cur.execute(
        "UPDATE silver.return_line SET quantity = 2, reason = NULL, landing_date = '2026-12-01', run_id = ?",
        later,
    )
    assert load_all(cur, later, "2026-12-01") == (0, 1)
    assert cur.execute("SELECT COUNT(*) FROM gold.fact_returns").fetchone()[0] == 1
    assert returned(cur, "RT0", "quantity, returned_value, reason, updated_run_id") == (
        2,
        Decimal("4.00"),
        None,
        later,
    )


def test_a_correction_of_the_sale_line_updates_its_returns(db):
    """A corrected sale changes the net sales per unit, so the returned value follows it."""
    cur, _, run_id = db
    load_all(cur, run_id)
    later = new_run(cur)
    cur.execute(
        "UPDATE silver.sales_line SET unit_price = 3.00, landing_date = '2026-12-01', run_id = ? "
        "WHERE order_id = 'SO1'",
        later,
    )
    # the return itself is unchanged in silver: it is read because its sale line was written by this run
    assert load_all(cur, later, "2026-12-01") == (0, 1)
    assert returned(cur) == (1, Decimal("3.00"))  # 1 x 6.00 / 2


def test_a_second_load_with_nothing_new_writes_nothing(db):
    cur, _, run_id = db
    load_all(cur, run_id)
    assert load_all(cur, new_run(cur)) == (0, 0)


def test_returns_wait_until_the_sales_fact_has_loaded_the_same_run(db):
    """A corrected sale must be in gold before its returns are recalculated."""
    cur, make_file, run_id = db
    load_all(cur, run_id)
    later = new_run(cur)
    add_sale(cur, make_file, later, "SO2")
    add_return(cur, make_file, later, "RT2", "SO2", 1)
    with pytest.raises(pyodbc.Error, match=r"load gold\.fact_sales for this run first.*50113"):
        load_fact_returns(cur, later)  # fact_sales not loaded for this run


def test_a_return_whose_sale_line_is_not_in_gold_stops_the_load_and_nothing_is_dropped(db):
    """Cannot happen through silver (RETURN_ORDER_ORPHAN): the last line of defence."""
    cur, make_file, run_id = db
    load_all(cur, run_id)
    later = new_run(cur)
    add_return(cur, make_file, later, "RT2", "SO9", 1)  # a sale line silver does not have
    with pytest.raises(pyodbc.Error, match=r"date 0, sale line 1.*Load gold\.dim_date.*50112"):
        load_all(cur, later)


def test_a_load_without_a_run_is_refused(db):
    cur, _, _ = db
    with pytest.raises(pyodbc.Error, match="50111"):
        load_fact_returns(cur, None)


@pytest.mark.parametrize(
    "broken, constraint",
    [
        ("quantity = 0", "CK_gold_fact_returns_amounts"),
        ("returned_value = -1", "CK_gold_fact_returns_amounts"),
        ("customer_key = (SELECT MAX(customer_key) FROM gold.dim_customer)", "CK_gold_fact_returns_walk_in"),
        ("line_number = 2", "FK_gold_fact_returns_sale"),  # a return of a sale line gold does not have
    ],
)
def test_a_return_cannot_lose_its_sale_line_or_have_impossible_values(db, broken, constraint):
    cur, make_file, run_id = db
    add_customer(cur, make_file, run_id, "C1")
    load_all(cur, run_id)
    with pytest.raises(pyodbc.IntegrityError, match=constraint):
        cur.execute(f"UPDATE gold.fact_returns SET {broken} WHERE return_id = 'RT0'")
