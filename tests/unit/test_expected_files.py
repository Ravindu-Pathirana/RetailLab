"""The expected-file calendar in the contracts (Task 69, brief 5.3 and 7.4, ADR 0037): parsing, the
calendar per date, and the copy into audit.expected_file (expected_files.sync)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

import pytest

from brightmart import expected_files
from brightmart.contracts import CONTRACTS_DIR, load_contract, load_contracts, parse_due

CONTRACTS = load_contracts()
MON = date(2026, 11, 30)  # a Monday


def _contract(tmp_path: Path, **changes) -> Path:
    """returns.yaml with its calendar lines replaced: changes = {key: 'yaml value' or None to drop}."""
    lines = [
        line
        for line in (CONTRACTS_DIR / "returns.yaml").read_text(encoding="utf-8").splitlines()
        if not line.startswith(tuple(f"{k}:" for k in changes))
    ]
    lines += [f"{k}: {v}" for k, v in changes.items() if v is not None]
    path = tmp_path / "returns.yaml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_every_source_states_its_calendar():
    assert {s: (c.arrival, c.weekdays, c.due_minutes) for s, c in CONTRACTS.items()} == {
        "crm_customers": ("daily", (), 1860),
        "pos_sales": ("daily", (), 1860),
        "returns": ("daily", (), 1860),
        "store_master": ("on_change", (), 1860),  # stores and products are not daily (brief)
        "erp_products": ("on_change", (), 1860),
    }


@pytest.mark.parametrize(
    "text, minutes", [("D+1 07:00", 1860), ("D+0 23:59", 1439), ("D+2 00:00", 2880), ("D+9 23:59", 14399)]
)
def test_due_is_days_and_a_time_after_the_business_date(text, minutes):
    assert parse_due(text) == minutes


@pytest.mark.parametrize("text", ["07:00", "D+1 7:00", "D+1 24:00", "D-1 07:00", "D+10 07:00", "tomorrow"])
def test_a_due_time_in_another_form_is_refused(text):
    with pytest.raises(ValueError, match="due must look like 'D\\+1 07:00'"):
        parse_due(text)


def test_a_weekly_source_lists_its_weekdays(tmp_path):
    contract = load_contract(_contract(tmp_path, arrival="weekly", weekdays="[Thu, Mon, Mon]"))
    assert contract.weekdays == (1, 4)
    assert contract.scheduled_on(MON)
    assert not contract.scheduled_on(date(2026, 12, 1))  # Tuesday
    assert contract.scheduled_on(date(2026, 12, 3))  # Thursday


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"arrival": "nightly"}, "arrival must be one of"),
        ({"arrival": "weekly"}, "arrival weekly needs weekdays"),
        ({"arrival": "weekly", "weekdays": "[Monday]"}, "arrival weekly needs weekdays"),
        ({"weekdays": "[Mon]"}, "weekdays is only for arrival weekly"),
        ({"due": None}, "due is missing"),
        ({"due": "'07:00'"}, "returns.yaml: due must look like"),
    ],
)
def test_a_contract_with_a_broken_calendar_is_refused(tmp_path, changes, message):
    with pytest.raises(ValueError, match=message):
        load_contract(_contract(tmp_path, **changes))


def test_daily_is_scheduled_every_day_and_on_change_never():
    assert all(CONTRACTS["pos_sales"].scheduled_on(date(2026, 11, d)) for d in range(1, 31))
    assert not any(CONTRACTS["store_master"].scheduled_on(date(2026, 11, d)) for d in range(1, 31))


def test_due_at_is_the_time_after_the_business_dates_midnight():
    assert CONTRACTS["pos_sales"].due_at(MON) == datetime(2026, 12, 1, 7, 0)


# --- the copy into audit.expected_file ----------------------------------------------------------------------


class Recorder:
    def __init__(self, fail_on: str | None = None):
        self.calls: list[tuple] = []
        self.committed = self.rolled_back = False
        self.fail_on = fail_on

    def cursor(self):
        return self

    def execute(self, sql, *params):
        if self.fail_on and self.fail_on in sql:
            raise RuntimeError("table missing")
        self.calls.append((" ".join(sql.split()), params))
        return self

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True


def test_calendar_rows_are_one_per_source_with_weekdays_as_text():
    weekly = dict(CONTRACTS, returns=replace(CONTRACTS["returns"], arrival="weekly", weekdays=(1, 4)))
    assert expected_files.calendar_rows(weekly) == [
        ("crm_customers", "daily", None, 1860),
        ("erp_products", "on_change", None, 1860),
        ("pos_sales", "daily", None, 1860),
        ("returns", "weekly", "1,4", 1860),
        ("store_master", "on_change", None, 1860),
    ]


def test_sync_merges_every_source_then_deletes_the_others_in_one_transaction():
    conn = Recorder()
    expected_files.sync(conn, CONTRACTS)

    merges = [params for sql, params in conn.calls if sql.startswith("MERGE audit.expected_file")]
    assert merges == expected_files.calendar_rows(CONTRACTS)
    sql, params = conn.calls[-1]
    assert sql.startswith("DELETE audit.expected_file WHERE source_name NOT IN") and params == tuple(
        sorted(CONTRACTS)
    )
    assert conn.committed


def test_a_failed_sync_is_rolled_back_and_raised():
    conn = Recorder(fail_on="DELETE")
    with pytest.raises(RuntimeError):
        expected_files.sync(conn, CONTRACTS)
    assert conn.rolled_back and not conn.committed


def test_the_sql_calendar_matches_the_python_one():
    """gold.vw_expected_file must read the calendar as Contract.scheduled_on does."""
    sql = (Path(__file__).resolve().parents[2] / "sql" / "gold" / "320_reporting_views.sql").read_text()
    view = sql.split("CREATE OR ALTER VIEW gold.vw_expected_file", 1)[1].split("\nGO", 1)[0]
    assert "WHEN e.arrival = 'daily' THEN 1" in view
    assert "CHARINDEX(CAST(d.day_of_week AS char(1)), e.weekdays) > 0" in view  # ISO weekday, Mon = 1
    assert "fl.first_loaded_date >= d.calendar_date" in view  # on_change: until the first one is loaded
    assert "DATEADD(MINUTE, e.due_minutes" in view
