"""Runs (Task 14): one day, and every day in Landing in date order. CI-only fakes, no SQL Server.

process_file itself is tested in test_skip_duplicates / test_bronze_load_transaction and end to end in
tests/e2e; here it is replaced by a stub that returns the outcome a test asks for.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date

import pytest

from brightmart import db, pipeline
from brightmart.alerts import Alert
from brightmart.cli import main
from brightmart.config import load_settings
from brightmart.ingest.process import FileOutcome, LoadedFile
from brightmart.paths import landing_dates
from brightmart.transform import LayerResult
from tests.conftest import drop_file


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, *params):
        flat = " ".join(sql.split())
        if flat.startswith("INSERT audit.etl_run"):
            self.conn.next_run += 1
            self.conn.runs[self.conn.next_run] = {
                "as_of": params[0],
                "trigger": params[1],
                "status": "RUNNING",
            }
            self._row = (self.conn.next_run,)
        elif flat.startswith("UPDATE audit.etl_run"):
            status, message, run_id = params
            self.conn.runs[run_id].update(status=status, message=message)
        elif flat.startswith("INSERT audit.step_log"):
            run_id, name, source = params
            self.conn.steps.append({"run_id": run_id, "step": name, "source": source, "status": "RUNNING"})
            self._row = (len(self.conn.steps),)
        elif flat.startswith("UPDATE audit.step_log"):
            status, rows, error, file_id, step_id = params
            self.conn.steps[step_id - 1].update(status=status, rows=rows, error=error, file_id=file_id)
        elif "FROM audit.file_log AS f" in flat:  # pipeline.unfinished_dates (Task 40)
            self.conn.unfinished_params = params
            self.conn.unfinished_sql = flat
            until = params[-1] if "landing_date <= ?" in flat else None
            self._rows = [(d,) for d in self.conn.unfinished if until is None or d <= until]
        return self

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._rows


class FakeConn:
    def __init__(self):
        self.runs: dict[int, dict] = {}
        self.steps: list[dict] = []  # step_id = position + 1
        self.next_run = 0
        self.unfinished: list[date] = []  # dates whose files left Landing but whose run never finished
        self.unfinished_params = None
        self.unfinished_sql = ""

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


@pytest.fixture
def fake_db(env, monkeypatch):
    """One fake database for the run; the lock is always granted; process_file is a stub."""
    conn = FakeConn()
    processed: list[str] = []
    statuses: dict[str, str] = {}  # file name -> status the stub returns (default LOADED)

    @contextmanager
    def granted(_conn):
        yield

    def stub(conn_, landed, contract, run_id, archive_root, rejected_root):
        processed.append(landed.path.name)
        status = statuses.get(landed.path.name, "LOADED")
        if status == "CRASH":
            raise PermissionError("file is open in another program")
        landed.path.unlink()  # it leaves Landing, like a move
        return FileOutcome(
            landed.path.name,
            landed.source,
            status,
            file_id=100 + len(processed),
            rows=10 if status == "LOADED" else 0,
            reason="why",
            duplicate_of=LoadedFile(7, "first.json", "x") if status == "SKIPPED_DUPLICATE" else None,
        )

    monkeypatch.setattr(db, "connect", lambda settings, database=None: conn)
    monkeypatch.setattr(pipeline, "pipeline_lock", granted)
    monkeypatch.setattr(pipeline, "close_abandoned_runs", lambda c: 0)
    monkeypatch.setattr(pipeline, "process_file", stub)
    # silver, gold and the checks are tested in test_transform; here they do nothing and succeed
    monkeypatch.setattr(pipeline, "run_layers", lambda *args, **kwargs: LayerResult())
    # alerts are tested in test_alerts; here they raise nothing
    monkeypatch.setattr(pipeline, "raise_alerts", lambda *args, **kwargs: [])
    return conn, processed, statuses


def test_landing_dates_are_real_dates_with_files_oldest_first(data_root):
    drop_file(data_root, "pos_sales", "20261201", "sales_20261201.csv")
    drop_file(data_root, "returns", "20261127", "returns_history_20261127.json")
    drop_file(data_root, "pos_sales", "20261128", "sales_20261128.csv")
    (data_root / "Landing" / "pos_sales" / "2026" / "11" / "29").mkdir(parents=True)  # empty: nothing waits
    (data_root / "Landing" / "pos_sales" / "2026" / "11" / "31").mkdir(parents=True)  # not a date
    (data_root / "Landing" / "pos_sales" / "2026" / "11" / "31" / "x.csv").write_text("")

    found = landing_dates(data_root / "Landing", ["pos_sales", "returns"])

    assert found == [date(2026, 11, 27), date(2026, 11, 28), date(2026, 12, 1)]


def test_one_day_is_one_run_row_and_only_that_days_files(fake_db, env):
    conn, processed, _ = fake_db
    drop_file(env, "pos_sales", "20261128", "sales_20261128.csv")
    drop_file(env, "returns", "20261128", "returns_20261128.json")
    drop_file(env, "pos_sales", "20261129", "sales_20261129.csv")  # another day: not touched

    code, days = pipeline.run(load_settings(), date(2026, 11, 28), trigger="AGENT")

    assert code == 0 and processed == ["sales_20261128.csv", "returns_20261128.json"]
    assert conn.runs == {
        1: {
            "as_of": date(2026, 11, 28),
            "trigger": "AGENT",
            "status": "SUCCEEDED",
            "message": "2 files: 2 LOADED (20 rows)",
        }
    }
    assert days[0].run_id == 1


def test_a_failed_file_does_not_stop_the_others_but_fails_the_run(fake_db, env):
    conn, processed, statuses = fake_db
    for name in ("customers_20261128.json", "sales_20261128.csv"):
        drop_file(env, "crm_customers" if name.startswith("c") else "pos_sales", "20261128", name)
    drop_file(env, "returns", "20261128", "returns_20261128.json")
    statuses.update({"customers_20261128.json": "CRASH", "sales_20261128.csv": "FAILED"})

    code, days = pipeline.run(load_settings(), date(2026, 11, 28))

    assert code == pipeline.EXIT_FAILED and len(processed) == 3  # all three were tried
    assert [f.status for f in days[0].files] == ["FAILED", "FAILED", "LOADED"]
    message = conn.runs[1]["message"]
    assert conn.runs[1]["status"] == "FAILED" and message.startswith("3 files: 1 LOADED (10 rows), 2 FAILED")
    assert "crm_customers/customers_20261128.json: PermissionError: file is open" in message


def test_rejected_and_skipped_files_are_a_successful_run(fake_db, env):
    conn, _, statuses = fake_db
    drop_file(env, "pos_sales", "20261128", "sales_20261128.csv")
    drop_file(env, "pos_sales", "20261128", "sales-final.csv")
    drop_file(env, "returns", "20261128", "returns_20261128.json")
    statuses.update({"sales-final.csv": "REJECTED", "returns_20261128.json": "SKIPPED_DUPLICATE"})

    code, _ = pipeline.run(load_settings(), date(2026, 11, 28))

    assert code == 0 and conn.runs[1]["status"] == "SUCCEEDED"
    assert conn.runs[1]["message"] == "3 files: 1 LOADED (10 rows), 1 SKIPPED_DUPLICATE, 1 REJECTED"


def test_a_day_with_no_files_is_still_recorded(fake_db):
    conn, _, _ = fake_db
    code, _ = pipeline.run(load_settings(), date(2026, 12, 25))
    assert code == 0 and conn.runs[1]["message"] == "No files in Landing for this date"


def test_run_all_replays_days_oldest_first_one_run_row_each(fake_db, env):
    conn, processed, _ = fake_db
    drop_file(env, "pos_sales", "20261129", "sales_20261129.csv")
    drop_file(env, "pos_sales", "20261127", "sales_history_20231129_20261127.csv")
    drop_file(env, "returns", "20261128", "returns_20261128.json")

    code, days = pipeline.run_all(load_settings())

    assert code == 0 and [d.as_of.day for d in days] == [27, 28, 29]
    assert processed == ["sales_history_20231129_20261127.csv", "returns_20261128.json", "sales_20261129.csv"]
    assert [r["as_of"].day for r in conn.runs.values()] == [27, 28, 29]


def test_run_all_stops_at_the_first_failed_day(fake_db, env):
    _, processed, statuses = fake_db
    for day in ("20261127", "20261128", "20261129"):
        drop_file(env, "pos_sales", day, f"sales_{day}.csv")
    statuses["sales_20261128.csv"] = "FAILED"

    code, days = pipeline.run_all(load_settings())

    assert code == 1 and [d.status for d in days] == ["SUCCEEDED", "FAILED"]
    assert "sales_20261129.csv" not in processed  # waits for the 28th to be fixed


def test_run_all_until_and_source(fake_db, env):
    _, processed, _ = fake_db
    drop_file(env, "pos_sales", "20261127", "sales_20261127.csv")
    drop_file(env, "returns", "20261127", "returns_20261127.json")
    drop_file(env, "pos_sales", "20261130", "sales_20261130.csv")

    pipeline.run_all(load_settings(), sources=["pos_sales"], until=date(2026, 11, 29))

    assert processed == ["sales_20261127.csv"]


def test_catch_up_runs_earlier_waiting_days_first_then_as_of(fake_db, env):
    """The daily job (Task 36): the laptop was off on the 29th's morning: the 28th still waits in Landing."""
    conn, processed, _ = fake_db
    drop_file(env, "pos_sales", "20261128", "sales_20261128.csv")
    drop_file(env, "returns", "20261127", "returns_20261127.json")
    drop_file(env, "pos_sales", "20261130", "sales_20261130.csv")  # after as-of: not touched

    code, days = pipeline.run(load_settings(), date(2026, 11, 29), trigger="AGENT", catch_up=True)

    assert code == 0 and [d.as_of.day for d in days] == [27, 28, 29]
    assert processed == ["returns_20261127.json", "sales_20261128.csv"]
    assert conn.runs[3]["message"] == "No files in Landing for this date"  # as-of always gets its run row
    assert {r["trigger"] for r in conn.runs.values()} == {"AGENT"}


