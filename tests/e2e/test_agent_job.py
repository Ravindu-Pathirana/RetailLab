"""End-to-end: the SQL Server Agent job really runs the pipeline (Task 36, brief 5.1).

"A SQL Server Agent job runs the whole pipeline at 06:15, and the warehouse tables the report reads are loaded
by 07:00."

Each test installs scripts/create_agent_job.sql itself, under a test job name, disabled (so it never
fires at 06:15) and with run_pipeline.ps1 arguments that point it at a test DATA_ROOT and
TEST_SQL_DATABASE, then starts it with sp_start_job and waits. The job runs as the Agent service account,
so the data folder is under the repo's logs folder (git-ignored), which that account can write; pytest's
temp folder in the user profile it cannot. Every test deletes its job and folder; test_db deletes what
the runs wrote.

Run locally (SQL Server Agent needed, not in CI): pytest -m e2e tests/e2e/test_agent_job.py
"""

from __future__ import annotations

import shutil
import time
import uuid
from pathlib import Path

import pytest

from brightmart.config import load_settings
from brightmart.db import connect
from brightmart.lock import pipeline_lock
from tests.agent_job import job_script, job_settings
from tests.e2e.test_one_day import _land_fixtures, calendar_kept  # noqa: F401 (calendar_kept: a fixture)

pytestmark = pytest.mark.e2e

REPO = Path(__file__).resolve().parents[2]
WAIT_S = 300


@pytest.fixture
def msdb(env):
    conn = connect(load_settings(), "msdb")
    conn.autocommit = True  # sp_start_job must be committed for Agent to see it
    jobs: list[str] = []
    yield conn, jobs
    try:
        for name in jobs:
            conn.cursor().execute(
                "IF EXISTS (SELECT 1 FROM dbo.sysjobs WHERE name = ?) "
                "EXEC dbo.sp_delete_job @job_name = ?, @delete_unused_schedule = 1",
                name,
                name,
            )
    finally:
        conn.close()


@pytest.fixture
def job_data_root():
    """A DATA_ROOT the Agent account can write, removed afterwards."""
    root = REPO / "logs" / f"e2e_agent_job_{uuid.uuid4().hex[:8]}"
    for folder in ("Landing", "Archive", "Rejected"):
        (root / folder).mkdir(parents=True)
    yield root
    shutil.rmtree(root, ignore_errors=True)


def _all(conn, sql: str, *params) -> list:
    cursor = conn.cursor().execute(sql, *params)
    rows = cursor.fetchall()
    cursor.close()
    return rows


def _install(msdb, name: str | None = None, **settings) -> str:
    """Run the job script with the test's values (disabled, no retry); returns the job name."""
    conn, jobs = msdb
    if name is None:
        name = f"BrightMart e2e {uuid.uuid4().hex[:8]}"
        jobs.append(name)
    cur = conn.cursor().execute(job_script(job_name=name, enabled=0, retry_attempts=0, **settings))
    while cur.description is None and cur.nextset():  # skip to the summary SELECT at the end
        pass
    assert [r.job_name for r in cur.fetchall()] == [name]
    cur.close()
    return name


def _start_and_wait(msdb, name: str) -> tuple[int, str]:
    """Start the job, wait for it to end; returns (job outcome: 1 succeeded / 0 failed, step output)."""
    conn, _ = msdb
    conn.cursor().execute("EXEC dbo.sp_start_job @job_name = ?", name)
    deadline = time.monotonic() + WAIT_S
    while time.monotonic() < deadline:
        outcome = _all(
            conn,
            "SELECT h.run_status FROM dbo.sysjobhistory AS h "
            "JOIN dbo.sysjobs AS j ON j.job_id = h.job_id "
            "WHERE j.name = ? AND h.step_id = 0",  # step 0 = the job's outcome
            name,
        )
        if outcome:
            log = _all(
                conn,
                "SELECT l.log FROM dbo.sysjobstepslogs AS l "
                "JOIN dbo.sysjobsteps AS s ON s.step_uid = l.step_uid "
                "JOIN dbo.sysjobs AS j ON j.job_id = s.job_id WHERE j.name = ?",
                name,
            )
            return outcome[0].run_status, log[0].log if log else ""
        time.sleep(1)
    raise AssertionError(f"job {name} did not finish in {WAIT_S} s")


def _args(data_root: Path, settings) -> str:
    """run_pipeline.ps1 arguments: the fixtures' Day 1, the test folder and the test database."""
    return f'-AsOf 2026-11-28 -DataRoot "{data_root}" -Database {settings.test_sql_database}'


def _agent_runs(conn, after: int) -> list:
    return _all(
        conn,
        "SELECT run_id, as_of_date, trigger_type, status, host_name FROM audit.etl_run "
        "WHERE run_id > ? ORDER BY run_id",
        after,
    )


