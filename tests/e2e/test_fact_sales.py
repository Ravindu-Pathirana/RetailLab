"""gold.fact_sales, one row per order line (Task 30, requirements 4.1 and 4.7, ADR 0023).

The fact copies every cleaned sale line once, with the keys of the date, the store and the product and
customer VERSIONS valid on the order date, and the brief's amounts: net sales rounded per line half away
from zero, cost of sales from the unit cost of the product version, gross margin, sold below cost. A
correction in silver updates the line in place.

Run locally: pytest -m e2e tests/e2e/test_fact_sales.py
Each case runs in a transaction that is rolled back (fixture `db` in conftest.py): silver holds store STR001,
product SKU-1 (unit cost 1.00) and the walk-in sale SO1/1 of 2026-11-20: 2 x 2.00, no discount, Card. The
real dataset is checked in tests/e2e/test_row_rules_real_data.py.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pyodbc
import pytest

from tests.e2e.conftest import load_dim_customer, load_dim_product, load_dim_store, load_fact_sales
from tests.e2e.test_dim_customer import add_customer
from tests.e2e.test_dim_customer import change as change_customer
from tests.e2e.test_dim_product import change as change_product
from tests.e2e.test_dim_store import new_run

pytestmark = pytest.mark.e2e

AMOUNTS = (
    "quantity, gross_sales, discount_amount, net_sales, unit_cost, cost_of_sales, gross_margin, is_below_cost"
)


def load_gold(cur, run_id: int, as_of: str = "2026-11-28") -> tuple[int, int]:
    """The dimensions, then the fact (the gold part of a run); returns the fact's (inserted, updated)."""
    cur.execute("EXEC gold.usp_load_dim_date ?", as_of)
    load_dim_store(cur, run_id)
    load_dim_product(cur, run_id)
    load_dim_customer(cur, run_id)
    return load_fact_sales(cur, run_id)


def add_sale(cur, make_file, run_id, order_id: str, **values) -> None:
    row = (
        dict(
            order_date="2026-11-28",
            customer_id=None,
            quantity=1,
            unit_price=Decimal("2.00"),
            discount_pct=Decimal("0"),
            landing_date="2026-11-28",
        )
        | values
    )
    cur.execute(
        "INSERT silver.sales_line (order_id, line_number, order_date, store_code, customer_id, product_sku, "
        "quantity, unit_price, discount_pct, payment_method, landing_date, file_id, source_row_num, run_id) "
        "VALUES (?, 1, ?, 'STR001', ?, 'SKU-1', ?, ?, ?, 'Cash', ?, ?, 1, ?)",
        order_id,
        row["order_date"],
        row["customer_id"],
        row["quantity"],
        row["unit_price"],
        row["discount_pct"],
        row["landing_date"],
        make_file("pos_sales"),
        run_id,
    )


def line(cur, order_id: str = "SO1", columns: str = AMOUNTS) -> tuple:
    return tuple(
        cur.execute(f"SELECT {columns} FROM gold.fact_sales AS f WHERE order_id = ?", order_id).fetchone()
    )


def dollars(*amounts: str) -> tuple[Decimal, ...]:
    return tuple(Decimal(a) for a in amounts)


def test_a_sale_line_is_one_row_with_its_keys_and_amounts(db):
    cur, _, run_id = db
    assert load_gold(cur, run_id) == (1, 0)
    # quantity, gross, discount, net, unit cost, cost of sales, margin, below cost
    assert line(cur) == (2, *dollars("4.00", "0.00", "4.00", "1.00", "2.00", "2.00"), False)
    keys = cur.execute(
        "SELECT d.calendar_date, s.store_code, p.sku, f.customer_key, f.is_walk_in, f.payment_method, "
        "f.line_number FROM gold.fact_sales AS f JOIN gold.dim_date AS d ON d.date_key = f.date_key "
        "JOIN gold.dim_store AS s ON s.store_key = f.store_key "
        "JOIN gold.dim_product AS p ON p.product_key = f.product_key"
    ).fetchall()
    # a walk-in sale points at the walk-in member, -1
    assert [tuple(k) for k in keys] == [(date(2026, 11, 20), "STR001", "SKU-1", -1, True, "Card", 1)]


@pytest.mark.parametrize(
    "quantity, unit_price, discount_pct, net_sales",
    [
        (1, "0.25", "0.5", "0.13"),  # 0.125: half away from zero, not to even (0.12)
        (3, "1.15", "0.1", "3.11"),  # 3.105
        (1, "0.35", "0.1", "0.32"),  # 0.315
        (2, "9.99", "0.15", "16.98"),  # 16.983
        (5, "4.00", "0", "20.00"),
    ],
)
def test_net_sales_are_rounded_per_line_half_away_from_zero(
    db, quantity, unit_price, discount_pct, net_sales
):
    cur, make_file, run_id = db
    add_sale(cur, make_file, run_id, "SO2", quantity=quantity, unit_price=Decimal(unit_price),
             discount_pct=Decimal(discount_pct))  # fmt: skip
    load_gold(cur, run_id)
    gross = quantity * Decimal(unit_price)
    assert line(cur, "SO2", "gross_sales, net_sales, discount_amount") == (
        gross,
        Decimal(net_sales),
        gross - Decimal(net_sales),
    )


