"""gold.dim_product, SCD Type 2 (Task 28, requirement 4.2, ADR 0021).

"Sales before and after a product's price or category change point to different product versions."
gold.usp_load_dim_product closes the current version the day before a change's landing date and opens a new
one on it. The first version of every product is valid from 1900-01-01: history starts at Day 0 and sales
dated earlier link to that version (the brief: "Do not invent earlier history").

Run locally: pytest -m e2e tests/e2e/test_dim_product.py
Each case runs in a transaction that is rolled back (fixture `db` in conftest.py); silver holds product SKU-1
'Cola' in BEV 'Beverages' (department 'Food'), unit cost 1.00, list price 2.00, active, landed 2026-11-27.
The real dataset (14 products changed on 29 Nov) is checked in tests/e2e/test_row_rules_real_data.py.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pyodbc
import pytest

from tests.e2e.conftest import load_dim_product
from tests.e2e.test_dim_store import new_run

pytestmark = pytest.mark.e2e

FIRST_DAY, OPEN_END = date(1900, 1, 1), date(9999, 12, 31)


def versions(cur, sku: str = "SKU-1") -> list[tuple]:
    """(version, name, category, category name, department, cost, price, active, from, to, current)."""
    rows = cur.execute(
        "SELECT version_number, product_name, category_code, category_name, department, unit_cost, "
        "list_price, is_active, valid_from, valid_to, is_current FROM gold.dim_product WHERE sku = ? "
        "ORDER BY version_number",
        sku,
    ).fetchall()
    return [tuple(r) for r in rows]


def change(cur, landing_date: str, sku: str = "SKU-1", **values) -> None:
    """silver.product after a later ERP file changed the product (what silver.usp_load_table does)."""
    sets = ", ".join(f"{column} = ?" for column in values)
    cur.execute(
        f"UPDATE silver.product SET {sets}, landing_date = ? WHERE sku = ?",
        *values.values(),
        landing_date,
        sku,
    )


def version_on(cur, order_date: str, sku: str = "SKU-1") -> list[int]:
    """The versions a sale of that day finds (the fact load's lookup): exactly one."""
    rows = cur.execute(
        "SELECT version_number FROM gold.dim_product WHERE sku = ? AND ? BETWEEN valid_from AND valid_to",
        sku,
        order_date,
    ).fetchall()
    return [r[0] for r in rows]


def add_category(cur, make_file, run_id, code: str = "SNK", name: str = "Snacks", department: str = "Food"):
    cur.execute(
        "INSERT silver.category (category_code, category_name, department, landing_date, file_id, "
        "source_row_num, run_id) VALUES (?, ?, ?, '2026-11-27', ?, 1, ?)",
        code,
        name,
        department,
        make_file("erp_products"),
        run_id,
    )


def test_the_first_version_is_valid_for_every_sale_before_day_0(db):
    cur, _, run_id = db
    assert load_dim_product(cur, run_id) == (1, 0, 0)
    assert versions(cur) == [
        (
            1,
            "Cola",
            "BEV",
            "Beverages",
            "Food",
            Decimal("1.00"),
            Decimal("2.00"),
            True,
            FIRST_DAY,
            OPEN_END,
            True,
        )
    ]
    assert version_on(cur, "2023-11-29") == [1]  # the first day of the sales history


def test_a_product_sent_again_unchanged_is_not_touched(db):
    cur, _, run_id = db
    load_dim_product(cur, run_id)
    before = versions(cur)
    assert load_dim_product(cur, new_run(cur)) == (0, 0, 0)
    assert versions(cur) == before


def test_a_price_change_closes_the_version_and_sales_on_each_side_find_their_own(db):
    """The brief: sales before and after a price change point to different product versions."""
    cur, _, run_id = db
    load_dim_product(cur, run_id)
    change(cur, "2026-11-29", unit_cost=Decimal("1.20"), list_price=Decimal("2.50"))
    assert load_dim_product(cur, new_run(cur)) == (0, 1, 0)
    old, new = versions(cur)
    assert old[5:] == (Decimal("1.00"), Decimal("2.00"), True, FIRST_DAY, date(2026, 11, 28), False)
    assert new[0] == 2 and new[5:] == (
        Decimal("1.20"),
        Decimal("2.50"),
        True,
        date(2026, 11, 29),
        OPEN_END,
        True,
    )
    assert [version_on(cur, d) for d in ("2024-06-01", "2026-11-28", "2026-11-29", "2026-12-04")] == [
        [1],
        [1],
        [2],
        [2],
    ]


@pytest.mark.parametrize(
    "values",
    [
        dict(product_name="COLA"),  # a change of case only is a change
        dict(unit_cost=Decimal("0.90")),
        dict(list_price=Decimal("2.10")),
        dict(is_active=0),  # a product deactivated: its later sales find the inactive version
        dict(category_code="SNK"),  # a category move
    ],
    ids=lambda v: next(iter(v)),
)
def test_every_tracked_attribute_makes_a_new_version(db, values):
    cur, make_file, run_id = db
    add_category(cur, make_file, run_id)
    load_dim_product(cur, run_id)
    change(cur, "2026-11-29", **values)
    assert load_dim_product(cur, new_run(cur)) == (0, 1, 0)
    assert [v[0] for v in versions(cur)] == [1, 2]


def test_a_category_move_takes_the_new_category_name_on_the_new_version_only(db):
    """Priya's question: margin by category, including products that moved category."""
    cur, make_file, run_id = db
    add_category(cur, make_file, run_id, "SNK", "Snacks", "Grocery")
    load_dim_product(cur, run_id)
    change(cur, "2026-11-29", category_code="SNK")
    load_dim_product(cur, new_run(cur))
    assert [v[2:5] for v in versions(cur)] == [("BEV", "Beverages", "Food"), ("SNK", "Snacks", "Grocery")]


def test_versions_follow_each_other_without_gap_or_overlap(db):
    """Three changes on three days, the last one back to the first values: still a new version."""
    cur, _, run_id = db
    load_dim_product(cur, run_id)
    for day, cost in (("2026-11-29", "1.10"), ("2026-12-01", "1.20"), ("2026-12-03", "1.00")):
        change(cur, day, unit_cost=Decimal(cost))
        assert load_dim_product(cur, new_run(cur)) == (0, 1, 0)
    found = versions(cur)
    assert [(v[0], v[5], v[8], v[9], v[10]) for v in found] == [
        (1, Decimal("1.00"), FIRST_DAY, date(2026, 11, 28), False),
        (2, Decimal("1.10"), date(2026, 11, 29), date(2026, 11, 30), False),
        (3, Decimal("1.20"), date(2026, 12, 1), date(2026, 12, 2), False),
        (4, Decimal("1.00"), date(2026, 12, 3), OPEN_END, True),
    ]
    assert [version_on(cur, d) for d in ("2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03")] == [
        [2],
        [3],
        [3],
        [4],
    ]


def test_a_second_change_on_the_same_landing_date_overwrites_that_days_version(db):
    """Reprocessing a file of the same day must not leave a version valid for zero days."""
    cur, _, run_id = db
    load_dim_product(cur, run_id)
    change(cur, "2026-11-29", unit_cost=Decimal("1.10"))
    load_dim_product(cur, new_run(cur))
    change(cur, "2026-11-29", unit_cost=Decimal("1.15"))
    assert load_dim_product(cur, new_run(cur)) == (0, 0, 1)
    assert [(v[0], v[5], v[8], v[9]) for v in versions(cur)] == [
        (1, Decimal("1.00"), FIRST_DAY, date(2026, 11, 28)),
        (2, Decimal("1.15"), date(2026, 11, 29), OPEN_END),
    ]


def test_a_category_renamed_is_overwritten_on_every_version_without_a_new_one(db):
    cur, _, run_id = db
    load_dim_product(cur, run_id)
    change(cur, "2026-11-29", unit_cost=Decimal("1.10"))
    load_dim_product(cur, new_run(cur))
    cur.execute("UPDATE silver.category SET category_name = 'Drinks', department = 'Fresh Food'")
    assert load_dim_product(cur, new_run(cur)) == (0, 0, 2)
    assert [v[2:5] for v in versions(cur)] == [("BEV", "Drinks", "Fresh Food")] * 2


def test_a_product_first_seen_later_is_valid_for_earlier_sales_too(db):
    """A sale that lands late, dated before the product's first ERP file, still finds it."""
    cur, make_file, run_id = db
    load_dim_product(cur, run_id)
    cur.execute(
        "INSERT silver.product (sku, product_name, category_code, unit_cost, list_price, is_active, "
        "landing_date, file_id, source_row_num, run_id) "
        "VALUES ('SKU-2', 'Lemonade', 'BEV', 0.80, 1.60, 1, '2026-11-29', ?, 1, ?)",
        make_file("erp_products"),
        run_id,
    )
    assert load_dim_product(cur, new_run(cur)) == (1, 0, 0)
    assert versions(cur, "SKU-2")[0][8:] == (FIRST_DAY, OPEN_END, True)
    assert version_on(cur, "2026-11-28", "SKU-2") == [1]


def test_a_product_missing_from_silver_is_never_deleted(db):
    cur, _, run_id = db
    load_dim_product(cur, run_id)
    cur.execute("DELETE silver.product")
    assert load_dim_product(cur, new_run(cur)) == (0, 0, 0)
    assert len(versions(cur)) == 1


def test_a_load_without_a_run_is_refused(db):
    cur, _, _ = db
    with pytest.raises(pyodbc.Error, match="50081"):
        load_dim_product(cur, None)


def test_a_sku_has_at_most_one_current_version(db):
    cur, _, run_id = db
    load_dim_product(cur, run_id)
    with pytest.raises(pyodbc.IntegrityError, match="UX_gold_dim_product_current"):
        cur.execute(
            "INSERT gold.dim_product (sku, version_number, product_name, category_code, category_name, "
            "department, unit_cost, list_price, is_active, valid_from, valid_to, is_current, "
            "source_row_hash, inserted_run_id) "
            "SELECT sku, 2, product_name, category_code, category_name, department, unit_cost, list_price, "
            "is_active, '2026-11-29', valid_to, 1, source_row_hash, inserted_run_id FROM gold.dim_product"
        )


def test_a_closed_version_cannot_stay_open_ended(db):
    cur, _, run_id = db
    load_dim_product(cur, run_id)
    with pytest.raises(pyodbc.IntegrityError, match="CK_gold_dim_product_current"):
        cur.execute("UPDATE gold.dim_product SET is_current = 0")
