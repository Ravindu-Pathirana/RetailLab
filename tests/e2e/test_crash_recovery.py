"""Recovery after a crash (Task 40, brief 2.3, ADR 0035), end to end on the fixture days.

"If SQL Server is stopped mid-run or the process is killed, a rerun finishes with no lost or duplicated data."

Each case runs Day 0 in a child process that dies at one point (tests/crash.py: os._exit, like a process
killed from Task Manager; or every session of the process killed on the server, as SQL Server stopping does
to its clients). Then `run-all` is run once, as the next morning's job would, and the whole warehouse must be
exactly what two days that never crashed give: every file once in bronze and in Archive, the same silver
rows and findings, the same gold history and totals, no run left RUNNING.

Run locally (SQL Server needed, not in CI): pytest -m e2e tests/e2e/test_crash_recovery.py
"""

from __future__ import annotations

import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from brightmart import pipeline
from brightmart.cli import main
from tests.crash import CRASH_EXIT
from tests.e2e.test_one_day import _land_fixtures, calendar_kept  # noqa: F401 (calendar_kept: a fixture)

pytestmark = pytest.mark.e2e

REPO = Path(__file__).resolve().parents[2]
BRONZE = (
    "store_master",
    "erp_category",
    "erp_product",
    "crm_extract",
    "crm_customer",
    "pos_sales",
    "returns",
)


# Day 0 + Day 1 of the fixtures, run once with no crash (the [None] case below proves it). Every crash case
# must end with exactly this: nothing lost, nothing twice, the same history.
CLEAN = {
    "bronze": [
        ("crm_customer", "customers_20261127.json", 3),
        ("crm_customer", "customers_20261128.json", 2),
        ("crm_extract", "customers_20261127.json", 1),
        ("crm_extract", "customers_20261128.json", 1),
        ("erp_category", "products_20261127.xlsx", 2),
        ("erp_product", "products_20261127.xlsx", 4),
        ("pos_sales", "sales_20261128.csv", 3),
        ("pos_sales", "sales_history_20231129_20261127.csv", 6),
        ("returns", "returns_20261128.json", 1),
        ("returns", "returns_history_20261127.json", 2),
        ("store_master", "stores_20261127.csv", 3),
    ],
    "files": [
        ("crm_customers", "customers_20261127.json", 4),
        ("crm_customers", "customers_20261128.json", 3),
        ("erp_products", "products_20261127.xlsx", 6),
        ("pos_sales", "sales_20261128.csv", 3),
        ("pos_sales", "sales_history_20231129_20261127.csv", 6),
        ("returns", "returns_20261128.json", 1),
        ("returns", "returns_history_20261127.json", 2),
        ("store_master", "stores_20261127.csv", 3),
    ],
    "silver": {  # rows, and a checksum of their row_hash (same values)
        "store": (3, 1219819643),
        "category": (2, -925776691),
        "product": (3, -725003289),
        "customer": (3, -994384156),
        "sales_line": (5, 978423794),
        "return_line": (2, -1703422848),
    },
    "findings": [
        ("CUSTOMER_CITY_MISSING", 2),
        ("RETURN_DATE_INVALID", 1),
        ("RETURN_ORDER_ORPHAN", 1),
        ("SALES_DATE_INVALID", 2),
        ("SALES_QTY_MISSING", 1),
        ("SALES_QTY_NOT_POSITIVE", 2),
        ("STORE_CITY_MISSING", 1),
    ],
    "customers": [  # C002's Day 0 version (Silver) must survive: a crash may not merge two days
        ("C001", 1, "Gold", date(1900, 1, 1), date(9999, 12, 31)),
        ("C002", 1, "Silver", date(1900, 1, 1), date(2026, 11, 27)),
        ("C002", 2, "Gold", date(2026, 11, 28), date(9999, 12, 31)),
        ("C999", 1, "Bronze", date(1900, 1, 1), date(9999, 12, 31)),
        ("WALK-IN", 1, "Walk-in", date(1900, 1, 1), date(9999, 12, 31)),
    ],
    "products": [
        ("SKU-1", 1, date(1900, 1, 1)),
        ("SKU-2", 1, date(1900, 1, 1)),
        ("SKU-3", 1, date(1900, 1, 1)),
    ],
    "stores": [
        ("STR001", "BrightMart Minneapolis"),
        ("STR002", "BrightMart Milwaukee"),
        ("STR003", "BrightMart Denver"),
    ],
    "facts": (5, Decimal("57.18"), 2, Decimal("6.65")),
    "on_disk": {
        "Landing": [],
        "Archive": [
            "crm_customers/2026/11/27/customers_20261127.json",
            "crm_customers/2026/11/28/customers_20261128.json",
            "erp_products/2026/11/27/products_20261127.xlsx",
            "pos_sales/2026/11/27/sales_history_20231129_20261127.csv",
            "pos_sales/2026/11/28/sales_20261128.csv",
            "returns/2026/11/27/returns_history_20261127.json",
            "returns/2026/11/28/returns_20261128.json",
            "store_master/2026/11/27/stores_20261127.csv",
            "store_master/2026/11/28/stores_20261128.csv",
        ],
        "Rejected": [
            "returns/2026/11/28/returns 20261128 (copy).json",
            "returns/2026/11/28/returns 20261128 (copy).json.reason.txt",
        ],
    },
}