def test_catch_up_stops_at_a_failed_earlier_day(fake_db, env):
    conn, processed, statuses = fake_db
    drop_file(env, "pos_sales", "20261127", "sales_20261127.csv")
    drop_file(env, "pos_sales", "20261128", "sales_20261128.csv")
    statuses["sales_20261127.csv"] = "FAILED"

    code, days = pipeline.run(load_settings(), date(2026, 11, 28), catch_up=True)

    assert code == pipeline.EXIT_FAILED and [d.as_of.day for d in days] == [27]
    assert processed == ["sales_20261127.csv"]  # the 28th waits until the 27th loads


def test_without_catch_up_only_as_of_runs(fake_db, env):
    _, processed, _ = fake_db
    drop_file(env, "pos_sales", "20261127", "sales_20261127.csv")
    drop_file(env, "pos_sales", "20261128", "sales_20261128.csv")

    code, days = pipeline.run(load_settings(), date(2026, 11, 28))

    assert code == 0 and [d.as_of.day for d in days] == [28] and processed == ["sales_20261128.csv"]


def test_cli_catch_up_dry_run_lists_each_day_and_touches_nothing(env, capsys):
    a = drop_file(env, "pos_sales", "20261127", "sales_20261127.csv", "x")

    assert main(["run", "--as-of", "2026-11-28", "--catch-up", "--dry-run"]) == 0

    out = capsys.readouterr().out
    assert out.index("== 2026-11-27") < out.index("sales_20261127.csv") < out.index("== 2026-11-28")
    assert a.exists()


