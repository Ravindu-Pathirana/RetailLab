"""Gold against silver (Task 34, requirement 4.7, ADR 0027): "Total net sales in the warehouse equal the
cleaned data to the cent."

audit.usp_reconcile_gold writes one audit.gold_reconciliation row per check (silver value, gold value,
difference) and returns how many checks differ; audit.v_sales_reconciliation_by_month shows in which order
month a difference is.

Run locally: pytest -m e2e tests/e2e/test_gold_reconciliation.py
Each case runs in a transaction that is rolled back (fixture `db` in conftest.py): silver holds the walk-in
sale SO1/1 of 2026-11-20 (2 x 2.00, net 4.00) and its return RT0 of 1 unit (returned value 2.00). The real
dataset is checked in tests/e2e/test_row_rules_real_data.py.
"""

from __future__ import annotations

from decimal import Decimal

import pyodbc
import pytest

from tests.e2e.conftest import reconcile_gold
from tests.e2e.test_dim_store import new_run
from tests.e2e.test_fact_returns import load_all
from tests.e2e.test_fact_sales import add_sale

pytestmark = pytest.mark.e2e

CHECKS = [
    "returns_lines",
    "returns_lines_not_matching",
    "returns_quantity",
    "returns_returned_value",
    "sales_lines",
    "sales_lines_not_matching",
    "sales_net_sales",
    "sales_quantity",
    "sales_walk_in_net_sales",
]


def checks(cur, run_id: int) -> dict[str, tuple]:
    """check_name -> (silver value, gold value, difference, balanced)."""
    return {
        r.check_name: (r.silver_value, r.gold_value, r.difference, r.is_balanced)
        for r in cur.execute(
            "SELECT check_name, silver_value, gold_value, difference, is_balanced "
            "FROM audit.gold_reconciliation WHERE run_id = ?",
            run_id,
        )
    }


def differences(cur, run_id: int) -> dict[str, tuple]:
    """Only the checks that differ: check_name -> (silver value, gold value)."""
    return {name: (silver, gold) for name, (silver, gold, _, ok) in checks(cur, run_id).items() if not ok}


def d(value: str) -> Decimal:
    return Decimal(value)


def test_after_a_full_load_gold_equals_silver_on_every_check(db):
    cur, _, run_id = db
    load_all(cur, run_id)
    assert reconcile_gold(cur, run_id) == 0
    found = checks(cur, run_id)
    assert sorted(found) == CHECKS
    assert found["sales_net_sales"] == (d("4.00"), d("4.00"), d("0.00"), True)
    assert found["sales_walk_in_net_sales"] == (d("4.00"), d("4.00"), d("0.00"), True)
    assert found["returns_returned_value"] == (d("2.00"), d("2.00"), d("0.00"), True)
    assert found["sales_lines_not_matching"] == (d("0"), d("0"), d("0"), True)


def test_a_sale_line_not_loaded_into_gold_shows_in_the_counts_the_total_and_the_line_check(db):
    cur, make_file, run_id = db
    load_all(cur, run_id)
    add_sale(cur, make_file, new_run(cur), "SO2", quantity=3)  # in silver, gold not loaded yet: 6.00
    assert reconcile_gold(cur, run_id) == 5
    assert differences(cur, run_id) == {
        "sales_lines": (d("2"), d("1")),
        "sales_quantity": (d("5"), d("2")),
        "sales_net_sales": (d("10.00"), d("4.00")),
        "sales_walk_in_net_sales": (d("10.00"), d("4.00")),
        "sales_lines_not_matching": (d("0"), d("1")),
    }


def test_a_line_one_cent_off_is_found(db):
    """To the cent: a gold line whose net sales differ by 0.01 (its other amounts kept consistent)."""
    cur, _, run_id = db
    load_all(cur, run_id)
    cur.execute(
        "UPDATE gold.fact_sales SET net_sales = net_sales + 0.01, discount_amount = discount_amount - 0.01, "
        "gross_margin = gross_margin + 0.01"
    )
    assert reconcile_gold(cur, run_id) == 3
    found = checks(cur, run_id)
    assert found["sales_net_sales"][2] == d("0.01")
    assert differences(cur, run_id) == {
        "sales_net_sales": (d("4.00"), d("4.01")),
        "sales_walk_in_net_sales": (d("4.00"), d("4.01")),
        "sales_lines_not_matching": (d("0"), d("1")),
    }


def test_differences_that_cancel_out_in_the_total_are_still_found(db):
    """One line a cent too high, another a cent too low: the totals agree, the line check does not."""
    cur, make_file, run_id = db
    add_sale(cur, make_file, run_id, "SO2", quantity=3)
    load_all(cur, run_id)
    for order_id, cent in (("SO1", "0.01"), ("SO2", "-0.01")):
        cur.execute(
            "UPDATE gold.fact_sales SET net_sales = net_sales + ?, discount_amount = discount_amount - ?, "
            "gross_margin = gross_margin + ? WHERE order_id = ?",
            d(cent),
            d(cent),
            d(cent),
            order_id,
        )
    assert reconcile_gold(cur, run_id) == 1
    assert differences(cur, run_id) == {"sales_lines_not_matching": (d("0"), d("2"))}


def test_a_returned_value_one_cent_off_is_found(db):
    cur, _, run_id = db
    load_all(cur, run_id)
    cur.execute("UPDATE gold.fact_returns SET returned_value = returned_value + 0.01")
    assert reconcile_gold(cur, run_id) == 2
    assert differences(cur, run_id) == {
        "returns_returned_value": (d("2.00"), d("2.01")),
        "returns_lines_not_matching": (d("0"), d("1")),
    }


def test_a_correction_not_copied_to_gold_is_found_by_its_row_hash(db):
    """A payment-method correction changes no amount: only the row hash shows it."""
    cur, _, run_id = db
    load_all(cur, run_id)
    cur.execute("UPDATE silver.sales_line SET payment_method = 'Cash', run_id = ?", new_run(cur))
    assert reconcile_gold(cur, run_id) == 1
    assert differences(cur, run_id) == {"sales_lines_not_matching": (d("0"), d("1"))}


def test_reconciling_again_replaces_the_runs_rows(db):
    cur, make_file, run_id = db
    load_all(cur, run_id)
    reconcile_gold(cur, run_id)
    later = new_run(cur)
    add_sale(cur, make_file, later, "SO2")
    load_all(cur, later)
    assert reconcile_gold(cur, run_id) == 0
    assert len(checks(cur, run_id)) == len(CHECKS)
    assert checks(cur, run_id)["sales_lines"][:2] == (d("2"), d("2"))


def test_the_month_view_shows_where_a_difference_is(db):
    cur, make_file, run_id = db
    load_all(cur, run_id)
    add_sale(cur, make_file, new_run(cur), "SO2", order_date="2026-12-02")  # not in gold yet
    months = cur.execute(
        "SELECT year_month, silver_lines, gold_lines, silver_net_sales, gold_net_sales, difference, "
        "is_balanced FROM audit.v_sales_reconciliation_by_month ORDER BY year_month"
    ).fetchall()
    assert [tuple(m) for m in months] == [
        (202611, 1, 1, d("4.00"), d("4.00"), d("0.00"), True),
        (202612, 1, 0, d("2.00"), d("0.00"), d("-2.00"), False),
    ]


def test_an_unknown_run_is_refused(db):
    cur, _, _ = db
    with pytest.raises(pyodbc.Error, match="50121"):
        reconcile_gold(cur, -1)
