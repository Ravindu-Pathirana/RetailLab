"""Run lock against the real test database (Task 13): sp_getapplock in RetailDW_Test.

Run locally: pytest -m e2e tests/e2e/test_run_lock.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from brightmart.cli import main
from brightmart.config import load_settings
from brightmart.lock import RunAlreadyActiveError, close_abandoned_runs, pipeline_lock
from tests.conftest import drop_file

pytestmark = pytest.mark.e2e

HOLD_AND_WAIT = """
import sys, time
from brightmart.config import load_settings
from brightmart.db import connect
from brightmart.lock import pipeline_lock
settings = load_settings()
with pipeline_lock(connect(settings, settings.test_sql_database)):
    print("locked", flush=True)
    time.sleep(120)
"""


@pytest.fixture
def connections(env):
    from brightmart.db import connect

    settings = load_settings()
    opened = []

    def new():
        opened.append(connect(settings, settings.test_sql_database))
        return opened[-1]

    yield new
    for conn in opened:
        try:
            conn.close()
        except Exception:
            pass


def _counts(conn):
    row = (
        conn.cursor()
        .execute("SELECT (SELECT COUNT(*) FROM audit.etl_run), (SELECT COUNT(*) FROM audit.file_log)")
        .fetchone()
    )
    return tuple(row)


def test_a_second_session_is_refused_while_the_first_holds_the_lock(connections):
    first, second = connections(), connections()
    with pipeline_lock(first):
        with pytest.raises(RunAlreadyActiveError, match="Another pipeline run is active"):
            with pipeline_lock(second):
                pytest.fail("two runs at once")
    with pipeline_lock(second):  # released by the first: the next run gets it
        pass


def test_a_killed_process_never_leaves_a_stale_lock(connections, env):
    """The process holding the lock is killed: SQL Server frees the lock with its session."""
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLD_AND_WAIT], stdout=subprocess.PIPE, text=True, env=dict(os.environ)
    )
    try:
        assert holder.stdout.readline().strip() == "locked"
        with pytest.raises(RunAlreadyActiveError):
            with pipeline_lock(connections()):
                pass
    finally:
        holder.kill()  # no clean-up code runs: like Task Manager "End task"
        holder.wait()

    deadline = time.monotonic() + 15
    while True:
        try:
            with pipeline_lock(connections()):
                break
        except RunAlreadyActiveError:
            if time.monotonic() > deadline:
                pytest.fail("the lock was not freed after the holder was killed")
            time.sleep(0.5)


def test_the_cli_exits_with_3_and_changes_nothing_while_a_run_is_active(connections, env, monkeypatch):
    settings = load_settings()
    monkeypatch.setenv("SQL_DATABASE", settings.test_sql_database)  # the CLI's run uses the test database
    landed = drop_file(env, "pos_sales", "20261128", "sales_20261128.csv", "anything")
    watcher = connections()
    before = _counts(watcher)

    with pipeline_lock(connections()):  # "the first run"
        code = main(["run", "--as-of", "2026-11-28"])

    assert code == 3
    assert _counts(watcher) == before  # no etl_run row, no file_log row
    assert landed.exists()  # nothing moved


def test_rows_left_running_by_a_killed_run_are_closed_under_the_lock(connections):
    conn = connections()
    cur = conn.cursor()
    run_id = cur.execute(
        "INSERT audit.etl_run (as_of_date, trigger_type, status) OUTPUT inserted.run_id "
        "VALUES ('2026-11-28', 'TEST', 'RUNNING')"
    ).fetchone()[0]
    conn.commit()
    try:
        with pipeline_lock(connections()):  # only safe while holding the lock
            assert close_abandoned_runs(conn) >= 1
        status, message = cur.execute(
            "SELECT status, message FROM audit.etl_run WHERE run_id = ?", run_id
        ).fetchone()
        assert status == "FAILED" and message.startswith("Abandoned")
    finally:
        cur.execute("DELETE audit.etl_run WHERE run_id = ?", run_id)
        conn.commit()