def test_alerts_are_raised_after_the_run_is_recorded(fake_db, env, monkeypatch, capsys):
    """Task 37: the alerts see the run's final status, already written to audit.etl_run."""
    conn, _, statuses = fake_db
    drop_file(env, "pos_sales", "20261128", "sales_20261128.csv")
    statuses["sales_20261128.csv"] = "FAILED"
    seen = []

    def raise_alerts(conn_, settings, day, sources, contracts):
        seen.append((day.run_id, day.status, conn.runs[day.run_id]["status"], sources))
        return [Alert("RUN_FAILED", "Run FAILED for 2026-11-28 (run 1)", "body", status="SENT")]

    monkeypatch.setattr(pipeline, "raise_alerts", raise_alerts)

    assert main(["run", "--as-of", "2026-11-28", "--source", "pos_sales"]) == pipeline.EXIT_FAILED

    assert seen == [(1, "FAILED", "FAILED", ["pos_sales"])]
    assert "alert RUN_FAILED      SENT     Run FAILED for 2026-11-28 (run 1)" in capsys.readouterr().out


def test_an_error_in_the_alerts_never_breaks_the_run(fake_db, env, monkeypatch):
    def broken(*args):
        raise RuntimeError("bug in an alert")

    monkeypatch.setattr(pipeline, "raise_alerts", broken)
    code, days = pipeline.run(load_settings(), date(2026, 11, 28))
    assert code == 0 and days[0].alerts == []


def test_cli_prints_the_run_and_returns_its_code(fake_db, env, capsys):
    drop_file(env, "pos_sales", "20261128", "sales_20261128.csv")

    assert main(["run", "--as-of", "2026-11-28"]) == 0

    out = capsys.readouterr().out
    assert "== 2026-11-28  run 1  SUCCEEDED: 1 file: 1 LOADED (10 rows)" in out
    assert "LOADED            pos_sales       sales_20261128.csv" in out


def test_cli_run_all_dry_run_lists_each_day_and_touches_nothing(env, capsys):
    a = drop_file(env, "pos_sales", "20261128", "sales_20261128.csv", "x")
    b = drop_file(env, "pos_sales", "20261127", "sales-final.csv", "x")

    assert main(["run-all", "--dry-run"]) == 0

    out = capsys.readouterr().out
    assert out.index("== 2026-11-27") < out.index("sales-final.csv") < out.index("== 2026-11-28")
    assert a.exists() and b.exists()


