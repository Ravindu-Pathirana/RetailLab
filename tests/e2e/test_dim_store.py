"""gold.dim_store, SCD Type 1 (Task 27, requirement 4.3, ADR 0020).

"A store rename shows the new name everywhere." gold.usp_load_dim_store copies new stores from silver.store
and overwrites changed ones in place: one row per store, the same store_key for ever, so every sale (old or
new) shows the store's current name. An unchanged store is not touched (4.6: only new and changed data).

Run locally: pytest -m e2e tests/e2e/test_dim_store.py
Each case runs in a transaction that is rolled back (fixture `db` in conftest.py); silver.store holds STR001
'BrightMart A', Austin TX, South, opened 2016-03-11. The real dataset (the STR005 rename and the new Denver
store on 30 Nov) is checked in tests/e2e/test_row_rules_real_data.py.
"""

from __future__ import annotations

from datetime import date

import pyodbc
import pytest

from tests.e2e.conftest import load_dim_store

pytestmark = pytest.mark.e2e

COLUMNS = "store_key, store_code, store_name, city, state, region, open_date, inserted_run_id, updated_run_id"


def new_run(cur) -> int:
    return cur.execute(
        "INSERT audit.etl_run (as_of_date, trigger_type, status) OUTPUT inserted.run_id "
        "VALUES ('2026-11-30', 'TEST', 'RUNNING')"
    ).fetchone()[0]


def stores(cur) -> dict[str, tuple]:
    rows = cur.execute(f"SELECT {COLUMNS} FROM gold.dim_store").fetchall()
    return {r.store_code: tuple(r) for r in rows}


def differences(cur) -> int:
    """Stores whose values in gold.dim_store differ from silver.store, case included (0 = in step)."""
    binary = "COLLATE Latin1_General_100_BIN2"
    cols = f"store_code, store_name {binary} AS store_name, city {binary} AS city, state, region, open_date"
    return cur.execute(
        f"SELECT COUNT(*) FROM (SELECT {cols}, source_row_hash FROM gold.dim_store "
        f"EXCEPT SELECT {cols}, row_hash FROM silver.store) AS x"
    ).fetchone()[0]


def add_store(cur, make_file, run_id, code: str, name: str = "BrightMart B") -> None:
    cur.execute(
        "INSERT silver.store (store_code, store_name, city, state, region, open_date, landing_date, file_id, "
        "source_row_num, run_id) VALUES (?, ?, 'Denver', 'CO', 'West', '2026-11-30', '2026-11-30', ?, 1, ?)",
        code,
        name,
        make_file("store_master"),
        run_id,
    )


def test_a_first_load_copies_every_store_from_silver(db):
    cur, _, run_id = db
    assert load_dim_store(cur, run_id) == (1, 0)
    _, *values = stores(cur)["STR001"]
    assert values == ["STR001", "BrightMart A", "Austin", "TX", "South", date(2016, 3, 11), run_id, None]
    assert differences(cur) == 0


def test_an_unchanged_store_is_not_touched(db):
    """A full store master comes again with the same values (11 of 12 stores on 30 Nov): no update."""
    cur, make_file, run_id = db
    load_dim_store(cur, run_id)
    before = stores(cur)
    # silver received the store again from a later file: new lineage, same values
    cur.execute(
        "UPDATE silver.store SET landing_date = '2026-11-30', file_id = ?, run_id = ?",
        make_file("store_master"),
        run_id,
    )
    assert load_dim_store(cur, new_run(cur)) == (0, 0)
    assert stores(cur) == before


def test_a_rename_overwrites_the_one_row_and_keeps_its_key(db):
    """The brief's case: STR005 'BrightMart Atlanta' -> 'BrightMart Atlanta Midtown'."""
    cur, _, run_id = db
    load_dim_store(cur, run_id)
    key = stores(cur)["STR001"][0]
    cur.execute("UPDATE silver.store SET store_name = 'BrightMart A Midtown' WHERE store_code = 'STR001'")
    later = new_run(cur)
    assert load_dim_store(cur, later) == (0, 1)
    assert stores(cur) == {
        "STR001": (
            key,
            "STR001",
            "BrightMart A Midtown",
            "Austin",
            "TX",
            "South",
            date(2016, 3, 11),
            run_id,
            later,
        )
    }
    assert cur.execute("SELECT updated_at FROM gold.dim_store").fetchone()[0] is not None


@pytest.mark.parametrize(
    "change",
    [
        "store_name = 'brightmart a'",  # a change of case only is a change
        "city = NULL",  # a missing city (a warning in silver) overwrites the old city
        "city = 'Dallas'",
        "state = 'NM'",
        "region = 'West'",  # the store's sales move to the new region, old ones too (Type 1)
        "open_date = '2016-03-12'",
    ],
)
def test_every_attribute_change_is_an_update(db, change):
    cur, _, run_id = db
    load_dim_store(cur, run_id)
    cur.execute(f"UPDATE silver.store SET {change} WHERE store_code = 'STR001'")
    assert differences(cur) == 1  # before the load
    assert load_dim_store(cur, new_run(cur)) == (0, 1)
    assert differences(cur) == 0


def test_a_new_store_gets_a_new_key_and_the_others_keep_theirs(db):
    """Denver (STR013) arrives in the 30 Nov store master."""
    cur, make_file, run_id = db
    load_dim_store(cur, run_id)
    before = stores(cur)
    later = new_run(cur)
    add_store(cur, make_file, later, "STR013", "BrightMart Denver")
    assert load_dim_store(cur, later) == (1, 0)
    after = stores(cur)
    assert after["STR001"] == before["STR001"]
    assert after["STR013"][0] > before["STR001"][0]
    assert after["STR013"][1:] == (
        "STR013",
        "BrightMart Denver",
        "Denver",
        "CO",
        "West",
        date(2026, 11, 30),
        later,
        None,
    )


def test_a_store_missing_from_silver_is_never_deleted(db):
    cur, _, run_id = db
    load_dim_store(cur, run_id)
    cur.execute("DELETE silver.store")
    assert load_dim_store(cur, new_run(cur)) == (0, 0)
    assert list(stores(cur)) == ["STR001"]


def test_a_load_without_a_run_is_refused(db):
    cur, _, _ = db
    with pytest.raises(pyodbc.Error, match="50071"):
        load_dim_store(cur, None)


def test_a_store_code_is_in_the_dimension_once(db):
    cur, _, run_id = db
    load_dim_store(cur, run_id)
    with pytest.raises(pyodbc.IntegrityError, match="UQ_gold_dim_store_code"):
        cur.execute(
            "INSERT gold.dim_store (store_code, store_name, state, region, open_date, source_row_hash, "
            "inserted_run_id) SELECT store_code, store_name, state, region, open_date, source_row_hash, "
            "inserted_run_id FROM gold.dim_store"
        )
