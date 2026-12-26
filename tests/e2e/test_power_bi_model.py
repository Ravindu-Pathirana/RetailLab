"""The measures of the Power BI model (Task 46, brief 7.1 and "Metric definitions"), run for real.

scripts/query_model.ps1 loads powerbi/BrightMart.SemanticModel into a private copy of the engine that ships
with Power BI Desktop and runs the DAX queries.

- on the fixture days (test_one_day's files) every figure is worked out by hand
- on the real dataset the measures equal the same figures in SQL

Run locally (needs SQL Server and Power BI Desktop, not in CI):
    pytest -m e2e tests/e2e/test_power_bi_model.py
"""

from __future__ import annotations

import json
import os
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest

from brightmart import pipeline
from brightmart.cli import main
from brightmart.config import load_settings
from tests.e2e.conftest import copy_dataset, needs_dataset
from tests.e2e.test_one_day import _land_fixtures, calendar_kept  # noqa: F401 (calendar_kept: a fixture)

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "query_model.ps1"
DESKTOP = Path(os.environ.get("ProgramFiles", "")) / "Microsoft Power BI Desktop" / "bin" / "msmdsrv.exe"
pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(not DESKTOP.exists(), reason="Power BI Desktop is not installed"),
]


def _dax(tmp_path: Path, **queries: str) -> dict[str, list[tuple]]:
    """query name -> rows, from the model loaded from the test database. Money comes back as Decimal."""
    settings = load_settings()
    (tmp_path / "queries.json").write_text(json.dumps(queries), encoding="utf-8")
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(SCRIPT),
        ]
        + ["-Server", settings.sql_server, "-Database", settings.test_sql_database]
        + ["-Queries", str(tmp_path / "queries.json"), "-Out", str(tmp_path / "result.json")],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    found = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"), parse_float=Decimal)
    return {name: [tuple(row.values()) for row in rows] for name, rows in found.items()}


def _sql(conn, sql: str) -> list[tuple]:
    return [tuple(r) for r in conn.cursor().execute(sql).fetchall()]


def test_the_measures_on_two_fixture_days(calendar_kept, test_db, env, tmp_path):  # noqa: F811
    conn, run_ids = test_db
    _land_fixtures(env / "Landing")
    for day in ("2026-11-27", "2026-11-28"):
        assert main(["run", "--as-of", day, "--trigger", "TEST"]) == 0
        run_ids.append(conn.cursor().execute("SELECT MAX(run_id) FROM audit.etl_run").fetchone()[0])

    found = _dax(
        tmp_path,
        sales="""EVALUATE ROW("net", [Net sales], "orders", [Order count], "aov", [Average order value],
                 "walk-in", [Walk-in net sales], "loyal", [Loyalty customers], "units", [Units sold])""",
        margin="""EVALUATE ROW("same", [Gross margin] = [Net sales] - [Cost of sales],
                  "pct", [Gross margin %] = DIVIDE([Gross margin], [Net sales]))""",
        returns="""EVALUATE ROW("value", [Returned value], "units", [Units returned], "lines", [Return lines],
                   "sold", [Units sold in returns period], "rate", ROUND([Return rate], 4))""",
        months="""EVALUATE SUMMARIZECOLUMNS('Date'[year_month], "net", [Net sales], "orders", [Order count],
                  "rate", ROUND([Return rate], 4)) ORDER BY 'Date'[year_month]""",
        west="""EVALUATE CALCULATETABLE(ROW("rate", [Return rate], "sold", [Units sold in returns period]),
                Store[Region] = "West")""",
        tiers="""EVALUATE SUMMARIZECOLUMNS(Customer[Loyalty tier], "net", [Net sales],
                 "walk-in", [Walk-in share]) ORDER BY Customer[Loyalty tier]""",
    )
    # 6.30 + 3.50 + 25.00 + 10.50 + 11.88 on orders SO001, SO002, SO005, SO006; 57.18 / 4 = 14.295
    assert found["sales"] == [(Decimal("57.18"), 4, Decimal("14.295"), Decimal("15.38"), 1, 9)]
    assert found["margin"] == [(True, True)]
    # the returns history starts on 2025-01-20: the 2 units sold on 2025-01-15 do not count, 9 - 2 = 7
    assert found["returns"] == [(Decimal("6.65"), 2, 2, 7, Decimal("0.2857"))]
    assert found["months"] == [
        # January 2025: one unit came back, but its sale is before the history: no rate, not "infinite"
        (202501, Decimal("6.30"), 1, None),
        (202512, Decimal("3.50"), 1, 0),
        (202611, Decimal("47.38"), 3, Decimal("0.1667")),  # 1 returned of 6 sold
    ]
    assert found["west"] == [(0, 1)]  # sold and nothing came back: 0 %, not blank
    assert found["tiers"][-1] == ("Walk-in", Decimal("15.38"), 1)
    assert sum(row[1] for row in found["tiers"]) == Decimal("57.18")