def test_cost_of_sales_uses_the_product_version_valid_on_the_order_date(db):
    """The brief: cost of sales = quantity x unit cost of the product version valid on the order date."""
    cur, make_file, run_id = db
    load_gold(cur, run_id)
    change_product(cur, "2026-11-29", unit_cost=Decimal("1.50"))
    later = new_run(cur)  # silver stamps the rows it writes with its run: the watermark finds them
    add_sale(cur, make_file, later, "SO2", order_date="2026-11-28", quantity=2, landing_date="2026-11-30")
    add_sale(cur, make_file, later, "SO3", order_date="2026-11-29", quantity=2, landing_date="2026-11-30")
    assert load_gold(cur, later, "2026-11-30") == (2, 0)
    version = "(SELECT version_number FROM gold.dim_product AS p WHERE p.product_key = f.product_key)"
    found = {
        r.order_id: (r.v, r.unit_cost, r.cost_of_sales)
        for r in cur.execute(
            f"SELECT order_id, {version} AS v, unit_cost, cost_of_sales FROM gold.fact_sales AS f"
        )
    }
    assert found == {
        "SO1": (1, Decimal("1.00"), Decimal("2.00")),  # 20 Nov, loaded before the change: unchanged
        "SO2": (1, Decimal("1.00"), Decimal("2.00")),  # 28 Nov: before the new cost
        "SO3": (2, Decimal("1.50"), Decimal("3.00")),  # 29 Nov: the new cost
    }


def test_a_line_sold_below_cost_is_flagged_with_a_negative_margin(db):
    cur, make_file, run_id = db
    add_sale(cur, make_file, run_id, "SO2", quantity=3, unit_price=Decimal("0.90"))
    load_gold(cur, run_id)
    assert line(cur, "SO2", "net_sales, cost_of_sales, gross_margin, is_below_cost") == (
        Decimal("2.70"),
        Decimal("3.00"),
        Decimal("-0.30"),
        True,
    )


def test_a_customer_sale_points_at_the_tier_valid_on_the_order_date(db):
    cur, make_file, run_id = db
    add_customer(cur, make_file, run_id, "C1", tier="Silver")
    load_gold(cur, run_id)
    change_customer(cur, "2026-11-29", "C1", loyalty_tier="Gold")
    later = new_run(cur)
    add_sale(
        cur, make_file, later, "SO2", customer_id="C1", order_date="2026-11-28", landing_date="2026-11-29"
    )
    add_sale(
        cur, make_file, later, "SO3", customer_id="C1", order_date="2026-11-29", landing_date="2026-11-29"
    )
    load_gold(cur, later, "2026-11-29")
    tiers = cur.execute(
        "SELECT f.order_id, c.loyalty_tier, f.is_walk_in FROM gold.fact_sales AS f "
        "JOIN gold.dim_customer AS c ON c.customer_key = f.customer_key ORDER BY f.order_id"
    ).fetchall()
    assert [tuple(t) for t in tiers] == [
        ("SO1", "Walk-in", True),  # the fixture's walk-in sale: the walk-in member
        ("SO2", "Silver", False),
        ("SO3", "Gold", False),
    ]


def test_walk_in_sales_are_kept_and_reported_as_walk_in(db):
    """4.5: "Sales without a customer are kept and reported as walk-in": every line has a customer key, and
    sales by loyalty tier show walk-in sales as the tier 'Walk-in'. Walk-in share = walk-in net / total."""
    cur, make_file, run_id = db
    add_customer(cur, make_file, run_id, "C1", tier="Silver")
    add_sale(cur, make_file, run_id, "SO2", customer_id="C1", quantity=3)  # 6.00
    add_sale(cur, make_file, run_id, "SO3", quantity=2)  # a second walk-in sale: 4.00
    assert load_gold(cur, run_id) == (3, 0)
    by_tier = cur.execute(
        "SELECT c.loyalty_tier, SUM(f.net_sales), COUNT(*) FROM gold.fact_sales AS f "
        "JOIN gold.dim_customer AS c ON c.customer_key = f.customer_key GROUP BY c.loyalty_tier"
    ).fetchall()
    assert sorted(tuple(t) for t in by_tier) == [
        ("Silver", Decimal("6.00"), 1),
        ("Walk-in", Decimal("8.00"), 2),  # SO1 (4.00) and SO3 (4.00)
    ]
    walk_in_keys = cur.execute("SELECT DISTINCT customer_key FROM gold.fact_sales WHERE is_walk_in = 1")
    assert [k[0] for k in walk_in_keys.fetchall()] == [-1]
    share = cur.execute(
        "SELECT SUM(IIF(is_walk_in = 1, net_sales, 0)) / SUM(net_sales) FROM gold.fact_sales"
    ).fetchone()[0]
    assert round(share, 4) == Decimal("0.5714")  # 8.00 / 14.00


