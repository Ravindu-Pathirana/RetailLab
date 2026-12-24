"""The reporting views Power BI reads (Task 68, brief 7.1 and 7.4), against SQL Server.

- every view returns exactly the columns Docs/data_dictionary.md lists, in that order
- on the fixture days (test_one_day's files, run with the CLI) every figure is worked out by hand
- on the real dataset the views answer the seven business questions with the numbers proved earlier,
  layer by layer, and the monthly sales view adds up to the warehouse

Run locally (SQL Server needed, not in CI): pytest -m e2e tests/e2e/test_reporting_views.py
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from brightmart import pipeline
from brightmart.cli import main
from brightmart.config import load_settings
from tests.e2e.conftest import copy_dataset, needs_dataset
from tests.e2e.test_one_day import _land_fixtures, calendar_kept  # noqa: F401 (calendar_kept: a fixture)
from tests.unit.test_reporting_views import _documented

pytestmark = pytest.mark.e2e


def _rows(conn, sql, *params) -> list[tuple]:
    return [tuple(r) for r in conn.cursor().execute(sql, *params).fetchall()]


def test_every_view_returns_the_documented_columns(test_db):
    conn, _ = test_db
    for view, columns in _documented().items():
        found = [
            r[0]
            for r in _rows(
                conn, "SELECT name FROM sys.columns WHERE object_id = OBJECT_ID(?) ORDER BY column_id", view
            )
        ]
        assert found == columns, view
        conn.cursor().execute(f"SELECT TOP (1) * FROM {view}").fetchall()  # and it runs


def test_the_views_on_two_fixture_days(calendar_kept, test_db, env):  # noqa: F811
    conn, run_ids = test_db
    _land_fixtures(env / "Landing")
    for day in ("2026-11-27", "2026-11-28"):
        assert main(["run", "--as-of", day, "--trigger", "TEST"]) == 0
        run_ids.append(conn.cursor().execute("SELECT MAX(run_id) FROM audit.etl_run").fetchone()[0])
    day0, day1 = run_ids

    # monthly sales = the query the report must match: SO001/2 moved to Nov 2026 by its correction
    assert _rows(conn, "SELECT * FROM gold.vw_monthly_sales ORDER BY year_month, store_code") == [
        (202501, _d("2025-01-01"), "North", "STR001", "BrightMart Minneapolis", 1, 1, 2, Decimal("6.30"),
         Decimal("6.30")),
        (202512, _d("2025-12-01"), "North", "STR002", "BrightMart Milwaukee", 1, 1, 1, Decimal("3.50"),
         Decimal("3.50")),
        # SO001/2 (25.00) + SO005/1 (10.50): 2 orders, average 17.75
        (202611, _d("2026-11-01"), "North", "STR001", "BrightMart Minneapolis", 2, 2, 5, Decimal("35.50"),
         Decimal("17.75")),
        (202611, _d("2026-11-01"), "West", "STR003", "BrightMart Denver", 1, 1, 1, Decimal("11.88"),
         Decimal("11.88")),
    ]  # fmt: skip
    # walk-in sales have no customer_id: loyalty customers = distinct customer_id = C001 only
    assert _rows(
        conn, "SELECT order_id, customer_id, is_walk_in FROM gold.vw_sales ORDER BY 1, line_number"
    ) == [
        ("SO001", "C001", False),
        ("SO001", "C001", False),
        ("SO002", None, True),
        ("SO005", "C001", False),
        ("SO006", None, True),
    ]
    assert _rows(
        conn,
        "SELECT return_id, date_key, order_date_key, reason, returned_value FROM gold.vw_returns ORDER BY 1",
    ) == [
        ("RT001", 20250120, 20250115, "Damaged", Decimal("3.15")),
        ("RT003", 20261128, 20261128, "Wrong item", Decimal("3.50")),
    ]
    assert _rows(conn, "SELECT customer_id, loyalty_tier FROM gold.vw_customer WHERE is_walk_in = 1") == [
        ("WALK-IN", "Walk-in")
    ]

    # pipeline health: both runs, the last one is the last load; rows (not findings) rejected and warned
    assert _rows(
        conn,
        "SELECT run_id, status, files_received, files_rejected, rows_rejected, rows_warned, steps_failed, "
        "is_last_success FROM gold.vw_pipeline_run WHERE run_id >= ? ORDER BY run_id",
        day0,
    ) == [
        # SO003/1 twice, SO004/1, RT002 rejected; C002 twice and STR003 warned
        (day0, "SUCCEEDED", 5, 0, 4, 3, 0, False),
        (day1, "SUCCEEDED", 5, 1, 0, 0, 0, True),
    ]
    assert _rows(
        conn,
        "SELECT source_name, file_name, severity, rule_code, rows_found, example_bad_value "
        "FROM gold.vw_rejected_rows WHERE run_id = ? ORDER BY source_name, rule_code",
        day0,
    ) == [
        ("crm_customers", "customers_20261127.json", "WARN", "CUSTOMER_CITY_MISSING", 2, None),
        ("pos_sales", "sales_history_20231129_20261127.csv", "REJECT", "SALES_DATE_INVALID", 2, "N/A"),
        (
            "pos_sales",
            "sales_history_20231129_20261127.csv",
            "REJECT",
            "SALES_QTY_MISSING",
            1,
            "",
        ),  # empty, as delivered
        ("pos_sales", "sales_history_20231129_20261127.csv", "REJECT", "SALES_QTY_NOT_POSITIVE", 2, "-1"),
        ("returns", "returns_history_20261127.json", "REJECT", "RETURN_DATE_INVALID", 1, "yesterday"),
        ("returns", "returns_history_20261127.json", "REJECT", "RETURN_ORDER_ORPHAN", 1, "SO999"),
        (
            "store_master",
            "stores_20261127.csv",
            "WARN",
            "STORE_CITY_MISSING",
            1,
            "",
        ),  # CSV: empty; JSON null: NULL
    ]
    # the latest score per source: stores and products only came on Day 0
    assert _rows(
        conn,
        "SELECT source_name, run_id, score FROM gold.vw_dq_score "
        "WHERE is_latest = 1 AND run_id >= ? ORDER BY 1",
        day0,
    ) == [
        ("crm_customers", day1, Decimal("1.0000")),
        ("erp_products", day0, Decimal("1.0000")),
        ("pos_sales", day1, Decimal("1.0000")),
        ("returns", day1, Decimal("1.0000")),
        ("store_master", day0, Decimal("0.8333")),  # 3 rows, 1 warned: (3 - 0.5) / 3
    ]
    files = _rows(
        conn,
        "SELECT file_name, status, has_schema_drift, due_at, is_late, reject_reason "
        "FROM gold.vw_file_arrival "
        "WHERE run_id = ? ORDER BY file_name",
        day1,
    )
    assert [f[:4] for f in files] == [
        ("customers_20261128.json", "LOADED", False, _ts("2026-11-29 07:00")),
        ("returns 20261128 (copy).json", "REJECTED", False, _ts("2026-11-29 07:00")),
        ("returns_20261128.json", "LOADED", False, _ts("2026-11-29 07:00")),
        ("sales_20261128.csv", "LOADED", True, _ts("2026-11-29 07:00")),  # the new 'channel' column
        ("stores_20261128.csv", "SKIPPED_DUPLICATE", False, _ts("2026-11-29 07:00")),
    ]
    assert all(f[4] for f in files)  # processed today, long after 29 Nov 07:00: late
    assert files[1][5].startswith("Wrong file name")
    balanced = "SELECT COUNT(*), SUM(IIF(is_balanced = 1, 1, 0)) FROM {} WHERE run_id >= ?"
    # 5 sources on Day 0; on Day 1 customers, sales, returns and stores (its re-sent file)
    assert _rows(conn, balanced.format("gold.vw_reconciliation"), day0) == [(9, 9)]
    assert _rows(conn, balanced.format("gold.vw_gold_check"), day0) == [(18, 18)]  # 9 checks per run


@needs_dataset
def test_the_seven_business_questions_on_the_real_data(calendar_kept, test_db, env):  # noqa: F811
    conn, run_ids = test_db
    copy_dataset(env)
    code, days = pipeline.run_all(load_settings(), trigger="TEST")
    run_ids += [d.run_id for d in days]
    assert code == 0

    # 1. monthly net sales: 38 order months that add up to the warehouse, to the cent
    assert _rows(
        conn,
        "SELECT COUNT(DISTINCT year_month), MIN(year_month), MAX(year_month), SUM(net_sales), "
        "SUM(order_lines) "
        "FROM gold.vw_monthly_sales",
    ) == [(38, 202311, 202612, Decimal("4980576.86"), 166_865)]
    # 2. no line sold below cost in the data; margin = net - cost on every line
    assert _rows(
        conn,
        "SELECT SUM(IIF(is_below_cost = 1, 1, 0)), SUM(IIF(gross_margin = net_sales - cost_of_sales, 0, 1)) "
        "FROM gold.vw_sales",
    ) == [(0, 0)]
    # 3. average order value by weekday: seven weekdays, and the overall figure = net / distinct orders
    weekdays = _rows(
        conn,
        "SELECT d.day_of_week, SUM(s.net_sales) / COUNT(DISTINCT s.order_id) FROM gold.vw_sales AS s "
        "JOIN gold.vw_date AS d ON d.date_key = s.date_key GROUP BY d.day_of_week",
    )
    assert len(weekdays) == 7
    # 4. revenue by loyalty tier at the time of purchase, and the walk-in share
    assert dict(
        _rows(
            conn,
            "SELECT c.loyalty_tier, SUM(s.net_sales) FROM gold.vw_sales AS s "
            "JOIN gold.vw_customer AS c ON c.customer_key = s.customer_key GROUP BY c.loyalty_tier",
        )
    ) == {
        "Bronze": Decimal("2311692.05"),
        "Silver": Decimal("1215022.71"),
        "Gold": Decimal("549433.69"),
        "Platinum": Decimal("180319.62"),
        "Walk-in": Decimal("724108.79"),
    }
    assert _rows(
        conn,
        "SELECT CAST(SUM(IIF(is_walk_in = 1, net_sales, 0)) / SUM(net_sales) AS decimal(6, 4)) "
        "FROM gold.vw_sales",
    ) == [(Decimal("0.1454"),)]
    # 5. return rate: units returned / units sold since the first return date (returns cover one year)
    assert _rows(
        conn,
        """WITH first AS (SELECT MIN(date_key) AS k FROM gold.vw_returns)
           SELECT (SELECT SUM(quantity) FROM gold.vw_returns),
                  (SELECT SUM(quantity) FROM gold.vw_sales WHERE date_key >= (SELECT k FROM first))""",
    ) == [(4_411, 108_643)]  # 4.06 %
    # 6. the Denver store: every sale on or after its opening day
    denver = _rows(
        conn,
        "SELECT st.open_date, MIN(d.calendar_date), COUNT(*) FROM gold.vw_sales AS s "
        "JOIN gold.vw_store AS st ON st.store_key = s.store_key "
        "JOIN gold.vw_date AS d ON d.date_key = s.date_key "
        "WHERE st.city = 'Denver' GROUP BY st.open_date",
    )
    assert len(denver) == 1 and denver[0][1] >= denver[0][0] and denver[0][2] > 0
    # 7. can we trust today's numbers: 8 runs, the last is the last load, every check balanced
    assert _rows(
        conn,
        "SELECT COUNT(*), SUM(IIF(status = 'FAILED', 1, 0)), "
        "MAX(IIF(is_last_success = 1, as_of_date, NULL)), "
        "SUM(rows_rejected), SUM(rows_warned) FROM gold.vw_pipeline_run",
    ) == [(8, 0, _d("2026-12-04"), 2_036, 61)]
    assert _rows(conn, "SELECT COUNT(*) FROM gold.vw_reconciliation WHERE is_balanced = 0") == [(0,)]
    assert _rows(conn, "SELECT COUNT(*) FROM gold.vw_gold_check WHERE is_balanced = 0") == [(0,)]
    assert _rows(conn, "SELECT COUNT(*) FROM gold.vw_dq_score WHERE is_latest = 1") == [(5,)]


def _d(text: str):
    from datetime import date

    return date.fromisoformat(text)


def _ts(text: str):
    from datetime import datetime

    return datetime.fromisoformat(text)
