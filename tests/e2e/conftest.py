"""Shared e2e fixtures: the real test database and the real dataset (Tasks 15, 17), and the row-rule helpers
(Tasks 19, 20): a seeded silver to check hand-made bronze rows against, and the silver load day by day
(Task 22)."""

from __future__ import annotations

import collections
import shutil
import time
from pathlib import Path

import pytest

from brightmart.config import SettingsError, load_settings
from brightmart.contracts import load_contracts

CONTRACTS = load_contracts()
BRONZE = [
    "store_master",
    "erp_product",
    "erp_category",
    "crm_extract",
    "crm_customer",
    "pos_sales",
    "returns",
]
SILVER_TABLES = ["return_line", "sales_line", "customer", "product", "category", "store"]


def _real_dataset() -> list[tuple]:
    """(zone sub-path, file) of every file of the real dataset, read before the tests repoint DATA_ROOT."""
    try:
        root = load_settings().data_root
    except SettingsError:
        return []
    found = {}
    for zone in ("Archive", "Landing"):  # Landing wins: the same sub-path in both is the same file
        for source in CONTRACTS:
            for path in sorted((root / zone / source).rglob("*")):
                if path.is_file() and "__" not in path.stem and not path.name.endswith(".reason.txt"):
                    found[path.relative_to(root / zone)] = path
    return sorted(found.items())


DATASET = _real_dataset()
needs_dataset = pytest.mark.skipif(not DATASET, reason="no dataset under DATA_ROOT")


def copy_dataset(landing_root: Path) -> None:
    """A private copy of the real dataset in the temporary DATA_ROOT (tests never move the real files)."""
    for relative, path in DATASET:
        target = landing_root / "Landing" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


@pytest.fixture
def test_db(env, monkeypatch):
    """(connection, run_ids) on TEST_SQL_DATABASE; everything the listed runs wrote is deleted afterwards."""
    from brightmart.db import connect

    settings = load_settings()
    monkeypatch.setenv("SQL_DATABASE", settings.test_sql_database)
    conn = connect(settings, settings.test_sql_database)
    run_ids: list[int] = []
    yield conn, run_ids
    try:
        conn.rollback()
        cur = conn.cursor()
        # gold facts of every run first: a fact of an older run can point at a dimension row of a newer one;
        # returns before sales: a return of a newer run points at a sale line of an older one
        for run_id in run_ids:
            cur.execute("UPDATE gold.fact_returns SET updated_run_id = NULL WHERE updated_run_id = ?", run_id)
            cur.execute("DELETE gold.fact_returns WHERE inserted_run_id = ?", run_id)
        for run_id in run_ids:
            cur.execute("UPDATE gold.fact_sales SET updated_run_id = NULL WHERE updated_run_id = ?", run_id)
            cur.execute("DELETE gold.fact_sales WHERE inserted_run_id = ?", run_id)
        for run_id in reversed(run_ids):  # newest first: a re-sent file points at an older run's file
            for table in BRONZE:
                cur.execute(f"DELETE bronze.{table} WHERE run_id = ?", run_id)
            cur.execute("DELETE audit.step_log WHERE run_id = ?", run_id)
            for table in ("dq_score", "reconciliation", "gold_reconciliation"):
                cur.execute(f"DELETE audit.{table} WHERE run_id = ?", run_id)
            for table in ("silver_load", "dq_error"):
                cur.execute(
                    f"DELETE audit.{table} WHERE run_id = ? "
                    "OR file_id IN (SELECT file_id FROM audit.file_log WHERE run_id = ?)",
                    run_id,
                    run_id,
                )
            # silver rows a test committed (test_one_day runs whole days): of the run, or from its files
            for table in SILVER_TABLES:
                cur.execute(
                    f"DELETE silver.{table} WHERE run_id = ? "
                    "OR file_id IN (SELECT file_id FROM audit.file_log WHERE run_id = ?)",
                    run_id,
                    run_id,
                )
            cur.execute("DELETE audit.file_log WHERE run_id = ?", run_id)
            # gold dimensions point at the run that inserted / last updated a row
            cur.execute("UPDATE gold.dim_store SET updated_run_id = NULL WHERE updated_run_id = ?", run_id)
            cur.execute("DELETE gold.dim_store WHERE inserted_run_id = ?", run_id)
            cur.execute("UPDATE gold.dim_product SET updated_run_id = NULL WHERE updated_run_id = ?", run_id)
            cur.execute("DELETE gold.dim_product WHERE inserted_run_id = ?", run_id)
            cur.execute("UPDATE gold.dim_customer SET updated_run_id = NULL WHERE updated_run_id = ?", run_id)
            cur.execute("DELETE gold.dim_customer WHERE inserted_run_id = ?", run_id)
            cur.execute("DELETE audit.watermark WHERE last_run_id = ?", run_id)  # the gold loads' marks
            cur.execute("DELETE audit.alert_log WHERE run_id = ?", run_id)  # alerts raised after the run
            cur.execute("DELETE audit.etl_run WHERE run_id = ?", run_id)
        conn.commit()
    except Exception:
        conn.rollback()  # never leave a transaction open: it would block the next test
        raise
    finally:
        conn.close()


