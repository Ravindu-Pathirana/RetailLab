"""E-mail alerts (Task 37, brief 5.3): what is reported and how it is sent. CI-only, no SQL Server: mail
goes to the in-process fake server of tests/fake_smtp.py through the real smtplib code. The audit queries
and audit.alert_log are tested against SQL Server in tests/e2e/test_alerts.py.
"""

from __future__ import annotations

import socket
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from brightmart import alerts, db, pipeline
from brightmart.alerts import Alert, LowScore, build_alerts, deliver, missing_sources, raise_alerts
from brightmart.cli import main
from brightmart.config import load_settings
from brightmart.contracts import load_contract, load_contracts
from brightmart.ingest.process import FileOutcome
from brightmart.pipeline import DayResult
from brightmart.transform import LayerResult
from tests.fake_smtp import smtp  # noqa: F401 (a fixture)

CONTRACTS = load_contracts()
ALL = sorted(CONTRACTS)
DAY0 = date(2026, 11, 27)


def _day(status="SUCCEEDED", **kwargs) -> DayResult:
    return DayResult(
        as_of=date(2026, 11, 28), run_id=42, status=status, message="3 files: 3 LOADED", **kwargs
    )


def _score(source="returns", score=0.8235, **kwargs) -> LowScore:
    values = dict(threshold=0.95, rows_checked=85, rows_rejected=14, rows_warned=2, files_rejected=0)
    return LowScore(source, score, **(values | kwargs))


# --- the expected-file calendar (contracts) -------------------------------------------------------------


def test_daily_and_on_change_sources():
    arrival = {source: contract.arrival for source, contract in CONTRACTS.items()}
    assert arrival == {
        "crm_customers": "daily",
        "pos_sales": "daily",
        "returns": "daily",
        "store_master": "on_change",  # a snapshot only when a store changes (27 and 30 Nov in the data)
        "erp_products": "on_change",  # 27 and 29 Nov
    }


def test_a_contract_without_a_valid_arrival_is_refused(tmp_path: Path):
    text = (Path(__file__).resolve().parents[2] / "config" / "contracts" / "returns.yaml").read_text()
    bad = tmp_path / "returns.yaml"
    bad.write_text(text.replace("arrival: daily", "arrival: nightly"))
    with pytest.raises(ValueError, match="arrival must be one of"):
        load_contract(bad)


def test_a_daily_source_without_a_file_for_the_date_is_missing():
    arrived = {"crm_customers", "pos_sales"}  # no returns file today
    assert missing_sources(CONTRACTS, ALL, arrived, set(ALL), DAY0) == ["returns"]


def test_an_on_change_source_is_missing_only_until_its_first_file_is_loaded():
    daily = {"crm_customers", "pos_sales", "returns"}
    assert missing_sources(CONTRACTS, ALL, daily, set(ALL), DAY0) == []  # no stores today: fine
    assert missing_sources(CONTRACTS, ALL, daily, daily, DAY0) == ["erp_products", "store_master"]


def test_a_weekly_source_is_missing_only_on_its_weekdays():
    """Task 69: the calendar can say Mondays only (2026-11-30 is a Monday)."""
    weekly = {"returns": replace(CONTRACTS["returns"], arrival="weekly", weekdays=(1,))}
    assert missing_sources(weekly, ["returns"], set(), {"returns"}, date(2026, 11, 30)) == ["returns"]
    assert missing_sources(weekly, ["returns"], set(), {"returns"}, date(2026, 12, 1)) == []


def test_only_the_sources_of_the_run_are_checked():
    assert missing_sources(CONTRACTS, ["pos_sales"], set(), set(), DAY0) == ["pos_sales"]


# --- what each alert says -------------------------------------------------------------------------------


def test_a_clean_run_raises_nothing(env):
    assert build_alerts(_day(), [], [], CONTRACTS, load_settings()) == []


def test_a_failed_run_lists_the_failed_files_and_steps(env):
    day = _day(
        "FAILED",
        files=[
            FileOutcome("sales_20261128.csv", "pos_sales", "FAILED", reason="PermissionError: file is open"),
            FileOutcome("returns_20261128.json", "returns", "LOADED", file_id=9, rows=10),
        ],
        layers=LayerResult(
            steps=[
                ("gold dim_store", "FAILED", "ConnectionError: SQL Server stopped"),
                ("gold fact_sales", "SKIPPED", "waits for gold dim_store (FAILED)"),
                ("gold dim_product", "SUCCEEDED", None),
            ]
        ),
    )

    (alert,) = build_alerts(day, [], [], CONTRACTS, load_settings())

    assert alert.alert_type == "RUN_FAILED" and alert.subject == "Run FAILED for 2026-11-28 (run 42)"
    assert "pos_sales/sales_20261128.csv: PermissionError: file is open" in alert.body
    assert "returns_20261128.json" not in alert.body  # loaded fine
    assert "gold dim_store: FAILED - ConnectionError: SQL Server stopped" in alert.body
    assert "gold fact_sales: SKIPPED - waits for gold dim_store (FAILED)" in alert.body
    assert "gold dim_product" not in alert.body
    assert "SELECT * FROM audit.v_run_log WHERE run_id = 42;" in alert.body


def test_a_missing_file_says_where_it_was_expected(env):
    settings = load_settings()

    (alert,) = build_alerts(_day(), ["returns", "store_master"], [], CONTRACTS, settings)

    assert alert.alert_type == "FILE_MISSING"
    assert alert.subject == "Missing file for 2026-11-28 (run 42): returns, store_master"
    assert f"returns: a file every day in {settings.landing}\\returns\\2026\\11\\28" in alert.body
    assert "store_master: a first full snapshot (none was ever loaded)" in alert.body
    assert r"returns_(history_\d{8}|\d{8})\.json" in alert.body


