"""Date parser against the real test database (Task 18, requirement 3.1, ADR 0011).

Valid dates are exactly YYYY-MM-DD, DD/MM/YYYY (so 03/11/2026 is 3 November) and YYYYMMDD; anything else is
rejected (N/A, yesterday, 2026-02-30, 12-03-26). Cases come from the brief and Docs/data_profile.md.

Run locally: pytest -m e2e tests/e2e/test_date_parser.py
The last test replays the real dataset into RetailDW_Test (about 15 s) and compares the SQL parser with an
independent Python parser on every distinct date value; it is skipped when there is no dataset.
"""

from __future__ import annotations

import re
from datetime import date, datetime

import pytest

from brightmart import pipeline
from brightmart.config import load_settings
from tests.e2e.conftest import copy_dataset, needs_dataset

pytestmark = pytest.mark.e2e

FORMATS = [  # the brief's three formats; re.ASCII so that \d is 0-9 only, like [0-9] in SQL
    (r"\d{4}-\d{2}-\d{2}", "%Y-%m-%d"),
    (r"\d{2}/\d{2}/\d{4}", "%d/%m/%Y"),
    (r"\d{8}", "%Y%m%d"),
]


def reference_date(raw: str | None) -> date | None:
    """An independent Python version of the rule, to check the SQL against on real data."""
    text = (raw or "").strip(" \t\r\n ")
    for pattern, fmt in FORMATS:
        if re.fullmatch(pattern, text, re.ASCII):
            try:
                return datetime.strptime(text, fmt).date()
            except ValueError:  # the right shape but an impossible day: 2026-02-30, 31/31/2026
                return None
    return None


@pytest.fixture
def cur(env):
    """A cursor on the test database inside a transaction that is always rolled back."""
    from brightmart.db import connect

    settings = load_settings()
    conn = connect(settings, settings.test_sql_database)
    try:
        yield conn.cursor()
    finally:
        conn.rollback()
        conn.close()


def _parse(cur, raw):
    return cur.execute("SELECT value FROM silver.fn_parse_date(?)", raw).fetchone()[0]


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("2026-11-03", date(2026, 11, 3)),
        ("03/11/2026", date(2026, 11, 3)),  # DD/MM/YYYY: 3 November, not 11 March
        ("20261103", date(2026, 11, 3)),
        ("05/06/2025", date(2025, 6, 5)),  # day <= 12 is still day first
        ("28/11/2026", date(2026, 11, 28)),
        (" 2026-11-28 ", date(2026, 11, 28)),  # spaces around are cleaning, not a format
        ("2024-02-29", date(2024, 2, 29)),  # leap year
        ("29/02/2024", date(2024, 2, 29)),
        ("20240229", date(2024, 2, 29)),
    ],
)
def test_the_three_formats_are_read(cur, raw, expected):
    assert _parse(cur, raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "N/A",
        "yesterday",
        "2026-02-30",  # impossible day
        "12-03-26",  # 2-digit year, order unknown
        "31/31/2026",
        "2025-02-29",  # not a leap year
        "29/02/2025",
        "20250229",
        "2026-13-01",
        "00000000",
        "",
        "   ",
        None,
        "3/11/2026",  # one-digit day: not DD/MM/YYYY
        "2026-1-5",
        "2026/11/03",
        "03-11-2026",
        "11/03/26",
        "2026-11-03T10:00:00",  # a timestamp is not a date
        "2026-11-03x",
        "202611031",
        "２０２６-１１-０３",  # full-width digits look like digits, but are not [0-9]
    ],
)
def test_everything_else_is_rejected(cur, raw):
    assert _parse(cur, raw) is None


@pytest.mark.parametrize(
    "session", ["SET DATEFORMAT mdy", "SET DATEFORMAT ydm", "SET LANGUAGE us_english", "SET LANGUAGE British"]
)
def test_result_does_not_depend_on_the_session_settings(cur, session):
    cur.execute(session)
    assert _parse(cur, "03/11/2026") == date(2026, 11, 3)
    assert _parse(cur, "2026-11-03") == date(2026, 11, 3)
    assert _parse(cur, "13/01/2026") == date(2026, 1, 13)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("2026-11-28T16:07:55", datetime(2026, 11, 28, 16, 7, 55)),
        (" 2024-05-26T14:33:41 ", datetime(2024, 5, 26, 14, 33, 41)),
        ("2026-11-28 16:07:55", None),  # only the CRM's ISO form
        ("2026-11-28", None),
        ("2026-11-28T25:00:00", None),
        ("2026-02-30T10:00:00", None),
        ("", None),
        (None, None),
    ],
)
def test_crm_timestamp(cur, raw, expected):
    assert cur.execute("SELECT value FROM silver.fn_parse_timestamp(?)", raw).fetchone()[0] == expected


def test_reference_parser_agrees_with_the_brief():
    """The Python reference used on real data below follows the same rule."""
    assert reference_date("03/11/2026") == date(2026, 11, 3)
    assert reference_date("20261103") == date(2026, 11, 3)
    assert [reference_date(v) for v in ("N/A", "yesterday", "2026-02-30", "12-03-26", "")] == [None] * 5


DATE_COLUMNS = [  # clean view, bronze table, column
    ("v_clean_pos_sales", "pos_sales", "order_date"),
    ("v_clean_returns", "returns", "return_date"),
    ("v_clean_store_master", "store_master", "open_date"),
]


@needs_dataset
def test_every_real_date_is_parsed_like_the_reference(test_db, env):
    conn, run_ids = test_db
    copy_dataset(env)
    code, days = pipeline.run_all(load_settings(), trigger="TEST", bronze_only=True)
    run_ids += [d.run_id for d in days]
    assert code == 0
    cur = conn.cursor()
    runs = f"v.run_id IN ({', '.join(str(int(r)) for r in run_ids)})"

    rejected = {}
    for view, bronze, column in DATE_COLUMNS:
        pairs = cur.execute(
            f"SELECT DISTINCT b.{column}, v.{column} FROM silver.{view} AS v JOIN bronze.{bronze} AS b "
            f"ON b.file_id = v.file_id AND b.source_row_num = v.source_row_num WHERE {runs}"
        ).fetchall()
        wrong = [(raw, parsed) for raw, parsed in pairs if parsed != reference_date(raw)]
        assert wrong == [], f"{view}.{column}: SQL and reference disagree on {wrong[:5]}"
        rejected[column] = {raw for raw, parsed in pairs if parsed is None}

    # the brief's and the data profile's bad values are rejected, and nothing else
    assert {"N/A", "", "12-03-26"} <= rejected["order_date"]
    assert any(re.fullmatch(p, r or "") for r in rejected["order_date"] for p, _ in FORMATS), (
        "impossible dates such as 2026-02-30 are in the data and rejected"
    )
    assert rejected["return_date"] == {"yesterday"}
    assert rejected["open_date"] == set()

    # CRM updated_at: one consistent format, every value parsed
    assert (
        cur.execute(
            f"SELECT COUNT(*) FROM silver.v_clean_crm_customer AS v "
            f"WHERE {runs} AND v.updated_at_source IS NULL"
        ).fetchone()[0]
        == 0
    )