# ------------------------------------------------------------------------------------------------------
# Row rules (reject 207, warning 208): hand-made rows against a seeded silver.
# ------------------------------------------------------------------------------------------------------

# Bronze tables that have warning rules (silver.fn_warn_<bronze table>); every bronze table with data rows
# has reject rules (silver.fn_reject_<bronze table>).
WARN_TABLES = {"store_master", "crm_customer", "returns"}


@pytest.fixture
def db(env):
    """(cursor, make_file, run_id) inside one transaction that is always rolled back. Silver already holds
    store STR001, category BEV, product SKU-1, sale line SO1/1 with quantity 2 and return RT0 of 1 unit."""
    from brightmart.db import connect

    settings = load_settings()
    conn = connect(settings, settings.test_sql_database)
    cur = conn.cursor()
    try:
        run_id = cur.execute(
            "INSERT audit.etl_run (as_of_date, trigger_type, status) OUTPUT inserted.run_id "
            "VALUES ('2026-11-28', 'TEST', 'RUNNING')"
        ).fetchone()[0]

        def make_file(source: str = "pos_sales") -> int:
            return cur.execute(
                # file_hash must be unique: only one LOADED file per content hash
                "INSERT audit.file_log (run_id, source_name, file_name, relative_path, landing_date, "
                "file_hash, file_size_bytes, status) OUTPUT inserted.file_id "
                "VALUES (?, ?, 'f', 'x', '2026-11-28', "
                "LOWER(REPLACE(CONCAT(NEWID(), NEWID()), '-', '')), 1, 'LOADED')",
                run_id,
                source,
            ).fetchone()[0]

        seed = make_file()
        lineage = f"'2026-11-27', {seed}, 1, {run_id}"
        cols = "landing_date, file_id, source_row_num, run_id"
        cur.execute(
            f"INSERT silver.store (store_code, store_name, city, state, region, open_date, {cols}) "
            f"VALUES ('STR001', 'BrightMart A', 'Austin', 'TX', 'South', '2016-03-11', {lineage})"
        )
        cur.execute(
            f"INSERT silver.category (category_code, category_name, department, {cols}) "
            f"VALUES ('BEV', 'Beverages', 'Food', {lineage})"
        )
        cur.execute(
            "INSERT silver.product (sku, product_name, category_code, unit_cost, list_price, is_active, "
            f"{cols}) "
            f"VALUES ('SKU-1', 'Cola', 'BEV', 1.00, 2.00, 1, {lineage})"
        )
        cur.execute(
            "INSERT silver.sales_line (order_id, line_number, order_date, store_code, customer_id, "
            f"product_sku, quantity, unit_price, discount_pct, payment_method, {cols}) "
            f"VALUES ('SO1', 1, '2026-11-20', 'STR001', NULL, 'SKU-1', 2, 2.00, 0, 'Card', {lineage})"
        )
        cur.execute(
            "INSERT silver.return_line (return_id, order_id, line_number, return_date, quantity, reason, "
            f"{cols}) "
            f"VALUES ('RT0', 'SO1', 1, '2026-11-21', 1, 'Damaged', {lineage})"
        )
        yield cur, make_file, run_id
    finally:
        conn.rollback()  # never leave a transaction open: it would block the next test
        conn.close()


def insert_rows(db, bronze: str, rows: list[dict], source: str, file_id: int | None = None) -> int:
    """Insert rows as one bronze file (a new LOADED file, or the given one); returns its file_id."""
    cur, make_file, run_id = db
    file_id = file_id or make_file(source)
    for i, row in enumerate(rows, start=1):
        cur.execute(
            f"INSERT bronze.{bronze} (run_id, file_id, source_row_num, {', '.join(row)}) "
            f"VALUES (?, ?, ?, {', '.join('?' * len(row))})",
            run_id,
            file_id,
            i,
            *row.values(),
        )
    return file_id


