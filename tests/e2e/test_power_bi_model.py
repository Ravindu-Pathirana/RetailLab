"""The measures of the Power BI model and the queries behind the report pages (Tasks 46 to 52, brief 7.1 to
7.6 and "Metric definitions"), run for real.

scripts/query_model.ps1 loads powerbi/BrightMart.SemanticModel into a private copy of the engine that ships
with Power BI Desktop and runs the DAX queries.

- on the fixture days (test_one_day's files) every figure is worked out by hand
- on the real dataset the measures equal the same figures in SQL, and every visual of every page has data

Run locally (needs SQL Server and Power BI Desktop, not in CI):
    pytest -m e2e tests/e2e/test_power_bi_model.py
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from brightmart import pipeline, transform
from brightmart.cli import main
from brightmart.config import load_settings
from tests.e2e.conftest import copy_dataset, needs_dataset
from tests.e2e.test_one_day import _land_fixtures, calendar_kept  # noqa: F401 (calendar_kept: a fixture)
from tests.report_pages import pages
from tests.unit.test_check_report import check
from tests.unit.test_demo import answers
from tests.unit.test_measure_model import model

TO_DATE = """"up to", FORMAT([Figures up to], "yyyy-mm-dd"),
    "mtd", [Net sales MTD], "mtd ly", [Net sales MTD last year], "mtd yoy", [Net sales MTD YoY %],
    "ytd", [Net sales YTD], "ytd ly", [Net sales YTD last year], "ytd yoy", [Net sales YTD YoY %]"""
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "query_model.ps1"
DESKTOP = Path(os.environ.get("ProgramFiles", "")) / "Microsoft Power BI Desktop" / "bin" / "msmdsrv.exe"
pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(not DESKTOP.exists(), reason="Power BI Desktop is not installed"),
]


def _dax(tmp_path: Path, **queries: str | dict) -> dict[str, list[tuple]]:
    """query name -> rows, from the model loaded from the test database. Money comes back as Decimal.
    A query {"dax": ..., "role": ...} runs with that role, like "View as"."""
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
        last_year="""EVALUATE ROW("comparable", [Net sales comparable], "last year", [Net sales last year],
                     "2025", CALCULATE([Net sales YoY %], 'Date'[Year] = 2025))""",
        to_date=f"EVALUATE ROW({TO_DATE})",
        to_date_2025=f"EVALUATE CALCULATETABLE(ROW({TO_DATE}), 'Date'[Year] = 2025)",
        to_date_2027=f"EVALUATE CALCULATETABLE(ROW({TO_DATE}), 'Date'[Year] = 2027)",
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
    # The first sale is on 2025-01-15, so 2026-01-15 is the first day with a year before it: 47.38 against the
    # 6.30 of 2025-01-15. The 3.50 of 2025-12 is not in it: December 2026 has not come yet.
    assert found["last_year"] == [(Decimal("47.38"), Decimal("6.30"), None)]
    # nothing chosen: the newest month and year. November 2025 had no sales; January 2025 had 6.30
    newest = _sql(conn, "SELECT MAX(date_key) FROM gold.vw_sales")[0][0]
    up_to, *figures, growth = found["to_date"][0]
    assert up_to.replace("-", "") == str(newest)
    assert figures == [Decimal("47.38"), None, None, Decimal("47.38"), Decimal("6.30")]
    assert float(growth) == pytest.approx((47.38 - 6.30) / 6.30)
    # 2025 ends with the 3.50 of December; 3.50 + 6.30 = 9.80 in the year; there is no 2024
    ((up_to, *figures),) = found["to_date_2025"]
    assert up_to == "2025-12-31" and figures == [Decimal("3.50"), None, None, Decimal("9.80"), None, None]
    assert found["to_date_2027"][0][1:] == (None,) * 6  # no sales yet: blank, not this year's figure
    assert found["west"] == [(0, 1)]  # sold and nothing came back: 0 %, not blank
    assert found["tiers"][-1] == ("Walk-in", Decimal("15.38"), 1)
    assert sum(row[1] for row in found["tiers"]) == Decimal("57.18")


def test_the_check_finds_a_sale_in_the_wrong_month(calendar_kept, test_db, env, capsys):  # noqa: F811
    """Task 51. The SQL side is worked out by hand here; then one sale line is moved to another month in gold,
    as a loading mistake would do. The company total stays right, so only the monthly figures can show it."""
    conn, run_ids = test_db
    _land_fixtures(env / "Landing")
    for day in ("2026-11-27", "2026-11-28"):
        assert main(["run", "--as-of", day, "--trigger", "TEST"]) == 0
        run_ids.append(conn.cursor().execute("SELECT MAX(run_id) FROM audit.etl_run").fetchone()[0])

    sql = check.from_sql(conn)
    assert sql[check.Key()] == (Decimal("57.18"), 4, Decimal("14.295"))
    assert {key.month: tuple(f) for key, f in sql.items() if key.level == "month"} == {
        202501: (Decimal("6.30"), 1, Decimal("6.30")),
        202512: (Decimal("3.50"), 1, Decimal("3.50")),
        202611: (Decimal("47.38"), 3, Decimal("15.7933")),
    }

    moved = "UPDATE gold.fact_sales SET date_key = 20261015 WHERE net_sales = 3.50"
    assert conn.cursor().execute(moved).rowcount == 1
    conn.commit()
    capsys.readouterr()
    assert check.main([]) == 1
    printed = capsys.readouterr().out
    assert "company: report net sales 57.18, 4 orders" in printed
    assert "DIFFERENT 202512: report nothing; SQL net sales 3.50, 1 orders" in printed
    assert "DIFFERENT 202610: report net sales 3.50, 1 orders, average 3.5000; SQL nothing" in printed


def test_both_storage_modes_give_the_same_answers(calendar_kept, test_db, env):  # noqa: F811
    """Task 52: the comparison behind the choice of Import, on two small days."""
    conn, run_ids = test_db
    _land_fixtures(env / "Landing")
    for day in ("2026-11-27", "2026-11-28"):
        assert main(["run", "--as-of", day, "--trigger", "TEST"]) == 0
        run_ids.append(conn.cursor().execute("SELECT MAX(run_id) FROM audit.etl_run").fetchone()[0])

    settings = load_settings()
    result = model.measure(settings.sql_server, settings.sql_database, refreshes=2, runs=2)
    assert (result["sales_rows"], result["returns_rows"]) == (5, 2)
    assert result["different_answers"] == [] and result["visuals"] > 50
    for mode in result["modes"].values():
        assert len(mode["refresh_seconds"]) == 2 and min(mode["refresh_seconds"]) > 0
        assert mode["file_mb"] > 0 and len(mode["page_seconds"]) == 9


def test_the_health_page_shows_failed_runs_and_missing_files(
    calendar_kept,  # noqa: F811
    test_db,
    env,
    tmp_path,
    monkeypatch,
):
    """Task 49. Two good days, then the 29th fails once and succeeds, and the 30th only fails. On both no file
    came: three sources send one every day, so six are missing."""
    conn, run_ids = test_db
    _land_fixtures(env / "Landing")
    real = transform._out

    def dim_store_breaks(cur, proc, params, outputs):
        if proc == "gold.usp_load_dim_store":
            raise ConnectionError("SQL Server stopped")
        return real(cur, proc, params, outputs)

    for day, fails in (("27", False), ("28", False), ("29", True), ("29", False), ("30", True)):
        monkeypatch.setattr(transform, "_out", dim_store_breaks if fails else real)
        code = main(["run", "--as-of", f"2026-11-{day}", "--trigger", "TEST"])
        run_ids.append(conn.cursor().execute("SELECT MAX(run_id) FROM audit.etl_run").fetchone()[0])
        assert code == (pipeline.EXIT_FAILED if fails else pipeline.EXIT_OK)

    found = _dax(
        tmp_path,
        cards="""EVALUATE ROW("failed", [Failed runs], "still", [Dates still failed],
                 "status", [Latest run status], "up to", [Data loaded up to], "missing", [Files missing])""",
        runs="""EVALUATE SUMMARIZECOLUMNS('Pipeline runs'[Run], 'Pipeline runs'[Business date],
                'Pipeline runs'[Run status], 'Pipeline runs'[Summary], "steps", [Failed steps])
                ORDER BY 'Pipeline runs'[Run]""",
        missing="""EVALUATE CALCULATETABLE(SUMMARIZECOLUMNS('Expected files'[Business date],
                   'Expected files'[Source], "late", [Hours late] > 24),
                   'Expected files'[Arrival status] = "MISSING")
                   ORDER BY 'Expected files'[Business date], 'Expected files'[Source]""",
    )
    assert found["cards"] == [(2, 1, "FAILED", "2026-11-29", 6)]
    assert [(day, status) for _, day, status, *_ in found["runs"]] == [
        ("2026-11-27", "SUCCEEDED"),
        ("2026-11-28", "SUCCEEDED"),
        ("2026-11-29", "FAILED"),
        ("2026-11-29", "SUCCEEDED"),
        ("2026-11-30", "FAILED"),
    ]
    *_, summary, steps = found["runs"][-1]
    assert "gold dim_store: ConnectionError: SQL Server stopped" in summary and steps >= 1
    assert found["missing"] == [
        (day, source, True)
        for day in ("2026-11-29", "2026-11-30")
        for source in ("crm_customers", "pos_sales", "returns")
    ]


def _check_the_health_page(conn, found: dict[str, list[tuple]]) -> None:
    """Task 49: failed runs, late files, rejected rows by rule and the score history equal SQL."""
    counts = """SELECT (SELECT COUNT(*) FROM gold.vw_pipeline_run WHERE status = 'FAILED'),
                       (SELECT COUNT(*) FROM gold.vw_expected_file WHERE is_late = 1),
                       (SELECT COUNT(*) FROM gold.vw_expected_file WHERE is_missing = 1)"""
    assert found["health"] == _sql(conn, counts) == [(0, 28, 0)]  # a replay: all 28 files are late
    rules = """SELECT rule_code, SUM(rows_found) FROM gold.vw_rejected_rows WHERE severity = 'REJECT'
               GROUP BY rule_code"""
    assert set(found["rejects"]) == set(_sql(conn, rules)) and len(found["rejects"]) == 11
    history = "SELECT source_name, CONVERT(char(10), as_of_date, 23), score FROM gold.vw_dq_score"
    assert set(found["history"]) == set(_sql(conn, history)) and len(found["history"]) == 28


REGIONS = ("North", "South", "East", "West")
OWN_FIGURES = """EVALUATE ROW("net", [Net sales], "orders", [Order count], "units", [Units sold],
    "returned", [Returned value], "stores", COUNTROWS(Store))"""
# a query that tries to get round the role
ALL_FIGURES = (
    'EVALUATE CALCULATETABLE(ROW("net", [Net sales], "stores", COUNTROWS(Store)), ALL(Store), ALL(Sales))'
)


def _as_each_region(visuals: dict[str, str]) -> dict[str, dict]:
    """Every visual of the report and the figures above, as each regional manager."""
    queries = visuals | {"figures": OWN_FIGURES, "all": ALL_FIGURES}
    return {f"{r} | {name}": {"dax": dax, "role": r} for r in REGIONS for name, dax in queries.items()}


def _check_regions(conn, found: dict[str, list[tuple]], visuals: dict[str, str]) -> None:
    """Task 50: a regional manager sees the figures of their own region, and no visual names another region or
    one of its stores."""
    region_of = dict(_sql(conn, "SELECT store_name, region FROM gold.vw_store"))
    own = {
        region: figures
        for region, *figures in _sql(
            conn,
            """SELECT p.region, SUM(s.net_sales), COUNT(DISTINCT s.order_id), SUM(s.quantity),
                      (SELECT SUM(r.returned_value) FROM gold.vw_returns AS r
                       JOIN gold.vw_store AS q ON q.store_key = r.store_key WHERE q.region = p.region),
                      (SELECT COUNT(*) FROM gold.vw_store AS q WHERE q.region = p.region)
               FROM gold.vw_sales AS s JOIN gold.vw_store AS p ON p.store_key = s.store_key
               GROUP BY p.region""",
        )
    }
    assert set(own) == set(REGIONS)
    for region in REGIONS:
        net, *_, stores = own[region]
        assert found[f"{region} | figures"] == [tuple(own[region])]
        assert found[f"{region} | all"] == [(net, stores)]  # ALL() cannot lift the role's filter
        others = {store for store, r in region_of.items() if r != region} | (set(REGIONS) - {region})
        for name in visuals:
            cells = {cell for row in found[f"{region} | {name}"] for cell in row if isinstance(cell, str)}
            assert not cells & others, f"{name}, seen by {region}"
    # nothing is lost between the regions, and "All regions" sees the whole company
    total = tuple(sum(figures) for figures in zip(*own.values(), strict=True))
    assert found["company"] == [total] and total[0] == Decimal("4980576.86")


def _check_the_new_answers(conn, found: dict[str, list[tuple]]) -> None:
    """Year-over-year, order value by weekday and payment, Denver, return reasons and data trust equal SQL."""
    # last year's figure of a month = that month one year earlier, up to the same day as the newest sale
    until = """FROM gold.vw_sales AS s JOIN gold.vw_date AS d ON d.date_key = s.date_key
               WHERE d.calendar_date <= (SELECT DATEADD(YEAR, -1, MAX(x.calendar_date))
                     FROM gold.vw_sales AS y JOIN gold.vw_date AS x ON x.date_key = y.date_key)"""
    months = _sql(conn, f"SELECT d.year_month + 100, SUM(s.net_sales) {until} GROUP BY d.year_month")
    assert len(months) == 26 and set(found["last_year"]) == set(months)
    assert sum(m[1] for m in months) == Decimal("3107691.19")

    stores = _sql(
        conn,
        f"""WITH l AS (SELECT s.store_key, SUM(s.net_sales) AS net {until} GROUP BY s.store_key),
                 t AS (SELECT s.store_key, SUM(s.net_sales) AS net FROM gold.vw_sales AS s
                       JOIN gold.vw_date AS d ON d.date_key = s.date_key
                       WHERE d.calendar_date >= (SELECT DATEADD(YEAR, 1, MIN(x.calendar_date))
                             FROM gold.vw_sales AS y JOIN gold.vw_date AS x ON x.date_key = y.date_key)
                       GROUP BY s.store_key)
            SELECT p.store_code, l.net, CAST((t.net - l.net) / l.net AS float)
            FROM t JOIN gold.vw_store AS p ON p.store_key = t.store_key
            LEFT JOIN l ON l.store_key = t.store_key""",
    )
    shown = {code: (net, yoy) for code, net, yoy in found["stores"]}
    assert "STR013" not in shown  # Denver has no last year: nothing to compare, not "-100 %"
    for code, net, yoy in stores:
        if code != "STR013":
            assert shown[code][0] == net and float(shown[code][1]) == pytest.approx(yoy, abs=1e-5)

    orders = _sql(
        conn,
        """SELECT d.day_name, s.payment_method, COUNT(DISTINCT s.order_id),
                  CAST(SUM(s.net_sales) / COUNT(DISTINCT s.order_id) AS float)
           FROM gold.vw_sales AS s JOIN gold.vw_date AS d ON d.date_key = s.date_key
           GROUP BY d.day_name, s.payment_method""",
    )
    shown = {(day, method): (count, float(value)) for day, method, count, value in found["orders"]}
    assert len(orders) == 28 == len(shown)
    for day, method, count, value in orders:  # money divided by a count is money: 4 decimals
        assert shown[day, method] == (count, pytest.approx(value, abs=0.0001))

    assert found["denver"] == [(Decimal("2272.99"), 62)]
    opening = _sql(conn, "SELECT open_date FROM gold.vw_store WHERE store_code = 'STR013'")[0][0]
    assert str(opening) == "2026-11-30"  # the fixed date of the Denver page's filter

    reasons = _sql(conn, "SELECT reason, SUM(quantity) FROM gold.vw_returns GROUP BY reason")
    assert set(found["reasons"]) == set(reasons)

    run = _sql(
        conn,
        """SELECT CONVERT(char(10), as_of_date, 23), status, finished_at
           FROM gold.vw_pipeline_run WHERE is_last_success = 1""",
    )[0]
    up_to, status, loaded_at, *counts = found["trust"][0]
    assert (up_to, status) == run[:2]
    assert abs(datetime.fromisoformat(loaded_at) - run[2]) <= timedelta(seconds=1)  # DAX rounds the second
    assert counts == [28, 0, 1]  # 28 files, none rejected; returns is below 0.95
    assert set(found["scores"]) == set(
        _sql(
            conn,
            """SELECT source_name, score, rows_checked, rows_rejected FROM gold.vw_dq_score
               WHERE is_latest = 1""",
        )
    )
    rules = _sql(conn, "SELECT rule_code, SUM(rows_found) FROM gold.vw_rejected_rows GROUP BY rule_code")
    assert set(found["rules"]) == set(rules)


def _a_year_before(day: date) -> date:
    return day.replace(year=day.year - 1, day=28 if (day.month, day.day) == (2, 29) else day.day)


def _to_date(daily: dict[date, Decimal], first: date, last: date) -> tuple:
    """(net sales, last year, growth) of first..last, added up day by day; only days with a year before them
    in the data are compared. Month ends match: 28 February 2025 with 29 February 2024."""

    def total(a: date, b: date) -> Decimal:
        return sum((net for day, net in daily.items() if a <= day <= b), Decimal(0))

    start = min(daily)
    compared = max(first, start.replace(year=start.year + 1))
    if compared > last:
        return total(first, last), Decimal(0), 0.0
    end = _a_year_before(last)
    if (last + timedelta(days=1)).day == 1:
        end = (end.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    before = total(_a_year_before(compared), end)
    return total(first, last), before, float(total(compared, last) / before - 1) if before else 0.0


def _check_any_period(conn, found: dict[str, list[tuple]]) -> None:
    """Task 48: month to date and year to date, and both against last year, on every day of the history,
    for the company and for each region."""
    sales = _sql(
        conn,
        """SELECT p.region, d.calendar_date, SUM(s.net_sales) FROM gold.vw_sales AS s
           JOIN gold.vw_date AS d ON d.date_key = s.date_key
           JOIN gold.vw_store AS p ON p.store_key = s.store_key
           GROUP BY p.region, d.calendar_date""",
    )
    company: dict[date, Decimal] = {}
    for _, day, net in sales:
        company[day] = company.get(day, Decimal(0)) + net
    regions = {r: dict.fromkeys(company, Decimal(0)) for r, _, _ in sales}  # a day without sales counts as 0
    for region, day, net in sales:
        regions[region][day] = net

    rows = [(company, *row) for row in found["each_day"]]
    rows += [(regions[region], *row) for region, *row in found["each_region_day"]]
    assert len(found["each_day"]) == len(company) == 1_102 and len(regions) > 1
    wrong = []
    for daily, key, up_to, *shown in rows:
        day = datetime.strptime(str(key), "%Y%m%d").date()
        month = _to_date(daily, day.replace(day=1), day)
        year = _to_date(daily, day.replace(month=1, day=1), day)
        same = [abs(float(a or 0) - float(b)) < 1e-4 for a, b in zip(shown, month + year, strict=True)]
        if up_to != str(day) or not all(same):
            wrong.append((day, shown, month + year))
    assert wrong == []

    # A period is judged by its last day with sales, whatever days are chosen in it
    chosen = {name: found[f"period_{name}"][0] for name in PERIODS}
    by_day = {row[1]: row[1:] for row in found["each_day"]}
    assert chosen["everything"] == by_day["2026-12-04"]
    assert chosen["quarter"] == by_day["2026-09-30"]
    assert chosen["month"] == by_day["2025-06-30"]
    assert chosen["dates"] == by_day["2025-05-20"]  # 10 February to 20 May: May so far, January to 20 May
    assert chosen["mondays"] == by_day["2026-11-30"]
    assert chosen["next_year"][1:] == (None,) * 6


PERIODS = {
    "everything": "ALL('Date')",
    "quarter": "'Date'[Year quarter] = \"2026 Q3\"",
    "month": "'Date'[year_month] = 202506",
    "dates": 'DATESBETWEEN(\'Date\'[Date], dt"2025-02-10", dt"2025-05-20")',
    "mondays": "'Date'[Weekday] = \"Monday\"",
    "next_year": "'Date'[Year] = 2027",
}


def _check_the_demo(found: dict[str, list[tuple]], visuals: list, names: list[str]) -> None:
    """Task 59: every figure the presenter says (Docs/demo.md) is on the page they show at that moment."""
    checked = 0
    for page, answer in answers().items():
        rows = [row for v, name in zip(visuals, names, strict=True) if v.page == page for row in found[name]]
        shown = [Decimal(str(c)) for r in rows for c in r if isinstance(c, int | float | Decimal)]
        # amounts, percentages and scores (with decimals), and counts of three digits and more; no years
        for text, percent in re.findall(r"(?<![\d.,])(\d[\d,]*\.\d+|\d{1,3},\d{3}|[3-9]\d\d)( %)?", answer):
            said = Decimal(text.replace(",", ""))
            unit = Decimal(1).scaleb(said.as_tuple().exponent)
            values = (v * 100 if percent else v for v in shown)
            assert any(abs(v - said) <= unit / 2 for v in values), f"{page}: {text}{percent} is not shown"
            checked += 1
    assert checked >= 25


@needs_dataset
def test_the_measures_and_the_pages_equal_sql_on_the_real_data(calendar_kept, test_db, env, tmp_path):  # noqa: F811
    conn, run_ids = test_db
    copy_dataset(env)
    code, days = pipeline.run_all(load_settings(), trigger="TEST")
    run_ids += [d.run_id for d in days]
    assert code == 0

    visuals = [v for page in pages().values() for v in page if v.kind != "textbox"]
    behind = {f"{n} {v.page}: {v.label}": v.query() for n, v in enumerate(visuals)}
    found = _dax(
        tmp_path,
        **behind,
        **_as_each_region(behind),
        **{f"check {level}": dax for level, dax in check.DAX.items()},
        company={"dax": OWN_FIGURES, "role": "All regions"},
        **{
            f"period_{name}": f"EVALUATE CALCULATETABLE(ROW({TO_DATE}), {period})"
            for name, period in PERIODS.items()
        },
        each_day=f"""EVALUATE FILTER(SUMMARIZECOLUMNS('Date'[date_key], {TO_DATE}), [up to] <> "")""",
        each_region_day=f"""EVALUATE FILTER(SUMMARIZECOLUMNS(Store[Region], 'Date'[date_key], {TO_DATE}),
                            [up to] <> "")""",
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
        last_year="""EVALUATE FILTER(SUMMARIZECOLUMNS('Date'[year_month], "last year", [Net sales last year]),
                     NOT ISBLANK([last year]))""",
        stores="""EVALUATE SUMMARIZECOLUMNS(Store[Store code], "last year", [Net sales last year],
                  "yoy", ROUND([Net sales YoY %], 6))""",
        orders="""EVALUATE SUMMARIZECOLUMNS('Date'[Weekday], Sales[Payment method], "orders", [Order count],
                  "aov", ROUND([Average order value], 6))""",
        denver="""EVALUATE CALCULATETABLE(ROW("net", [Net sales], "lines", [Order lines]),
                  Store[Store code] = "STR013")""",
        reasons="""EVALUATE SUMMARIZECOLUMNS(Returns[Return reason], "units", [Units returned])""",
        trust="""EVALUATE ROW("up to", [Data loaded up to], "status", [Latest run status],
                 "loaded at", FORMAT([Last successful load], "yyyy-mm-dd hh:nn:ss"),
                 "files", [Files received], "not loaded", [Files not loaded],
                 "below", [Sources below the limit])""",
        scores="""EVALUATE SUMMARIZECOLUMNS('Data quality'[Source], "score", [Data-quality score],
                  "checked", [Rows checked], "rejected", [Rows rejected])""",
        health="""EVALUATE ROW("failed", [Failed runs], "late", [Files late], "missing", [Files missing])""",
        rejects="""EVALUATE SUMMARIZECOLUMNS('Rejected rows'[Rule], "n", [Rows rejected by rule])""",
        history="""EVALUATE SUMMARIZECOLUMNS('Data quality'[Source], 'Data quality'[Score date],
                   "score", [Score by date])""",
        rules="""EVALUATE SUMMARIZECOLUMNS('Rejected rows'[Rule], "found", [Rows found])""",
    )
    # Task 47: no visual of the report is broken or empty
    assert len(behind) > 50 and [name for name in behind if not found[name]] == []
    _check_the_new_answers(conn, found)
    _check_any_period(conn, found)
    _check_the_health_page(conn, found)
    _check_regions(conn, found, behind)
    _check_the_demo(found, visuals, list(behind))

    # Task 51: net sales, order count and average order value, worked out again from silver
    shown = check.from_model({level: found[f"check {level}"] for level in check.DAX})
    expected = check.from_sql(conn)
    assert check.differences(shown, expected) == []
    assert Counter(key.level for key in expected) == {
        "company": 1,
        "year": 4,
        "month": 38,
        "month and store": 458,
    }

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