def test_the_installed_job_matches_the_script_and_reinstalling_keeps_one_job(msdb):
    conn, _ = msdb
    name = _install(msdb)
    _install(msdb, name)  # again: the job is dropped and created anew

    job = _all(
        conn,
        "SELECT j.enabled, SUSER_SNAME(j.owner_sid) AS owner, c.name AS category, "
        "j.notify_level_eventlog, "
        "s.subsystem, s.command, s.cmdexec_success_code, s.on_fail_action, s.retry_attempts, s.flags, "
        "sc.freq_type, sc.freq_interval, sc.active_start_time, sc.enabled AS schedule_enabled, "
        "(SELECT COUNT(*) FROM dbo.sysjobs WHERE name = j.name) AS jobs, "
        "(SELECT COUNT(*) FROM dbo.sysschedules WHERE name = j.name + N' - daily') AS schedules, "
        "(SELECT COUNT(*) FROM dbo.sysjobservers WHERE job_id = j.job_id) AS targets "
        "FROM dbo.sysjobs AS j JOIN dbo.syscategories AS c ON c.category_id = j.category_id "
        "JOIN dbo.sysjobsteps AS s ON s.job_id = j.job_id "
        "JOIN dbo.sysjobschedules AS js ON js.job_id = j.job_id "
        "JOIN dbo.sysschedules AS sc ON sc.schedule_id = js.schedule_id WHERE j.name = ?",
        name,
    )

    assert len(job) == 1  # one step, one schedule
    (j,) = job
    assert (j.jobs, j.schedules, j.targets) == (1, 1, 1)
    assert (j.owner, j.category, j.notify_level_eventlog) == ("sa", "BrightMart", 2)
    assert (j.subsystem, j.cmdexec_success_code, j.on_fail_action, j.flags) == ("CmdExec", 0, 2, 8)
    assert j.command == (
        "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass "
        f'-File "{job_settings()["repo"]}\\scripts\\run_pipeline.ps1"'
    )
    assert (j.freq_type, j.freq_interval, j.active_start_time, j.schedule_enabled) == (4, 1, 61500, 1)
    assert j.enabled == 0 and j.retry_attempts == 0  # the test's values: never fires on its own


def test_the_job_runs_the_whole_pipeline_and_catches_up_an_earlier_day(
    calendar_kept,  # noqa: F811
    test_db,
    msdb,
    job_data_root,
):
    """The job of 29 Nov 06:15 for as-of the 28th, when the 27th (Day 0) never ran: two AGENT runs, oldest
    first, each through bronze, silver, gold and the checks; every file leaves Landing."""
    conn, run_ids = test_db
    settings = load_settings()
    _land_fixtures(job_data_root / "Landing")
    last_run = conn.cursor().execute("SELECT ISNULL(MAX(run_id), 0) FROM audit.etl_run").fetchone()[0]
    conn.commit()
    name = _install(msdb, script_args=_args(job_data_root, settings))

    outcome, log = _start_and_wait(msdb, name)
    runs = _agent_runs(conn, last_run)
    run_ids.extend(r.run_id for r in runs)  # test_db deletes what they wrote
    steps = _all(
        conn,
        "SELECT run_id, step_name, status FROM audit.step_log WHERE run_id > ? ORDER BY step_id",
        last_run,
    )
    conn.commit()

    assert outcome == 1, log  # job succeeded
    assert [(str(r.as_of_date), r.trigger_type, r.status) for r in runs] == [
        ("2026-11-27", "AGENT", "SUCCEEDED"),
        ("2026-11-28", "AGENT", "SUCCEEDED"),
    ]
    assert "Catching up 1 earlier day(s) first" in log and "exit code 0" in log
    for run in runs:  # the whole pipeline, not only bronze
        names = {s.step_name for s in steps if s.run_id == run.run_id}
        assert {"discover", "gold fact_sales", "gold fact_returns", "check reconcile_gold"} <= names
        assert all(s.status in ("SUCCEEDED", "SKIPPED") for s in steps if s.run_id == run.run_id)
    assert not [p for p in (job_data_root / "Landing").rglob("*") if p.is_file()]
    on_time = _all(
        conn,
        "SELECT run_id, due_at, is_on_time FROM gold.vw_pipeline_run WHERE run_id > ? ORDER BY run_id",
        last_run,
    )
    conn.commit()
    assert [str(r.due_at) for r in on_time] == ["2026-11-28 07:00:00", "2026-11-29 07:00:00"]
    assert [r.is_on_time for r in on_time] == [False, False]  # run today for days in 2026-11: late by design


def test_a_run_refused_by_the_lock_fails_the_job_and_changes_nothing(test_db, msdb, job_data_root):
    """A manual run holds the lock at 06:15: the job exits 3 and FAILS (a skipped run must be noticed)."""
    conn, _ = test_db
    settings = load_settings()
    _land_fixtures(job_data_root / "Landing")
    files = sorted(p for p in (job_data_root / "Landing").rglob("*") if p.is_file())
    last_run = conn.cursor().execute("SELECT ISNULL(MAX(run_id), 0) FROM audit.etl_run").fetchone()[0]
    conn.commit()
    name = _install(msdb, script_args=_args(job_data_root, settings))

    holder = connect(settings, settings.test_sql_database)
    try:
        with pipeline_lock(holder):
            outcome, log = _start_and_wait(msdb, name)
    finally:
        holder.close()

    assert outcome == 0  # job failed
    assert "exit code 3" in log and "Another pipeline run is active" in log
    assert _agent_runs(conn, last_run) == []
    conn.commit()
    assert sorted(p for p in (job_data_root / "Landing").rglob("*") if p.is_file()) == files
