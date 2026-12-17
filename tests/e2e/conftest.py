"""Shared e2e fixtures: the real test database and the real dataset (Tasks 15, 17), and the row-rule helpers
(Tasks 19, 20): a seeded silver to check hand-made bronze rows against, and a stand-in silver loader."""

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
        for run_id in reversed(run_ids):  # newest first: a re-sent file points at an older run's file
            for table in BRONZE:
                cur.execute(f"DELETE bronze.{table} WHERE run_id = ?", run_id)
            cur.execute("DELETE audit.step_log WHERE run_id = ?", run_id)
            cur.execute(
                "DELETE audit.dq_error WHERE run_id = ? "
                "OR file_id IN (SELECT file_id FROM audit.file_log WHERE run_id = ?)",
                run_id,
                run_id,
            )
            cur.execute("DELETE audit.file_log WHERE run_id = ?", run_id)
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
# A stand-in silver loader, so the rules can be applied to the real dataset day by day.
# ------------------------------------------------------------------------------------------------------

# Silver load order within one business date (ADR 0012): what a row is checked against must load first.
SOURCE_ORDER = ["store_master", "erp_products", "crm_customers", "pos_sales", "returns"]
# source -> [(bronze table = clean view suffix, silver table, business key, silver columns from the view)]
LOADS = {
    "store_master": [
        (
            "store_master",
            "store",
            ["store_code"],
            ["store_code", "store_name", "city", "state", "region", "open_date"],
        )
    ],
    "erp_products": [  # the Categories sheet before the Products sheet of the same file
        ("erp_category", "category", ["category_code"], ["category_code", "category_name", "department"]),
        (
            "erp_product",
            "product",
            ["sku"],
            ["sku", "product_name", "category_code", "unit_cost", "list_price", "is_active"],
        ),
    ],
    "crm_customers": [
        (
            "crm_customer",
            "customer",
            ["customer_id"],
            [
                "customer_id",
                "first_name",
                "last_name",
                "email",
                "phone",
                "city",
                "state",
                "loyalty_tier",
                "updated_at_source",
            ],
        )
    ],
    "pos_sales": [
        (
            "pos_sales",
            "sales_line",
            ["order_id", "line_number"],
            [
                "order_id",
                "line_number",
                "order_date",
                "store_code",
                "customer_id",
                "product_sku",
                "quantity",
                "unit_price",
                "discount_pct",
                "payment_method",
            ],
        )
    ],
    "returns": [
        (
            "returns",
            "return_line",
            ["return_id"],
            ["return_id", "order_id", "line_number", "return_date", "quantity", "reason"],
        )
    ],
}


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


def load_valid_rows(cur, file_id: int, bronze: str, silver: str, key: list[str], columns: list[str]) -> None:
    """A stand-in for the silver load procedures (Task 22), so orphans can be checked on real data: the
    rows of one file with no REJECT in audit.dq_error go into silver, the last row per key wins, an existing
    key is replaced."""
    lineage = ["landing_date", "file_id", "source_row_num", "run_id"]
    # file_id is inlined, not a parameter: a parameterized SELECT INTO #temp drops the table at once
    file_id = int(file_id)
    cur.execute(
        f"SELECT v.* INTO #valid FROM (SELECT c.*, ROW_NUMBER() OVER (PARTITION BY {', '.join(key)} "
        f"ORDER BY c.source_row_num DESC) AS rn FROM silver.v_clean_{bronze} AS c "
        f"WHERE c.file_id = {file_id} "
        f"AND NOT EXISTS (SELECT 1 FROM audit.dq_error AS e WHERE e.file_id = {file_id} "
        f"AND e.table_name = '{bronze}' AND e.source_row_num = c.source_row_num "
        f"AND e.severity = 'REJECT')) AS v WHERE v.rn = 1"
    )
    on = " AND ".join(f"t.{k} = v.{k}" for k in key)
    cur.execute(f"DELETE t FROM silver.{silver} AS t JOIN #valid AS v ON {on}")
    cols = ", ".join(columns + lineage)
    cur.execute(f"INSERT silver.{silver} ({cols}) SELECT {cols} FROM #valid")
    cur.execute("DROP TABLE #valid")


def load_day_by_day(cur, run_ids: list[int]) -> tuple[collections.Counter, collections.Counter, dict]:
    """Every loaded file of the runs, by landing date and in SOURCE_ORDER: log its rejects and warnings to
    audit.dq_error (before the file is in silver, as the real load must), then load the rest.
    Returns (findings per (severity, rule) read back from dq_error, rows rejected / warned as the procedure
    counted them, seconds per bronze table and landing date)."""
    runs = ", ".join(str(int(r)) for r in run_ids)
    files = cur.execute(
        f"SELECT file_id, run_id, source_name, landing_date FROM audit.file_log "
        f"WHERE status = 'LOADED' AND run_id IN ({runs})"
    ).fetchall()
    files.sort(key=lambda f: (f.landing_date, SOURCE_ORDER.index(f.source_name), f.file_id))
    rows: collections.Counter = collections.Counter()
    timings = {}
    for f in files:
        for bronze, silver, key, columns in LOADS[f.source_name]:
            started = time.perf_counter()
            rejected, warned = log_row_rules(cur, f.file_id, bronze, f.run_id)
            timings[f"{bronze} {f.landing_date}"] = round(time.perf_counter() - started, 2)
            rows.update(rejected=rejected, warned=warned)
            load_valid_rows(cur, f.file_id, bronze, silver, key, columns)
    findings = collections.Counter(
        {
            (r.severity, r.rule_code): r.n
            for r in cur.execute(
                f"SELECT severity, rule_code, COUNT(*) AS n FROM audit.dq_error "
                f"WHERE run_id IN ({runs}) GROUP BY severity, rule_code"
            )
        }
    )
    return findings, rows, timings
