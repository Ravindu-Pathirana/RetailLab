"""gold.dim_date, the calendar of the star schema (Task 26, requirement 4.1, ADR 0019).

The brief asks for sales and returns facts "with date, store, product and customer dimensions" (4.1), sales by
weekday (business question 3) and year-over-year, month-to-date and year-to-date figures in Power BI (7.3).
gold.usp_fill_dim_date adds whole calendar years without gaps; gold.usp_load_dim_date sizes the calendar from
the sales and returns in silver and the as-of date, to the end of the next year.

Run locally: pytest -m e2e tests/e2e/test_dim_date.py
Each case runs in a transaction that is rolled back (fixture `db` in conftest.py): the build's calendar
(the current year and the next) is there at the start, plus the seed sale of 2026-11-20.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta

import pyodbc
import pytest

pytestmark = pytest.mark.e2e

MONTHS = list(calendar.month_name)[1:]  # English, whatever the locale of the machine running the test
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def fill(cur, date_from: str, date_to: str) -> int:
    return cur.execute(
        "SET NOCOUNT ON; DECLARE @n int; EXEC gold.usp_fill_dim_date ?, ?, @n OUTPUT; SELECT @n",
        date_from,
        date_to,
    ).fetchone()[0]


def load(cur, as_of: str) -> int:
    return cur.execute(
        "SET NOCOUNT ON; DECLARE @n int; EXEC gold.usp_load_dim_date ?, @n OUTPUT; SELECT @n", as_of
    ).fetchone()[0]


def calendar_range(cur) -> tuple[date, date, int, int]:
    """(first day, last day, rows, distinct days)."""
    return tuple(
        cur.execute(
            "SELECT MIN(calendar_date), MAX(calendar_date), COUNT(*), COUNT(DISTINCT calendar_date) "
            "FROM gold.dim_date"
        ).fetchone()
    )


def expected_row(d: date) -> dict:
    """The row for day d, worked out in Python, independently of SQL Server."""
    iso_year, iso_week, dow = d.isocalendar()
    month = MONTHS[d.month - 1]
    q = (d.month - 1) // 3 + 1
    return dict(
        date_key=int(d.strftime("%Y%m%d")),
        calendar_date=d,
        year=d.year,
        quarter=q,
        quarter_name=f"Q{q}",
        year_quarter=f"{d.year} Q{q}",
        month=d.month,
        month_name=month,
        month_short=month[:3],
        year_month=d.year * 100 + d.month,
        year_month_name=f"{month[:3]} {d.year}",
        month_start_date=d.replace(day=1),
        month_end_date=d.replace(day=calendar.monthrange(d.year, d.month)[1]),
        day_of_month=d.day,
        day_of_year=d.timetuple().tm_yday,
        day_of_week=dow,
        day_name=DAYS[dow - 1],
        day_short=DAYS[dow - 1][:3],
        is_weekend=dow >= 6,
        iso_week=iso_week,
        iso_year=iso_year,
        week_start_date=d - timedelta(days=dow - 1),
        same_weekday_last_year=d - timedelta(days=364),
    )


def test_the_build_leaves_a_calendar_of_whole_years_without_gaps(db):
    cur, _, _ = db
    first, last, rows, days = calendar_range(cur)
    assert (first.month, first.day, last.month, last.day) == (1, 1, 12, 31)
    assert rows == days == (last - first).days + 1


def test_every_column_matches_python_whatever_the_session_language_and_first_weekday(db):
    """DATENAME, FORMAT and DATEPART(weekday) would give 'novembre' and Sunday = 1 here."""
    cur, _, _ = db
    cur.execute("SET LANGUAGE French; SET DATEFIRST 7;")
    assert fill(cur, "2023-03-15", "2028-06-30") > 0  # whole years 2023-2028, made under these settings
    cur.execute("SET LANGUAGE us_english; SET DATEFIRST 7;")
    cur.execute("SELECT * FROM gold.dim_date ORDER BY calendar_date")
    columns = [c[0] for c in cur.description]
    rows = [dict(zip(columns, r, strict=True)) for r in cur.fetchall()]
    first, last = rows[0]["calendar_date"], rows[-1]["calendar_date"]
    assert first == date(2023, 1, 1) and last >= date(2028, 12, 31)
    assert len(rows) == (last - first).days + 1
    wrong = [(r["calendar_date"], r) for r in rows if r != expected_row(r["calendar_date"])]
    assert not wrong, wrong[:3]


@pytest.mark.parametrize(
    "day, values",
    [
        # Day 0: a Friday in ISO week 48
        (
            "2026-11-27",
            dict(date_key=20261127, day_name="Friday", day_of_week=5, iso_week=48, is_weekend=False),
        ),
        # leap day; 364 days back is the Thursday of the year before
        ("2024-02-29", dict(day_of_year=60, day_name="Thursday", same_weekday_last_year=date(2023, 3, 2))),
        # 2026 has 53 ISO weeks: its last days, and 1-3 January 2027, are week 53 of ISO year 2026
        ("2027-01-03", dict(year=2027, iso_year=2026, iso_week=53, week_start_date=date(2026, 12, 28))),
        # and 29 December 2025 starts week 1 of ISO year 2026
        ("2025-12-29", dict(year=2025, iso_year=2026, iso_week=1, day_of_week=1)),
        ("2026-11-29", dict(day_name="Sunday", day_short="Sun", day_of_week=7, is_weekend=True)),
        ("2026-12-31", dict(year_quarter="2026 Q4", year_month=202612, year_month_name="Dec 2026")),
    ],
)
def test_known_days(db, day, values):
    cur, _, _ = db
    fill(cur, "2023-01-01", "2027-12-31")
    cur.execute(f"SELECT {', '.join(values)} FROM gold.dim_date WHERE calendar_date = ?", day)
    assert dict(zip(values, cur.fetchone(), strict=True)) == values


def test_filling_again_adds_nothing_and_never_changes_a_day(db):
    cur, _, _ = db
    fill(cur, "2024-01-01", "2026-12-31")
    before = cur.execute("SELECT CHECKSUM_AGG(BINARY_CHECKSUM(*)), COUNT(*) FROM gold.dim_date").fetchone()
    assert fill(cur, "2024-05-01", "2024-05-31") == 0
    assert (
        cur.execute("SELECT CHECKSUM_AGG(BINARY_CHECKSUM(*)), COUNT(*) FROM gold.dim_date").fetchone()
        == before
    )


def test_an_older_date_fills_every_year_up_to_the_calendar_so_there_is_no_gap(db):
    cur, _, _ = db
    _, last, _, _ = calendar_range(cur)
    fill(cur, "2010-06-15", "2010-06-15")  # one day, 15 years before the calendar starts
    first, last_after, rows, days = calendar_range(cur)
    assert (first, last_after) == (date(2010, 1, 1), last)
    assert rows == days == (last - first).days + 1


def test_the_load_covers_every_sale_and_return_in_silver_to_the_end_of_next_year(db):
    """Older history arriving (a sale of 2019, a return of 2018) widens the calendar back to 1 January of
    the oldest; the as-of date sets the end: 31 December of the next year."""
    cur, make_file, run_id = db
    lineage = f"'2026-11-27', {make_file()}, 1, {run_id}"
    cols = "landing_date, file_id, source_row_num, run_id"
    cur.execute(
        "INSERT silver.sales_line (order_id, line_number, order_date, store_code, customer_id, product_sku, "
        f"quantity, unit_price, discount_pct, payment_method, {cols}) "
        f"VALUES ('SO2', 1, '2019-05-01', 'STR001', NULL, 'SKU-1', 1, 2.00, 0, 'Card', {lineage})"
    )
    cur.execute(
        "INSERT silver.return_line (return_id, order_id, line_number, return_date, quantity, reason, "
        f"{cols}) "
        f"VALUES ('RT9', 'SO1', 1, '2018-12-31', 1, 'Damaged', {lineage})"
    )
    built_last = calendar_range(cur)[1]  # the build's calendar ends with next year, counted from today
    load(cur, "2026-12-04")
    first, last, rows, days = calendar_range(cur)
    assert (first, last) == (date(2018, 1, 1), max(built_last, date(2027, 12, 31)))
    assert rows == days == (last - first).days + 1
    assert load(cur, "2026-12-05") == 0  # the next day: nothing new
    # a run in a new year: the calendar grows to the end of the year after it
    assert load(cur, "2040-01-02") == (date(2041, 12, 31) - last).days
    assert calendar_range(cur)[1] == date(2041, 12, 31)


def test_a_reversed_or_missing_range_is_refused(db):
    cur, _, _ = db
    with pytest.raises(pyodbc.Error, match="50061"):
        fill(cur, "2026-12-31", "2026-01-01")
    with pytest.raises(pyodbc.Error, match="50061"):
        cur.execute("EXEC gold.usp_fill_dim_date NULL, '2026-01-01'")


def test_a_wrong_date_key_is_refused(db):
    cur, _, _ = db
    # a database built in a later year does not have the day copied below
    fill(cur, "2026-01-01", "2026-12-31")
    with pytest.raises(pyodbc.IntegrityError, match="CK_gold_dim_date_key"):
        cur.execute(
            "INSERT gold.dim_date SELECT 20991231, '2099-12-30', year, quarter, quarter_name, year_quarter, "
            "month, month_name, month_short, year_month, year_month_name, month_start_date, month_end_date, "
            "day_of_month, day_of_year, day_of_week, day_name, day_short, is_weekend, iso_week, iso_year, "
            "week_start_date, same_weekday_last_year FROM gold.dim_date WHERE date_key = 20261127"
        )