def _rows(conn, sql: str, *params) -> list[tuple]:
    found = [tuple(r) for r in conn.cursor().execute(sql, *params).fetchall()]
    conn.commit()
    return found


def fingerprint(conn, root: Path) -> dict:
    """Everything a crash could lose or duplicate, in a form two warehouses can be compared by."""
    # rows per bronze table per file, by file name (file_ids differ from run to run)
    bronze = _rows(
        conn,
        " UNION ALL ".join(
            f"SELECT '{t}', f.file_name, COUNT(*) FROM bronze.{t} AS b JOIN audit.file_log AS f "
            f"ON f.file_id = b.file_id GROUP BY f.file_name"
            for t in BRONZE
        )
        + " ORDER BY 1, 2",
    )
    files = _rows(
        conn,
        "SELECT source_name, file_name, rows_read FROM audit.file_log WHERE status = 'LOADED' "
        "ORDER BY source_name, file_name",
    )
    silver = {
        t: _rows(conn, f"SELECT COUNT(*), CHECKSUM_AGG(CHECKSUM(row_hash)) FROM silver.{t}")[0]
        for t in ("store", "category", "product", "customer", "sales_line", "return_line")
    }
    findings = _rows(
        conn, "SELECT rule_code, COUNT(*) FROM audit.dq_error GROUP BY rule_code ORDER BY rule_code"
    )
    customers = _rows(
        conn,
        "SELECT customer_id, version_number, loyalty_tier, valid_from, valid_to FROM gold.dim_customer "
        "ORDER BY customer_id, version_number",
    )
    products = _rows(conn, "SELECT sku, version_number, valid_from FROM gold.dim_product ORDER BY 1, 2")
    stores = _rows(conn, "SELECT store_code, store_name FROM gold.dim_store ORDER BY 1")
    facts = _rows(
        conn,
        "SELECT (SELECT COUNT(*) FROM gold.fact_sales), (SELECT SUM(net_sales) FROM gold.fact_sales), "
        "(SELECT COUNT(*) FROM gold.fact_returns), (SELECT SUM(returned_value) FROM gold.fact_returns)",
    )[0]
    on_disk = {
        zone: sorted(p.relative_to(root / zone).as_posix() for p in (root / zone).rglob("*") if p.is_file())
        for zone in ("Landing", "Archive", "Rejected")
    }
    return dict(
        bronze=bronze, files=files, silver=silver, findings=findings, customers=customers, products=products,
        stores=stores, facts=facts, on_disk=on_disk,
    )  # fmt: skip


def _new_runs(conn, run_ids: list[int], since: int) -> list[int]:
    found = [
        r for (r,) in _rows(conn, "SELECT run_id FROM audit.etl_run WHERE run_id > ? ORDER BY run_id", since)
    ]
    run_ids.extend(r for r in found if r not in run_ids)  # test_db deletes everything they wrote
    return found


def _last_run(conn) -> int:
    return _rows(conn, "SELECT ISNULL(MAX(run_id), 0) FROM audit.etl_run")[0][0]


def _crash(point: str, *cli_args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "tests.crash", point, *cli_args],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
    )


@pytest.mark.parametrize("point", [None, "bronze", "move", "silver", "gold", "checks", "server_gone"])
def test_a_crash_on_day_0_then_one_run_all_gives_the_same_warehouse(calendar_kept, test_db, env, point):  # noqa: F811
    conn, run_ids = test_db
    _land_fixtures(env / "Landing")
    start = _last_run(conn)

    if point is not None:
        crashed = _crash(point, "run", "--as-of", "2026-11-27", "--trigger", "TEST")
        # killed: the crash exit code; SQL Server gone: the process sees its connections fail and exits 1
        assert crashed.returncode == (pipeline.EXIT_FAILED if point == "server_gone" else CRASH_EXIT), (
            crashed.stderr[-2000:]
        )
        (crashed_run,) = _new_runs(conn, run_ids, start)
        # its run row is left RUNNING (killed) or could not be closed (server gone)
        assert _rows(conn, "SELECT status FROM audit.etl_run WHERE run_id = ?", crashed_run) == [("RUNNING",)]

    # the next morning: one run-all (the Agent job's --catch-up does the same)
    assert main(["run-all", "--trigger", "TEST"]) == pipeline.EXIT_OK
    runs = _new_runs(conn, run_ids, start)

    assert fingerprint(conn, env) == CLEAN
    in_runs = ", ".join(map(str, runs))
    statuses = _rows(
        conn, f"SELECT run_id, status, message FROM audit.etl_run WHERE run_id IN ({in_runs}) ORDER BY run_id"
    )
    assert [s for _, s, _ in statuses] == (["FAILED"] if point else []) + ["SUCCEEDED", "SUCCEEDED"]
    if point:  # closed by the next run, and Day 0 was run again before Day 1
        assert statuses[0][2].startswith("Abandoned: the process ended before the run finished")
        reruns = _rows(
            conn, "SELECT as_of_date FROM audit.etl_run WHERE run_id IN (?, ?) ORDER BY run_id", *runs[1:]
        )
        assert [d for (d,) in reruns] == [date(2026, 11, 27), date(2026, 11, 28)]
    assert _rows(conn, "SELECT COUNT(*) FROM audit.step_log WHERE status = 'RUNNING'") == [(0,)]
    # every check of the last run passed: silver balances, gold equals silver
    assert main(["check-counts"]) == pipeline.EXIT_OK