def test_walk_in_sales_need_the_walk_in_member_loaded_first(db):
    """Without gold.usp_load_dim_customer there is no walk-in member: the fact load stops, drops nothing."""
    cur, _, run_id = db
    cur.execute("EXEC gold.usp_load_dim_date '2026-11-28'")
    load_dim_store(cur, run_id)
    load_dim_product(cur, run_id)
    with pytest.raises(pyodbc.Error, match=r"customer 1\).*50102"):
        load_fact_sales(cur, run_id)


def test_a_late_customer_sale_keeps_its_key_when_the_crm_sends_the_customer(db):
    """The brief: "Sale kept, then linked to the right customer once they arrive", without touching the
    fact."""
    cur, make_file, run_id = db
    add_sale(cur, make_file, run_id, "SO2", customer_id="C9")
    load_gold(cur, run_id)
    key = line(cur, "SO2", "customer_key")[0]
    add_customer(cur, make_file, run_id, "C9", tier="Bronze")
    change_customer(cur, "2026-11-30", "C9")
    assert load_gold(cur, new_run(cur), "2026-11-30") == (0, 0)  # the fact is not touched
    customer = "FROM gold.dim_customer AS c WHERE c.customer_key = f.customer_key"
    assert line(
        cur, "SO2", f"customer_key, (SELECT loyalty_tier {customer}), (SELECT is_inferred {customer})"
    ) == (
        key,
        "Bronze",
        False,
    )


def test_a_correction_updates_the_line_in_place(db):
    """The brief: corrected order lines show the new quantity in a single row."""
    cur, _, run_id = db
    load_gold(cur, run_id)
    later = new_run(cur)
    cur.execute(
        "UPDATE silver.sales_line SET quantity = 5, landing_date = '2026-12-01', run_id = ? "
        "WHERE order_id = 'SO1'",
        later,
    )
    assert load_gold(cur, later, "2026-12-01") == (0, 1)
    assert cur.execute("SELECT COUNT(*) FROM gold.fact_sales").fetchone()[0] == 1
    assert line(cur) == (5, *dollars("10.00", "0.00", "10.00", "1.00", "5.00", "5.00"), False)
    assert line(cur, "SO1", "landing_date, updated_run_id") == (date(2026, 12, 1), later)


def test_a_correction_of_the_order_date_moves_the_line_to_that_days_versions(db):
    cur, _, run_id = db
    load_gold(cur, run_id)
    change_product(cur, "2026-11-29", unit_cost=Decimal("1.50"))
    load_gold(cur, new_run(cur), "2026-11-29")
    later = new_run(cur)
    cur.execute(
        "UPDATE silver.sales_line SET order_date = '2026-11-30', landing_date = '2026-12-01', run_id = ?",
        later,
    )
    assert load_gold(cur, later, "2026-12-01") == (0, 1)
    assert line(cur, "SO1", "date_key, unit_cost") == (20261130, Decimal("1.50"))


def test_a_second_load_with_nothing_new_writes_nothing(db):
    cur, _, run_id = db
    load_gold(cur, run_id)
    assert load_fact_sales(cur, new_run(cur)) == (0, 0)


def test_a_line_whose_dimension_is_not_loaded_stops_the_load_and_nothing_is_dropped(db):
    cur, make_file, run_id = db
    load_gold(cur, run_id)
    cur.execute(
        "INSERT silver.store (store_code, store_name, city, state, region, open_date, landing_date, file_id, "
        "source_row_num, run_id) VALUES ('STR013', 'BrightMart Denver', 'Denver', 'CO', 'West', "
        "'2026-11-30', '2026-11-30', ?, 1, ?)",
        make_file("store_master"),
        run_id,
    )
    later = new_run(cur)
    add_sale(cur, make_file, later, "SO2")
    cur.execute("UPDATE silver.sales_line SET store_code = 'STR013' WHERE order_id = 'SO2'")
    with pytest.raises(pyodbc.Error, match=r"store 1.*Load gold\.dim_date.*50102"):
        load_fact_sales(cur, later)  # dim_store not loaded with the new store


def test_a_load_without_a_run_is_refused(db):
    cur, _, _ = db
    with pytest.raises(pyodbc.Error, match="50101"):
        load_fact_sales(cur, None)


@pytest.mark.parametrize(
    "broken",
    [
        "net_sales = net_sales + 0.01",  # the amounts no longer add up
        "cost_of_sales = 0",
        "is_below_cost = 1",
        "customer_key = (SELECT MAX(customer_key) FROM gold.dim_customer)",  # a walk-in with a customer
        "is_walk_in = 0",  # a customer sale on the walk-in member
    ],
)
def test_the_amounts_and_the_walk_in_flag_cannot_disagree(db, broken):
    cur, make_file, run_id = db
    add_customer(cur, make_file, run_id, "C1")
    load_gold(cur, run_id)
    with pytest.raises(pyodbc.IntegrityError, match="CK_gold_fact_sales"):
        cur.execute(f"UPDATE gold.fact_sales SET {broken} WHERE order_id = 'SO1'")