def check_rows(db, bronze: str, rows: list[dict], source: str) -> tuple[list[set[str]], list[set[str]]]:
    """Insert rows as one bronze file; return (rejects, warnings): the rule codes per row, in row order."""
    cur = db[0]
    file_id = insert_rows(db, bronze, rows, source)
    found = {}
    for kind in ("reject", "warn"):
        found[kind] = [set() for _ in rows]
        if kind == "warn" and bronze not in WARN_TABLES:
            continue
        for r in cur.execute(f"SELECT source_row_num, rule_code FROM silver.fn_{kind}_{bronze}(?)", file_id):
            found[kind][r.source_row_num - 1].add(r.rule_code)
    return found["reject"], found["warn"]


# ------------------------------------------------------------------------------------------------------
# The silver load (Task 22, sql/silver/210): replay the real dataset into silver day by day.
# ------------------------------------------------------------------------------------------------------

# Silver load order within one business date (ADR 0012): what a row is checked against must load first.
SOURCE_ORDER = ["store_master", "erp_products", "crm_customers", "pos_sales", "returns"]
# source -> its bronze tables with data rows, in load order (the Categories sheet before the Products sheet)
SOURCE_TABLES = {
    "store_master": ["store_master"],
    "erp_products": ["erp_category", "erp_product"],
    "crm_customers": ["crm_customer"],
    "pos_sales": ["pos_sales"],
    "returns": ["returns"],
}
OUTCOMES = ["received", "rejected", "warned", "duplicate", "outdated", "inserted", "updated"]


def log_row_rules(cur, file_id: int, bronze: str, run_id: int) -> tuple[int, int]:
    """EXEC silver.usp_log_row_rules: write the file's findings for one bronze table to audit.dq_error.
    Returns (rows rejected, rows warned)."""
    return tuple(
        cur.execute(
            "SET NOCOUNT ON; DECLARE @rejected int, @warned int; "
            "EXEC silver.usp_log_row_rules ?, ?, ?, @rejected OUTPUT, @warned OUTPUT; "
            "SELECT @rejected, @warned",
            file_id,
            bronze,
            run_id,
        ).fetchone()
    )


def load_table(cur, file_id: int, bronze: str, run_id: int, log_rules: bool = True) -> dict[str, int]:
    """EXEC silver.usp_load_table: log the rules of one bronze table of one file, then load its rows into
    silver. Returns the row counts by outcome (OUTCOMES)."""
    row = cur.execute(
        "SET NOCOUNT ON; DECLARE @r int, @j int, @w int, @d int, @o int, @i int, @u int; "
        "EXEC silver.usp_load_table ?, ?, ?, ?, @r OUTPUT, @j OUTPUT, @w OUTPUT, @d OUTPUT, @o OUTPUT, "
        "@i OUTPUT, @u OUTPUT; SELECT @r, @j, @w, @d, @o, @i, @u",
        file_id,
        bronze,
        run_id,
        int(log_rules),
    ).fetchone()
    return dict(zip(OUTCOMES, row, strict=True))


def recheck_late_returns(cur, run_id: int) -> int:
    """EXEC silver.usp_recheck_late_returns: returns rejected as orphans whose sale has arrived since are
    checked again; returns how many now passed and were loaded."""
    return cur.execute(
        "SET NOCOUNT ON; DECLARE @n int; EXEC silver.usp_recheck_late_returns ?, @n OUTPUT; SELECT @n", run_id
    ).fetchone()[0]


def reconcile_run(cur, run_id: int) -> int:
    """EXEC audit.usp_reconcile_run: one audit.reconciliation row per source of the run; returns how many
    sources do not balance."""
    return cur.execute(
        "SET NOCOUNT ON; DECLARE @n int; EXEC audit.usp_reconcile_run ?, @n OUTPUT; SELECT @n", run_id
    ).fetchone()[0]


def score_run(cur, run_id: int, threshold: float = 0.95) -> int:
    """EXEC audit.usp_score_run: one audit.dq_score row per source of the run, from its reconciliation;
    returns how many sources score below the threshold."""
    return cur.execute(
        "SET NOCOUNT ON; DECLARE @n int; EXEC audit.usp_score_run ?, ?, @n OUTPUT; SELECT @n",
        run_id,
        threshold,
    ).fetchone()[0]


def reconcile_gold(cur, run_id: int) -> int:
    """EXEC audit.usp_reconcile_gold: one audit.gold_reconciliation row per check (gold against silver);
    returns how many checks differ."""
    return cur.execute(
        "SET NOCOUNT ON; DECLARE @n int; EXEC audit.usp_reconcile_gold ?, @n OUTPUT; SELECT @n", run_id
    ).fetchone()[0]


