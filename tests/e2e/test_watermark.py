"""Incremental gold loads with watermarks (Task 33, requirements 4.4 and 4.6, ADR 0026).

"Each daily run processes only new and changed data": gold.usp_load_fact_sales, gold.usp_load_fact_returns and
the placeholder step of gold.usp_load_dim_customer read only the silver rows written by runs after their
watermark (audit.watermark, silver run_id), and move the mark in the same transaction. Corrections and late
returns are found because silver stamps every row it inserts or updates with its run.

Run locally: pytest -m e2e tests/e2e/test_watermark.py
Each case runs in a transaction that is rolled back (fixture `db` in conftest.py): silver holds the walk-in
sale SO1/1 of 2026-11-20 and its return RT0, written by the fixture's run.
"""

from __future__ import annotations

from datetime import date

import pyodbc
import pytest

from tests.e2e.conftest import load_dim_product, load_dim_store, load_fact_returns, load_fact_sales
from tests.e2e.test_dim_store import new_run
from tests.e2e.test_fact_sales import add_sale

pytestmark = pytest.mark.e2e


def customers(cur, run_id: int) -> tuple[int, int]:
    """gold.usp_load_dim_customer: (placeholders made, sale lines read)."""
    return tuple(
        cur.execute(
            "SET NOCOUNT ON; DECLARE @inferred int, @read int; EXEC gold.usp_load_dim_customer ?, "
            "@rows_inferred = @inferred OUTPUT, @rows_read = @read OUTPUT; SELECT @inferred, @read",
            run_id,
        ).fetchone()
    )


def sales(cur, run_id: int, as_of: str = "2026-11-28") -> tuple[int, int, int]:
    """The dimensions, then gold.usp_load_fact_sales: (inserted, updated, silver lines read)."""
    cur.execute("EXEC gold.usp_load_dim_date ?", as_of)
    load_dim_store(cur, run_id)
    load_dim_product(cur, run_id)
    customers(cur, run_id)
    return tuple(
        cur.execute(
            "SET NOCOUNT ON; DECLARE @i int, @u int, @r int; "
            "EXEC gold.usp_load_fact_sales ?, @i OUTPUT, @u OUTPUT, @r OUTPUT; SELECT @i, @u, @r",
            run_id,
        ).fetchone()
    )


def returns(cur, run_id: int) -> tuple[int, int, int]:
    """gold.usp_load_fact_returns: (inserted, updated, silver return lines read)."""
    return tuple(
        cur.execute(
            "SET NOCOUNT ON; DECLARE @i int, @u int, @r int; "
            "EXEC gold.usp_load_fact_returns ?, @i OUTPUT, @u OUTPUT, @r OUTPUT; SELECT @i, @u, @r",
            run_id,
        ).fetchone()
    )


def marks(cur) -> dict[str, tuple]:
    return {
        r.process_name: (r.last_run_id, r.last_landing_date, r.rows_read)
        for r in cur.execute(
            "SELECT process_name, last_run_id, last_landing_date, rows_read FROM audit.watermark"
        )
    }


def test_each_load_records_its_watermark_the_run_its_date_and_the_rows_it_read(db):
    cur, _, run_id = db
    sales(cur, run_id)
    returns(cur, run_id)
    day = date(2026, 11, 28)  # as_of_date of the fixture's run
    assert marks(cur) == {
        "gold.dim_customer": (run_id, day, 0),  # SO1 is a walk-in sale: no customer id to read
        "gold.fact_sales": (run_id, day, 1),
        "gold.fact_returns": (run_id, day, 1),
    }


def test_the_sales_fact_reads_only_the_lines_written_since_its_last_load(db):
    cur, make_file, run_id = db
    assert sales(cur, run_id) == (1, 0, 1)
    assert sales(cur, new_run(cur)) == (0, 0, 0)  # nothing new: nothing read
    later = new_run(cur)
    add_sale(cur, make_file, later, "SO2")
    assert sales(cur, later) == (1, 0, 1)  # only SO2, not SO1


def test_a_correction_is_read_and_updated_a_line_written_again_unchanged_is_read_only(db):
    cur, _, run_id = db
    sales(cur, run_id)
    later = new_run(cur)
    cur.execute("UPDATE silver.sales_line SET quantity = 5, landing_date = '2026-12-01', run_id = ?", later)
    assert sales(cur, later, "2026-12-01") == (0, 1, 1)
    again = new_run(cur)
    cur.execute("UPDATE silver.sales_line SET run_id = ?", again)  # same values, a newer run
    assert sales(cur, again, "2026-12-01") == (0, 0, 1)


def test_a_late_return_is_found_by_its_run_although_its_file_is_older(db):
    """A late return (RETURN_ORDER_ORPHAN re-checked after its sale arrived) keeps the file_id of its old
    file: a watermark on file_id would miss it, the run finds it."""
    cur, make_file, run_id = db
    old_file = make_file("returns")
    add_sale(cur, make_file, run_id, "SO2")  # a newer file, loaded by the first run
    sales(cur, run_id)
    returns(cur, run_id)
    newest_loaded = cur.execute("SELECT MAX(file_id) FROM silver.sales_line").fetchone()[0]
    later = new_run(cur)
    cur.execute(
        "INSERT silver.return_line (return_id, order_id, line_number, return_date, quantity, reason, "
        "landing_date, file_id, source_row_num, run_id) "
        "VALUES ('RT2', 'SO2', 1, '2026-11-28', 1, 'Damaged', '2026-11-28', ?, 1, ?)",
        old_file,
        later,
    )
    assert old_file < newest_loaded
    sales(cur, later)
    assert returns(cur, later) == (1, 0, 1)


def test_the_customer_load_reads_only_the_new_sale_lines_for_placeholders(db):
    cur, make_file, run_id = db
    assert customers(cur, run_id) == (0, 0)
    later = new_run(cur)
    add_sale(cur, make_file, later, "SO2", customer_id="C9")
    assert customers(cur, later) == (1, 1)  # a placeholder for C9
    assert customers(cur, new_run(cur)) == (0, 0)


def test_a_run_older_than_the_watermark_is_refused(db):
    """Its rows were loaded already; moving the mark back would read them again."""
    cur, _, run_id = db
    later = new_run(cur)
    sales(cur, later)
    with pytest.raises(pyodbc.Error, match=r"older than the watermark of gold\.fact_sales.*50013"):
        load_fact_sales(cur, run_id)


def test_returns_of_a_run_the_sales_fact_has_not_loaded_are_refused(db):
    cur, _, run_id = db
    sales(cur, run_id)
    with pytest.raises(pyodbc.Error, match="50113"):
        load_fact_returns(cur, new_run(cur))
