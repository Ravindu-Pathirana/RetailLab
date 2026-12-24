"""End-to-end: Day 0 then Day 1, landing folder to gold, against the TEST database (brief 8.3, Task 35).

"At least one test runs a full day end to end against a test database." This one runs two: the
hand-made files in tests/fixtures/landing (every source, a few rows each, with messy values) are
copied into a temporary DATA_ROOT, then for each day

    python -m brightmart run --as-of 2026-11-27     (Day 0: 5 files)
    python -m brightmart run --as-of 2026-11-28     (Day 1: a delta, drift, a re-sent and a misnamed file)

and each run does the whole day in one command (Task 67): bronze, every loaded file into silver with
the row rules, the gold dimensions and facts, then the checks (silver reconciliation, DQ score, gold
reconciliation), each recorded as a step in audit.step_log.

It checks what the brief checks, layer by layer: files in Archive or Rejected (nothing lost), bronze =
rows in the files and values kept as delivered, schema drift logged, messy rows rejected or warned in
audit.dq_error with the reason, every source balanced (received = rejected + duplicates + new +
updates), the correction updated in place, the customer's tier change kept as history, walk-in sales
kept, gold net sales = silver to the cent, and a rerun changes nothing.

Run locally (SQL Server needed, not in CI): pytest -m e2e tests/e2e/test_one_day.py
"""

from __future__ import annotations

import json
import shutil
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest

from brightmart.checks.row_counts import check_loaded_files
from brightmart.cli import main
from brightmart.contracts import load_contracts
from tests.e2e.conftest import BRONZE

pytestmark = pytest.mark.e2e

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "landing"
CONTRACTS = load_contracts()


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
def calendar_kept(env):
    """Puts gold.dim_date back as it was: the gold load widens it to 1 Jan of the oldest fixture sale (2025),
    like a real run, and the calendar has no run column for test_db to clean by. Listed BEFORE test_db, so it
    is torn down after it (the facts that use those days are gone by then)."""
    from brightmart.config import load_settings
    from brightmart.db import connect

    settings = load_settings()
    conn = connect(settings, settings.test_sql_database)
    first, last = conn.cursor().execute("SELECT MIN(date_key), MAX(date_key) FROM gold.dim_date").fetchone()
    yield
    try:
        conn.cursor().execute("DELETE gold.dim_date WHERE date_key < ? OR date_key > ?", first, last)
        conn.commit()
    except Exception:
        conn.rollback()  # never leave a transaction open: it would block the next test
        raise
    finally:
        conn.close()


def _run_day(conn, run_ids: list[int], as_of: str) -> dict:
    """One CLI run for the day; returns what it recorded: rule findings (audit.dq_error), silver counts per
    bronze table (audit.silver_load), and rows per gold and check step (audit.step_log)."""
    assert main(["run", "--as-of", as_of, "--trigger", "TEST"]) == 0
    cur = conn.cursor()
    run_id = cur.execute("SELECT MAX(run_id) FROM audit.etl_run").fetchone()[0]
    run_ids.append(run_id)  # test_db deletes everything the run wrote, in every layer
    findings = {
        (r.severity, r.rule_code): r.n
        for r in cur.execute(
            "SELECT severity, rule_code, COUNT(*) AS n FROM audit.dq_error WHERE run_id = ? "
            "GROUP BY severity, rule_code",
            run_id,
        )
    }
    silver = {
        r.table_name: Counter(dict(zip(OUTCOMES, r[1:], strict=True)))
        for r in cur.execute(
            "SELECT table_name, SUM(rows_received), SUM(rows_rejected), SUM(rows_warned), "
            "SUM(rows_duplicate), SUM(rows_outdated), SUM(rows_inserted), SUM(rows_updated) "
            "FROM audit.silver_load "
            "WHERE run_id = ? GROUP BY table_name",
            run_id,
        )
    }
    steps = {
        r.step_name: (r.status, r.rows_affected)
        for r in cur.execute(
            "SELECT step_name, status, rows_affected FROM audit.step_log "
            "WHERE run_id = ? AND (step_name LIKE 'gold %' OR step_name LIKE 'check %')",
            run_id,
        )
    }
    conn.commit()
    return {
        "findings": findings,
        "silver": silver,
        "gold": {name[5:]: rows for name, (status, rows) in steps.items() if name.startswith("gold ")},
        "checks": {name[6:]: rows for name, (status, rows) in steps.items() if name.startswith("check ")},
        "all_succeeded": all(status == "SUCCEEDED" for status, _ in steps.values()) and len(steps) == 9,
    }