def load_dim_store(cur, run_id: int) -> tuple[int, int]:
    """gold.usp_load_dim_store for the run: (stores inserted, stores updated)."""
    return tuple(
        cur.execute(
            "SET NOCOUNT ON; DECLARE @i int, @u int; "
            "EXEC gold.usp_load_dim_store ?, @i OUTPUT, @u OUTPUT; SELECT @i, @u",
            run_id,
        ).fetchone()
    )


def load_dim_product(cur, run_id: int) -> tuple[int, int, int]:
    """gold.usp_load_dim_product for the run: (products inserted, new versions, versions updated in place)."""
    return tuple(
        cur.execute(
            "SET NOCOUNT ON; DECLARE @i int, @v int, @u int; "
            "EXEC gold.usp_load_dim_product ?, @i OUTPUT, @v OUTPUT, @u OUTPUT; SELECT @i, @v, @u",
            run_id,
        ).fetchone()
    )


def load_fact_sales(cur, run_id: int) -> tuple[int, int]:
    """gold.usp_load_fact_sales for the run: (sale lines inserted, sale lines updated)."""
    return tuple(
        cur.execute(
            "SET NOCOUNT ON; DECLARE @i int, @u int; "
            "EXEC gold.usp_load_fact_sales ?, @i OUTPUT, @u OUTPUT; SELECT @i, @u",
            run_id,
        ).fetchone()
    )


def load_fact_returns(cur, run_id: int) -> tuple[int, int]:
    """gold.usp_load_fact_returns for the run: (return lines inserted, return lines updated)."""
    return tuple(
        cur.execute(
            "SET NOCOUNT ON; DECLARE @i int, @u int; "
            "EXEC gold.usp_load_fact_returns ?, @i OUTPUT, @u OUTPUT; SELECT @i, @u",
            run_id,
        ).fetchone()
    )


CUSTOMER_LOAD = ["inserted", "new_versions", "updated", "inferred", "completed"]


def load_dim_customer(cur, run_id: int) -> dict[str, int]:
    """gold.usp_load_dim_customer for the run: its counts by CUSTOMER_LOAD name."""
    row = cur.execute(
        "SET NOCOUNT ON; DECLARE @i int, @v int, @u int, @f int, @c int; "
        "EXEC gold.usp_load_dim_customer ?, @i OUTPUT, @v OUTPUT, @u OUTPUT, @f OUTPUT, @c OUTPUT; "
        "SELECT @i, @v, @u, @f, @c",
        run_id,
    ).fetchone()
    return dict(zip(CUSTOMER_LOAD, row, strict=True))


def load_day_by_day(cur, run_ids: list[int], after_day=None) -> tuple[collections.Counter, dict, dict]:
    """Every loaded file of the runs into silver, by landing date and in SOURCE_ORDER, the way the pipeline
    does (transform.run_layers; tests that use this run the pipeline with bronze_only=True): per date the
    stores, products, customers and sales, then the late returns are checked
    again, then the day's returns. after_day(landing_date, run_id), if given, runs at the end of each date
    (the gold load's place in a run).
    Returns (findings per (severity, rule) read back from dq_error, row counts per bronze table by outcome
    plus "late_loaded" under "returns", seconds per bronze table and landing date)."""
    runs = ", ".join(str(int(r)) for r in run_ids)
    files = cur.execute(
        f"SELECT file_id, run_id, source_name, landing_date FROM audit.file_log "
        f"WHERE status = 'LOADED' AND run_id IN ({runs})"
    ).fetchall()
    files.sort(key=lambda f: (f.landing_date, SOURCE_ORDER.index(f.source_name), f.file_id))
    counts: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    timings = {}
    for landing_date in sorted({f.landing_date for f in files}):
        day = [f for f in files if f.landing_date == landing_date]
        rechecked = False
        for f in day + [None]:  # None: after the last file, if the day had no returns file
            if not rechecked and (f is None or f.source_name == "returns"):
                counts["returns"]["late_loaded"] += recheck_late_returns(cur, day[0].run_id)
                rechecked = True
            if f is None:
                break
            for bronze in SOURCE_TABLES[f.source_name]:
                started = time.perf_counter()
                counts[bronze].update(load_table(cur, f.file_id, bronze, f.run_id))
                timings[f"{bronze} {f.landing_date}"] = round(time.perf_counter() - started, 2)
        if after_day:
            after_day(landing_date, day[0].run_id)
    findings = collections.Counter(
        {
            (r.severity, r.rule_code): r.n
            for r in cur.execute(
                f"SELECT severity, rule_code, COUNT(*) AS n FROM audit.dq_error "
                f"WHERE run_id IN ({runs}) GROUP BY severity, rule_code"
            )
        }
    )
    return findings, dict(counts), timings