@needs_dataset
def test_the_measures_equal_sql_on_the_real_data(calendar_kept, test_db, env, tmp_path):  # noqa: F811
    conn, run_ids = test_db
    copy_dataset(env)
    code, days = pipeline.run_all(load_settings(), trigger="TEST")
    run_ids += [d.run_id for d in days]
    assert code == 0

    found = _dax(
        tmp_path,
        totals="""EVALUATE ROW("net", [Net sales], "cost", [Cost of sales], "margin", [Gross margin],
                  "orders", [Order count], "units", [Units sold], "below", [Lines sold below cost],
                  "loyal", [Loyalty customers], "walk-in", [Walk-in net sales])""",
        returns="""EVALUATE ROW("value", [Returned value], "units", [Units returned],
                   "sold", [Units sold in returns period], "rate", ROUND([Return rate], 4))""",
        tiers="""EVALUATE SUMMARIZECOLUMNS(Customer[Loyalty tier], "net", [Net sales],
                 "loyal", [Loyalty customers])""",
        categories="""EVALUATE SUMMARIZECOLUMNS(Product[Category], "net", [Net sales],
                      "margin", [Gross margin], "orders", [Order count], "returned", [Units returned])""",
        months="""EVALUATE SUMMARIZECOLUMNS('Date'[year_month], "net", [Net sales], "orders", [Order count],
                  "loyal", [Loyalty customers])""",
    )
    assert found["totals"] == _sql(
        conn,
        """SELECT SUM(net_sales), SUM(cost_of_sales), SUM(gross_margin), COUNT(DISTINCT order_id),
                  SUM(quantity), SUM(CAST(is_below_cost AS int)), COUNT(DISTINCT customer_id),
                  SUM(IIF(is_walk_in = 1, net_sales, 0)) FROM gold.vw_sales""",
    )
    assert found["totals"][0][0] == Decimal("4980576.86")
    assert found["returns"] == [(Decimal("73810.68"), 4_411, 108_643, Decimal("0.0406"))]
    assert set(found["tiers"]) == {
        (tier, net, loyal or None)  # DAX: no loyalty customer among the walk-ins is blank
        for tier, net, loyal in _sql(
            conn,
            """SELECT c.loyalty_tier, SUM(s.net_sales), COUNT(DISTINCT s.customer_id) FROM gold.vw_sales AS s
               JOIN gold.vw_customer AS c ON c.customer_key = s.customer_key GROUP BY c.loyalty_tier""",
        )
    }
    assert set(found["categories"]) == set(
        _sql(
            conn,
            """SELECT p.category_name, SUM(s.net_sales), SUM(s.gross_margin), COUNT(DISTINCT s.order_id),
                      (SELECT SUM(r.quantity) FROM gold.vw_returns AS r
                       JOIN gold.vw_product AS q ON q.product_key = r.product_key
                       WHERE q.category_name = p.category_name)
               FROM gold.vw_sales AS s JOIN gold.vw_product AS p ON p.product_key = s.product_key
               GROUP BY p.category_name""",
        )
    )
    months = _sql(
        conn,
        """SELECT d.year_month, SUM(s.net_sales), COUNT(DISTINCT s.order_id), COUNT(DISTINCT s.customer_id)
           FROM gold.vw_sales AS s JOIN gold.vw_date AS d ON d.date_key = s.date_key GROUP BY d.year_month""",
    )
    assert len(months) == 38 and set(found["months"]) == set(months)