OUTCOMES = ["received", "rejected", "warned", "duplicate", "outdated", "inserted", "updated"]


def _rows(conn, sql, *params):
    cursor = conn.cursor().execute(sql, *params)
    names = [c[0] for c in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def _bronze_total(conn, first_run):
    union = " UNION ALL ".join(f"SELECT COUNT(*) AS n FROM bronze.{t} WHERE run_id > ?" for t in BRONZE)
    return (
        conn.cursor().execute(f"SELECT SUM(n) FROM ({union}) AS x", *[first_run] * len(BRONZE)).fetchone()[0]
    )


def test_day_0_then_day_1_end_to_end(calendar_kept, test_db, env):
    conn, run_ids = test_db
    first_run = conn.cursor().execute("SELECT ISNULL(MAX(run_id), 0) FROM audit.etl_run").fetchone()[0]
    _land_fixtures(env / "Landing")

    day0 = _run_day(conn, run_ids, "2026-11-27")
    day1 = _run_day(conn, run_ids, "2026-11-28")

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
        # 4 + 6 + 6 + 2 + 3 rows; steps: discover, 5 bronze, 7 silver (re-check included), 6 gold, 3 checks
        ("SUCCEEDED", 5, 5, 0, 0, 0, 21, 22, 0),
        # 3 + 3 + 1 rows; re-sent stores, misnamed returns; discover, 5 bronze, 4 silver, 6 gold, 3 checks
        ("SUCCEEDED", 5, 3, 1, 1, 0, 7, 19, 0),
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

    # 6. Silver: every messy row is rejected or warned with its rule, and every source balances
    assert day0["findings"] == {
        ("REJECT", "SALES_DATE_INVALID"): 2,  # SO003/1 'N/A', sent twice
        ("REJECT", "SALES_QTY_NOT_POSITIVE"): 2,  # SO003/1 quantity -1, the same two rows
        ("REJECT", "SALES_QTY_MISSING"): 1,  # SO004/1
        ("REJECT", "RETURN_DATE_INVALID"): 1,  # RT002 'yesterday'
        ("REJECT", "RETURN_ORDER_ORPHAN"): 1,  # RT002 returns SO999, never sold
        ("WARN", "CUSTOMER_CITY_MISSING"): 2,  # C002, sent twice: warned rows still load
        ("WARN", "STORE_CITY_MISSING"): 1,  # STR003 Denver
    }
    assert day1["findings"] == {}
    bad = _rows(
        conn,
        "SELECT rule_code, bad_value, file_name FROM audit.v_dq_error "
        "WHERE run_id = ? AND rule_code IN ('SALES_DATE_INVALID', 'RETURN_DATE_INVALID') ORDER BY 1, 2",
        run_ids[0],
    )
    assert [tuple(b.values()) for b in bad] == [  # the raw value and the file, for whoever fixes the source
        ("RETURN_DATE_INVALID", "yesterday", "returns_history_20261127.json"),
        ("SALES_DATE_INVALID", "N/A", "sales_history_20231129_20261127.csv"),
        ("SALES_DATE_INVALID", "N/A", "sales_history_20231129_20261127.csv"),
    ]
    outcomes = ["received", "rejected", "duplicate", "inserted", "updated", "warned"]
    assert {t: tuple(c[o] for o in outcomes) for t, c in day0["silver"].items()} == {
        "store_master": (3, 0, 0, 3, 0, 1),
        "erp_category": (2, 0, 0, 2, 0, 0),
        "erp_product": (4, 0, 1, 3, 0, 0),  # SKU-1 listed twice
        "crm_customer": (3, 0, 1, 2, 0, 2),  # C002 listed twice
        "pos_sales": (6, 3, 0, 3, 0, 0),
        "returns": (2, 1, 0, 1, 0, 0),
    }
    assert {t: tuple(c[o] for o in outcomes) for t, c in day1["silver"].items()} == {
        "crm_customer": (2, 0, 0, 1, 1, 0),  # C999 new, C002 changed
        "pos_sales": (3, 0, 0, 2, 1, 0),  # SO005/1 + SO006/1 new, SO001/2 corrected
        "returns": (1, 0, 0, 1, 0, 0),
    }
    # received = rejected + duplicates + new + updates for every source of both runs; scores below 0.95 on
    # Day 0 only (stores, customers, sales, returns: the fixture is messy on purpose)
    assert day0["checks"] == {**ALL_CHECKS_PASS, "dq_score": 4}  # sources below the threshold: they alert
    assert day1["checks"] == ALL_CHECKS_PASS
    assert day0["all_succeeded"] and day1["all_succeeded"]
    stores = _rows(conn, "SELECT store_code, city, state, open_date FROM silver.store ORDER BY store_code")
    assert [(s["store_code"], s["city"], s["state"], str(s["open_date"])) for s in stores] == [
        ("STR001", "Minneapolis", "MN", "2016-03-11"),  # ' MN ' trimmed
        ("STR002", "Milwaukee", "WI", "2020-04-12"),  # 'str002' upper-cased, 12/04/2020 = 12 April
        ("STR003", None, "CO", "2026-11-30"),  # no city: warned, loaded
    ]

    # 7. Gold: rows each step wrote, the correction in place, walk-ins kept, history of the tier change
    assert {k: v for k, v in day0["gold"].items() if k != "dim_date"} == {
        "dim_store": 3,
        "dim_product": 3,
        "dim_customer": 2,  # C001, C002 (+ the walk-in member, not counted)
        "fact_sales": 3,  # SO001/1, SO001/2, SO002/1
        "fact_returns": 1,  # RT001
    }
    assert day1["gold"] == {
        "dim_date": 0,  # the calendar already covers the day
        "dim_store": 0,
        "dim_product": 0,
        "dim_customer": 2,  # C999 inserted; C002 a new version (tier and city changed)
        "fact_sales": 3,  # SO005/1, SO006/1 inserted; SO001/2 updated in place
        "fact_returns": 1,  # RT003
    }
    sales_after_day_1 = _gold_sales(conn)
    assert sales_after_day_1 == [
        ("SO001", 1, 20250115, "STR001", "C001", 1, False, 2, Decimal("6.30")),  # 2 x 3.50 - 10 %
        (
            "SO001",
            2,
            20261128,
            "STR001",
            "C001",
            1,
            False,
            2,
            Decimal("25.00"),
        ),  # corrected: 2 x 12.50, new date
        ("SO002", 1, 20251231, "STR002", "WALK-IN", 1, True, 1, Decimal("3.50")),  # walk-in: key -1
        ("SO005", 1, 20261128, "STR001", "C001", 1, False, 3, Decimal("10.50")),
        ("SO006", 1, 20261128, "STR003", "WALK-IN", 1, True, 1, Decimal("11.88")),  # 11.875 rounds up
    ]
    alan = _rows(
        conn,
        "SELECT version_number, loyalty_tier, city, valid_from, valid_to, is_current FROM gold.dim_customer "
        "WHERE customer_id = 'C002' ORDER BY version_number",
    )
    assert [tuple(str(v) for v in a.values()) for a in alan] == [
        ("1", "Silver", "None", "1900-01-01", "2026-11-27", "False"),  # 'silver' standardised
        ("2", "Gold", "Milwaukee", "2026-11-28", "9999-12-31", "True"),
    ]
    returns = _rows(
        conn,
        "SELECT return_id, order_id, line_number, date_key, reason, quantity, returned_value "
        "FROM gold.fact_returns ORDER BY return_id",
    )
    assert [tuple(r.values()) for r in returns] == [
        ("RT001", "SO001", 1, 20250120, "Damaged", 1, Decimal("3.15")),  # 1 of 2 units of a 6.30 line
        ("RT003", "SO005", 1, 20261128, "Wrong item", 1, Decimal("3.50")),  # ' wrong item' standardised
    ]

    # 8. Gold = silver to the cent (Task 34): all 9 checks stored with the last run, every one balanced
    checks = _rows(
        conn,
        "SELECT check_name, silver_value, gold_value FROM audit.gold_reconciliation "
        "WHERE run_id = ? AND is_balanced = 1 ORDER BY check_name",
        run_ids[1],
    )
    assert {c["check_name"]: (c["silver_value"], c["gold_value"]) for c in checks} == {
        name: (Decimal(value), Decimal(value))
        for name, value in [
            ("returns_lines", "2"),
            ("returns_lines_not_matching", "0"),
            ("returns_quantity", "2"),
            ("returns_returned_value", "6.65"),  # 3.15 + 3.50
            ("sales_lines", "5"),
            ("sales_lines_not_matching", "0"),
            ("sales_net_sales", "57.18"),  # 6.30 + 25.00 + 3.50 + 10.50 + 11.88
            ("sales_quantity", "9"),
            ("sales_walk_in_net_sales", "15.38"),  # 3.50 + 11.88
        ]
    }

    # 9. Rerun safely: running Day 1 again, and re-sending a loaded file under a new name, change nothing
    before = _bronze_total(conn, first_run)
    rerun = _run_day(conn, run_ids, "2026-11-28")  # Landing is empty for the day
    history = next((env / "Archive" / "pos_sales").rglob("sales_history_*.csv"))
    resent = landing / "pos_sales" / "2026" / "11" / "28" / "sales_20261128_resent.csv"
    resent.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(history, resent)
    resend = _run_day(conn, run_ids, "2026-11-28")
    assert _bronze_total(conn, first_run) == before == 28
    (last,) = _rows(
        conn,
        "SELECT TOP (1) files_received, files_skipped_duplicate, rows_loaded FROM audit.v_run_summary "
        "WHERE run_id > ? ORDER BY run_id DESC",
        first_run,
    )
    assert tuple(last.values()) == (1, 1, 0)
    # ... and the rest of those runs finds nothing new: silver, gold and the checks stay as they were
    nothing = dict.fromkeys(
        ["dim_date", "dim_store", "dim_product", "dim_customer", "fact_sales", "fact_returns"], 0
    )
    for run in (rerun, resend):
        assert run == {
            "findings": {},
            "silver": {},
            "gold": nothing,
            "checks": ALL_CHECKS_PASS,
            "all_succeeded": True,
        }
    marks = _rows(conn, "SELECT process_name, last_run_id, rows_read FROM audit.watermark ORDER BY 1")
    assert [tuple(m.values()) for m in marks] == [  # the incremental loads read 0 silver rows (Task 33)
        ("gold.dim_customer", run_ids[-1], 0),
        ("gold.fact_returns", run_ids[-1], 0),
        ("gold.fact_sales", run_ids[-1], 0),
    ]
    assert _gold_sales(conn) == sales_after_day_1


ALL_CHECKS_PASS = {"reconcile_run": 0, "dq_score": 0, "reconcile_gold": 0}  # rows = what differs


def _gold_sales(conn) -> list[tuple]:
    return [
        tuple(r.values())
        for r in _rows(
            conn,
            """SELECT f.order_id, f.line_number, f.date_key, s.store_code, c.customer_id, c.version_number,
                      f.is_walk_in, f.quantity, f.net_sales
               FROM gold.fact_sales AS f
               JOIN gold.dim_store AS s ON s.store_key = f.store_key
               JOIN gold.dim_customer AS c ON c.customer_key = f.customer_key
               ORDER BY f.order_id, f.line_number""",
        )
    ]