def test_an_unknown_source_is_refused_before_anything_runs(env, capsys):
    assert main(["run", "--as-of", "2026-11-28", "--source", "pos_sale"]) == pipeline.EXIT_CONFIG
    assert "Unknown source ['pos_sale']" in capsys.readouterr().err


# --- audit.step_log (Task 65) -------------------------------------------------------------------------


def test_every_step_of_a_day_is_recorded_with_rows_and_errors(fake_db, env):
    conn, _, statuses = fake_db
    drop_file(env, "crm_customers", "20261128", "customers_20261128.json")
    drop_file(env, "pos_sales", "20261128", "sales_20261128.csv")
    drop_file(env, "pos_sales", "20261128", "sales-final.csv")
    drop_file(env, "returns", "20261128", "returns_20261128.json")
    statuses.update(
        {
            "customers_20261128.json": "CRASH",
            "sales-final.csv": "REJECTED",
            "returns_20261128.json": "SKIPPED_DUPLICATE",
        }
    )

    pipeline.run(load_settings(), date(2026, 11, 28))

    got = [(s["step"], s["source"], s["status"], s["rows"], s["file_id"], s["error"]) for s in conn.steps]
    assert got == [
        ("discover", None, "SUCCEEDED", 4, None, None),
        ("bronze", "crm_customers", "FAILED", 0, None, "PermissionError: file is open in another program"),
        ("bronze", "pos_sales", "SKIPPED", 0, 102, "Rejected: why"),
        ("bronze", "pos_sales", "SUCCEEDED", 10, 103, None),
        ("bronze", "returns", "SKIPPED", 0, 104, "Same content as file_id 7 (first.json), already loaded"),
    ]
    assert {s["run_id"] for s in conn.steps} == {1}


def test_a_day_with_no_files_still_records_its_discover_step(fake_db):
    conn, _, _ = fake_db
    pipeline.run(load_settings(), date(2026, 12, 25))
    assert [(s["step"], s["status"], s["rows"]) for s in conn.steps] == [("discover", "SUCCEEDED", 0)]


# --- Task 40: a date whose files left Landing but whose run never finished (ADR 0035) ---


def test_run_all_also_runs_a_date_left_unfinished_in_the_database(fake_db, env):
    """The process was killed after Day 0's files reached bronze: Landing no longer shows Day 0."""
    conn, processed, _ = fake_db
    conn.unfinished = [date(2026, 11, 27)]
    drop_file(env, "pos_sales", "20261128", "sales_20261128.csv")

    code, days = pipeline.run_all(load_settings())

    assert code == 0 and [d.as_of.day for d in days] == [27, 28]  # Day 0 first: its silver and gold
    assert days[0].files == [] and processed == ["sales_20261128.csv"]
    assert conn.unfinished_params == tuple(sorted(pipeline.select_sources(None)))


def test_catch_up_runs_an_unfinished_earlier_date_but_not_a_later_one(fake_db, env):
    conn, _, _ = fake_db
    conn.unfinished = [date(2026, 11, 27), date(2026, 11, 30)]

    code, days = pipeline.run(load_settings(), date(2026, 11, 29), trigger="AGENT", catch_up=True)

    assert code == 0 and [d.as_of.day for d in days] == [27, 29]
    assert conn.unfinished_params[-1] == date(2026, 11, 28)  # only dates before as-of


def test_a_date_both_in_landing_and_unfinished_runs_once(fake_db, env):
    conn, _, _ = fake_db
    conn.unfinished = [date(2026, 11, 28)]
    drop_file(env, "pos_sales", "20261128", "sales_20261128.csv")

    code, days = pipeline.run_all(load_settings())

    assert [d.as_of.day for d in days] == [28]


def test_unfinished_means_no_succeeded_run_or_no_silver_load(fake_db, env):
    conn, _, _ = fake_db

    pipeline.run_all(load_settings())

    assert "r.status = 'SUCCEEDED'" in conn.unfinished_sql and "audit.silver_load" in conn.unfinished_sql
    assert "r.run_id >= f.run_id" in conn.unfinished_sql  # an older run of the date proves nothing


def test_a_bronze_only_run_does_not_count_missing_silver_as_unfinished(fake_db, env):
    """--bronze-only leaves silver out on purpose: rerunning it must not replay every loaded date."""
    conn, _, _ = fake_db

    pipeline.run_all(load_settings(), bronze_only=True)

    assert "r.status = 'SUCCEEDED'" in conn.unfinished_sql and "audit.silver_load" not in conn.unfinished_sql
