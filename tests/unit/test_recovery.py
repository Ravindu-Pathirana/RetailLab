"""Reprocess a file, rebuild a month (Task 39, brief 2.5, ADR 0034) without SQL Server: the month and totals
helpers, the CLI arguments, checking an archived copy by its logged name, and the alerts of such runs.
Behaviour against SQL Server: tests/e2e/test_recovery.py."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from brightmart import alerts, audit
from brightmart.cli import build_parser
from brightmart.config import load_settings
from brightmart.contracts import load_contracts
from brightmart.ingest.validate import validate_file
from brightmart.paths import LandedFile
from brightmart.pipeline import DayResult
from brightmart.recovery import Totals, compare, month_range, parse_month

REPO = Path(__file__).resolve().parents[2]
REBUILD = (REPO / "sql" / "gold" / "340_rebuild_month.sql").read_text(encoding="utf-8")


@pytest.mark.parametrize(("text", "key"), [("2026-11", 202611), ("2023-01", 202301), (" 2026-12 ", 202612)])
def test_a_month_is_yyyy_mm(text, key):
    assert parse_month(text) == key


@pytest.mark.parametrize("text", ["2026-13", "2026-00", "202611", "2026-1", "Nov 2026", ""])
def test_anything_else_is_refused(text):
    with pytest.raises(ValueError, match="YYYY-MM"):
        parse_month(text)


def test_the_month_range_crosses_the_year_end():
    assert month_range(202611) == (date(2026, 11, 1), date(2026, 12, 1))
    assert month_range(202612) == (date(2026, 12, 1), date(2027, 1, 1))


def test_the_cli_refuses_a_bad_month_before_connecting(capsys):
    with pytest.raises(SystemExit) as stop:
        build_parser().parse_args(["rebuild-month", "2026-13"])
    assert stop.value.code == 2 and "YYYY-MM" in capsys.readouterr().err


def test_the_cli_takes_a_file_id_or_a_name():
    args = build_parser().parse_args(["reprocess-file", "sales_20261128.csv", "--dry-run"])
    assert (args.command, args.file, args.dry_run, args.trigger) == (
        "reprocess-file",
        "sales_20261128.csv",
        True,
        "MANUAL",
    )


def _totals(lines=3, net="22.30") -> Totals:
    return Totals(lines, 4, Decimal(net), 1, 1, Decimal("3.15"))


def test_equal_totals_say_unchanged_others_show_both():
    assert compare("gold", _totals(), _totals()) == (
        "gold totals unchanged (3 sale lines, 4 units, net 22.30; 1 returns, 1 units, 3.15)"
    )
    changed = compare("month 2026-11", _totals(), _totals(2, "9.80"))
    assert changed.startswith("month 2026-11 totals CHANGED: before 3 sale lines")
    assert "after 2 sale lines, 4 units, net 9.80" in changed


def test_an_archived_copy_with_a_number_is_checked_by_its_logged_name(data_root):
    """An archived copy may be named sales_20261128__2.csv (ADR 0006): the contract checks the logged name."""
    folder = data_root / "Archive" / "pos_sales" / "2026" / "11" / "28"
    folder.mkdir(parents=True)
    contract = load_contracts()["pos_sales"]
    header = ",".join(contract.required_columns[next(iter(contract.required_columns))])
    path = folder / "sales_20261128__2.csv"
    path.write_text(header + "\n", encoding="utf-8")
    landed = LandedFile("pos_sales", date(2026, 11, 28), path)

    assert not validate_file(landed, contract).ok  # its own name does not match the contract
    assert validate_file(landed, contract, logged_name="sales_20261128.csv").ok


def test_a_run_type_must_be_known():
    with pytest.raises(ValueError, match="run type"):
        audit.start_run(object(), date(2026, 11, 28), "TEST", "BACKFILL")


def test_a_reprocess_or_rebuild_run_alerts_only_when_it_fails(env, monkeypatch):
    """No FILE_MISSING (no files are expected for its date) and no DQ alert again for an old file."""
    looked = []
    monkeypatch.setattr(alerts, "files_seen", lambda conn, as_of: looked.append("files") or (set(), set()))
    monkeypatch.setattr(alerts, "low_scores", lambda conn, run_id: looked.append("scores") or [])
    monkeypatch.setattr(alerts, "record", lambda *args: None)
    contracts = load_contracts()
    for run_type in ("REPROCESS", "REBUILD"):
        ok = DayResult(as_of=date(2026, 11, 1), run_id=7, status="SUCCEEDED", run_type=run_type)
        failed = DayResult(as_of=date(2026, 11, 1), run_id=8, status="FAILED", run_type=run_type)
        assert alerts.raise_alerts(None, load_settings(), ok, sorted(contracts), contracts) == []
        found = alerts.raise_alerts(None, load_settings(), failed, sorted(contracts), contracts)
        assert [a.alert_type for a in found] == ["RUN_FAILED"]
    assert looked == []


def test_the_rebuild_deletes_and_reloads_in_one_transaction_with_the_daily_loads():
    body = REBUILD.split("CREATE OR ALTER PROCEDURE gold.usp_rebuild_month", 1)[1]
    transaction = body.split("BEGIN TRANSACTION;", 1)[1].split("COMMIT;", 1)[0]
    steps = re.findall(r"DELETE (?:r\s+FROM )?gold\.(\w+)|EXEC gold\.(\w+)", transaction)
    assert [a or b for a, b in steps] == [
        "fact_returns",  # returns first: they point at the sale lines (FK)
        "fact_sales",
        "usp_load_fact_sales",  # one definition of every amount and key: the daily loads, by month
        "usp_load_fact_returns",
    ]
    assert transaction.count("@month_key = @month_key") == 2


@pytest.mark.parametrize("proc", ["310_fact_sales.sql", "311_fact_returns.sql"])
def test_a_month_load_never_moves_the_watermark(proc):
    text = (REPO / "sql" / "gold" / proc).read_text(encoding="utf-8")
    assert re.search(r"IF @month_key IS NULL\s+EXEC audit\.usp_move_watermark", text)