def test_a_low_score_shows_the_score_the_counts_and_the_main_rules(env):
    score = _score(top_rules=(("RETURN_QTY_EXCEEDS_SOLD", 10), ("RETURN_DATE_INVALID", 4)))

    (alert,) = build_alerts(_day(), [], [score], CONTRACTS, load_settings())

    assert alert.alert_type == "DQ_SCORE_LOW"
    assert alert.subject == "Low data-quality score for 2026-11-28 (run 42): returns 0.8235 (threshold 0.95)"
    assert "returns: 0.8235 (85 rows received, 14 rejected, 2 warned, 0 file(s) rejected)" in alert.body
    assert "most rejected by: RETURN_QTY_EXCEEDS_SOLD 10, RETURN_DATE_INVALID 4" in alert.body
    assert "SELECT * FROM audit.v_dq_error WHERE run_id = 42;" in alert.body


def test_one_mail_per_kind_in_a_fixed_order(env):
    found = build_alerts(
        _day("FAILED"), ["returns"], [_score(), _score("pos_sales", 0.9)], CONTRACTS, load_settings()
    )
    assert [a.alert_type for a in found] == ["RUN_FAILED", "FILE_MISSING", "DQ_SCORE_LOW"]
    assert "returns 0.8235, pos_sales 0.9000" in found[2].subject


# --- sending ---------------------------------------------------------------------------------------------


def test_an_alert_is_mailed_to_alert_to(smtp):  # noqa: F811
    alert = deliver(load_settings(), Alert("RUN_FAILED", "Run FAILED for 2026-11-28 (run 42)", "body text"))

    assert alert.status == "SENT" and alert.error is None
    (mail,) = smtp.messages
    assert mail["To"] == "ops@brightmart.local" and mail["From"] == "pipeline@brightmart.local"
    assert mail["Subject"] == "[BrightMart pipeline] Run FAILED for 2026-11-28 (run 42)"
    assert mail.get_content().strip() == "body text"


def test_no_alert_to_means_not_sent(env):
    alert = deliver(load_settings(), Alert("RUN_FAILED", "s", "b"))
    assert (alert.status, alert.error) == ("NOT_SENT", "ALERT_TO is not set")


def test_an_unreachable_mail_server_is_recorded_and_never_raises(env, monkeypatch):
    with socket.socket() as s:  # a free port with nobody listening
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SMTP_PORT", str(port))
    monkeypatch.setenv("ALERT_TO", "ops@brightmart.local")

    alert = deliver(load_settings(), Alert("RUN_FAILED", "s", "b"))

    assert alert.status == "FAILED" and alert.error.startswith("ConnectionRefusedError")


def test_a_file_that_failed_before_it_was_logged_is_not_missing(env, monkeypatch):
    """Held open by another program, it could not be read or hashed, so it has no file_log row (Task 38)."""
    from brightmart import alerts

    monkeypatch.setattr(alerts, "files_seen", lambda conn, as_of: (set(), {"store_master", "erp_products"}))
    monkeypatch.setattr(alerts, "low_scores", lambda conn, run_id: [])
    monkeypatch.setattr(alerts, "record", lambda *args: None)
    held = FileOutcome("sales_20261128.csv", "pos_sales", "FAILED", reason="PermissionError: denied")

    found = raise_alerts(_BrokenConn(), load_settings(), _day("FAILED", files=[held]), ALL, CONTRACTS)

    assert [a.alert_type for a in found] == ["RUN_FAILED", "FILE_MISSING"]
    assert found[1].subject.endswith(": crm_customers, returns")  # not pos_sales: it is there, and failed
    assert "sales_20261128.csv" in found[0].body


class _BrokenConn:
    """SQL Server went away: every statement fails."""

    def __init__(self):
        self.statements = 0

    def cursor(self):
        return self

    def execute(self, *args):
        self.statements += 1
        raise ConnectionError("SQL Server stopped")

    def commit(self):
        pass

    def rollback(self):
        pass


def test_a_failed_run_is_mailed_even_when_the_database_is_gone(smtp):  # noqa: F811
    conn = _BrokenConn()

    found = raise_alerts(conn, load_settings(), _day("FAILED"), ALL, CONTRACTS)

    assert [(a.alert_type, a.status) for a in found] == [("RUN_FAILED", "SENT")]
    assert len(smtp.messages) == 1 and conn.statements == 2  # the audit read and the alert_log row failed


def test_a_run_that_cannot_start_is_mailed_and_fails(smtp, monkeypatch, capsys):  # noqa: F811
    def no_server(settings, database=None):
        raise ConnectionError("SQL Server is not running")

    monkeypatch.setattr(db, "connect", no_server)

    assert main(["run", "--as-of", "2026-11-28"]) == pipeline.EXIT_FAILED

    (mail,) = smtp.messages
    assert mail["Subject"] == "[BrightMart pipeline] Run could not start (as-of 2026-11-28)"
    assert "ConnectionError: SQL Server is not running" in mail.get_content()
    assert "alert RUN_NOT_STARTED SENT" in capsys.readouterr().err


def test_alert_run_not_started_needs_no_database(env):
    alert = alerts.alert_run_not_started(load_settings(), "run-all", OSError("down"))
    assert alert.alert_type == "RUN_NOT_STARTED" and alert.status == "NOT_SENT"
