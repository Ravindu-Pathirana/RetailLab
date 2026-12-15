"""End-to-end: Day 0 then Day 1 through the real CLI, against the TEST database (brief 8.3).

"At least one test runs a full day end to end against a test database." This one runs two: the
hand-made files in tests/fixtures/landing (every source, a few rows each, with messy values) are
copied into a temporary DATA_ROOT, then

    python -m brightmart run --as-of 2026-11-27     (Day 0: 5 files)
    python -m brightmart run --as-of 2026-11-28     (Day 1: a delta, drift, a re-sent and a misnamed file)

and checks what the brief checks: files in Archive or Rejected (nothing lost), row counts in bronze =
rows in the files, messy values kept as delivered, schema drift logged, every run/step/file in the audit
trail, and a rerun changes nothing. Bronze is as far as the pipeline goes today; silver and gold
assertions are added here as those layers are built.

Run locally (SQL Server needed, not in CI): pytest -m e2e tests/e2e/test_one_day.py
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from brightmart.checks.row_counts import check_loaded_files
from brightmart.cli import main
from brightmart.config import load_settings
from brightmart.contracts import load_contracts

pytestmark = pytest.mark.e2e

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "landing"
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


def _land_fixtures(landing: Path) -> None:
    """Copy the hand-made files, and write the Day 0 workbook (kept out of git as a binary)."""
    shutil.copytree(FIXTURES, landing, dirs_exist_ok=True)
    from openpyxl import Workbook

    wb = Workbook()
    products = wb.active
    products.title = "Products"
    products.append(CONTRACTS["erp_products"].required_columns["Products"])
    for row in (
        ["SKU-1", "Green Tea", "BEV", "1.20", "3.50", "Y"],
        ["SKU-2", "Olive Oil", "PAN", "6.00", "12.50", "Y"],
        ["SKU-3", "  Rice 1kg", "pan", "1.50", "4.00", "N"],
        ["SKU-1", "Green Tea", "BEV", "1.20", "3.50", "Y"],  # listed twice
    ):
        products.append(row)
    categories = wb.create_sheet("Categories")
    categories.append(CONTRACTS["erp_products"].required_columns["Categories"])
    categories.append(["BEV", "Beverages", "Food"])
    categories.append(["PAN", "Pantry", "Food"])
    folder = landing / "erp_products" / "2026" / "11" / "27"
    folder.mkdir(parents=True, exist_ok=True)
    wb.save(folder / "products_20261127.xlsx")


@pytest.fixture
def test_db(env, monkeypatch):
    from brightmart.db import connect

    settings = load_settings()
    monkeypatch.setenv("SQL_DATABASE", settings.test_sql_database)  # the CLI runs against the test db
    conn = connect(settings, settings.test_sql_database)
    first_run = conn.cursor().execute("SELECT ISNULL(MAX(run_id), 0) FROM audit.etl_run").fetchone()[0]
    yield conn, first_run
    try:
        conn.rollback()
        cur = conn.cursor()
        run_ids = [r[0] for r in cur.execute("SELECT run_id FROM audit.etl_run WHERE run_id > ?", first_run)]
        for run_id in sorted(run_ids, reverse=True):  # newest first: a re-sent file points at an older run
            for table in BRONZE:
                cur.execute(f"DELETE bronze.{table} WHERE run_id = ?", run_id)
            cur.execute("DELETE audit.step_log WHERE run_id = ?", run_id)
            cur.execute("DELETE audit.file_log WHERE run_id = ?", run_id)
            cur.execute("DELETE audit.etl_run WHERE run_id = ?", run_id)
        conn.commit()
    except Exception:
        conn.rollback()  # never leave a transaction open: it would block the next test
        raise
    finally:
        conn.close()


def _rows(conn, sql, *params):
    cursor = conn.cursor().execute(sql, *params)
    names = [c[0] for c in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def _bronze_total(conn, first_run):
    union = " UNION ALL ".join(f"SELECT COUNT(*) AS n FROM bronze.{t} WHERE run_id > ?" for t in BRONZE)
    return (
        conn.cursor().execute(f"SELECT SUM(n) FROM ({union}) AS x", *[first_run] * len(BRONZE)).fetchone()[0]
    )


def test_day_0_then_day_1_end_to_end(test_db, env):
    conn, first_run = test_db
    _land_fixtures(env / "Landing")

    assert main(["run", "--as-of", "2026-11-27", "--trigger", "TEST"]) == 0
    assert main(["run", "--as-of", "2026-11-28", "--trigger", "TEST"]) == 0

    # 1. Every run and file is in the audit trail, with the expected outcome
    runs = _rows(
        conn,
        """SELECT as_of_date, status, files_received, files_loaded, files_skipped_duplicate,
                  files_rejected, files_failed, rows_loaded, steps, steps_failed
           FROM audit.v_run_summary WHERE run_id > ? ORDER BY run_id""",
        first_run,
    )
    got = [tuple(v for k, v in r.items() if k != "as_of_date") for r in runs]
    assert [str(r["as_of_date"]) for r in runs] == ["2026-11-27", "2026-11-28"]
    assert got == [
        ("SUCCEEDED", 5, 5, 0, 0, 0, 21, 6, 0),  # 4 + 6 + 6 + 2 + 3 rows; discover + 5 bronze steps
        ("SUCCEEDED", 5, 3, 1, 1, 0, 7, 6, 0),  # 3 + 3 + 1 rows; re-sent stores, misnamed returns
    ]
    files = {
        r["file_name"]: r["status"]
        for r in _rows(conn, "SELECT file_name, status FROM audit.file_log WHERE run_id > ?", first_run)
    }
    assert files["stores_20261128.csv"] == "SKIPPED_DUPLICATE"
    assert files["returns 20261128 (copy).json"] == "REJECTED"

    # 2. Nothing lost: Landing is empty, every file is in Archive or Rejected (with its reason)
    landing = env / "Landing"
    assert [p for p in landing.rglob("*") if p.is_file()] == []
    archived = sorted(p.name for p in (env / "Archive").rglob("*") if p.is_file())
    assert len(archived) == 9 and "stores_20261128.csv" in archived
    rejected = env / "Rejected" / "returns" / "2026" / "11" / "28"
    assert (rejected / "returns 20261128 (copy).json").exists()
    assert "Wrong file name" in (rejected / "returns 20261128 (copy).json.reason.txt").read_text(
        encoding="utf-8"
    )

    # 3. Row counts: bronze holds exactly the rows of every loaded file, table by table
    run_ids = [
        r["run_id"] for r in _rows(conn, "SELECT run_id FROM audit.etl_run WHERE run_id > ?", first_run)
    ]
    checks = check_loaded_files(conn, CONTRACTS, env / "Archive", run_ids=run_ids)
    assert len(checks) == 8 and [c.problem for c in checks if not c.ok] == []

    # 4. Bronze keeps values exactly as delivered (silver cleans them later)
    stores = _rows(
        conn,
        "SELECT store_code, state, open_date FROM bronze.store_master "
        "WHERE run_id > ? ORDER BY source_row_num",
        first_run,
    )
    assert [tuple(s.values()) for s in stores] == [
        ("STR001", " MN ", "2016-03-11"),
        ("str002", "WI", "12/04/2020"),
        ("STR003", "CO", "20261130"),
    ]
    prices = [
        r["unit_price"]
        for r in _rows(conn, "SELECT unit_price FROM bronze.pos_sales WHERE run_id > ?", first_run)
    ]
    assert "$12.50" in prices

    # 5. Schema drift: the new 'channel' column on Day 1 loads and is logged
    (sales,) = _rows(
        conn,
        "SELECT file_id, schema_drift FROM audit.file_log "
        "WHERE file_name = 'sales_20261128.csv' AND run_id > ?",
        first_run,
    )
    assert json.loads(sales["schema_drift"]) == {"sales": ["channel"]}
    extras = [
        json.loads(r["extra_columns"])["channel"]
        for r in _rows(
            conn,
            "SELECT extra_columns FROM bronze.pos_sales WHERE file_id = ? ORDER BY source_row_num",
            sales["file_id"],
        )
    ]
    assert extras == ["web", "store", "store"]

    # 6. Rerun safely: running Day 1 again, and re-sending a loaded file under a new name, change nothing
    before = _bronze_total(conn, first_run)
    assert main(["run", "--as-of", "2026-11-28", "--trigger", "TEST"]) == 0  # Landing is empty for the day
    history = next((env / "Archive" / "pos_sales").rglob("sales_history_*.csv"))
    resent = landing / "pos_sales" / "2026" / "11" / "28" / "sales_20261128_resent.csv"
    resent.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(history, resent)
    assert main(["run", "--as-of", "2026-11-28", "--trigger", "TEST"]) == 0
    assert _bronze_total(conn, first_run) == before == 28
    (last,) = _rows(
        conn,
        "SELECT TOP (1) files_received, files_skipped_duplicate, rows_loaded FROM audit.v_run_summary "
        "WHERE run_id > ? ORDER BY run_id DESC",
        first_run,
    )
    assert tuple(last.values()) == (1, 1, 0)
