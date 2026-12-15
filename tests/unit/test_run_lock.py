"""Run lock (Task 13): the rules, checked in CI with a fake connection (no SQL Server).

The real sp_getapplock behaviour (a second session refused, the lock freed when a process is killed)
is in tests/e2e/test_run_lock.py, run locally with `pytest -m e2e`.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from brightmart import db, pipeline
from brightmart.config import load_settings
from brightmart.lock import RunAlreadyActiveError, close_abandoned_runs, pipeline_lock


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.rowcount = 0
        self._row = None

    def execute(self, sql, *params):
        self.conn.log.append(" ".join(sql.split()))
        if "sp_getapplock" in sql:
            self._row = (self.conn.grant,)
        elif "sp_releaseapplock" in sql:
            if self.conn.release_fails:
                raise ConnectionError("session gone")
            self._row = (0,)
        elif sql.lstrip().startswith("SELECT TOP (1) run_id"):
            self._row = self.conn.running
        elif sql.lstrip().startswith("UPDATE audit.etl_run"):
            self.rowcount = 2
        return self

    def fetchone(self):
        return self._row


class FakeConn:
    def __init__(self, grant=0, running=None, release_fails=False):
        self.grant, self.running, self.release_fails = grant, running, release_fails
        self.autocommit = False
        self.log: list[str] = []
        self.closed = False

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.log.append("commit")

    def close(self):
        self.closed = True

    def calls(self, word):
        return [s for s in self.log if word in s]


def test_the_lock_is_held_while_the_run_works_and_released_after():
    conn = FakeConn()
    with pipeline_lock(conn):
        assert len(conn.calls("sp_getapplock")) == 1 and not conn.calls("sp_releaseapplock")
    assert len(conn.calls("sp_releaseapplock")) == 1
    assert conn.autocommit is True  # a session lock, no transaction kept open
    (get,) = conn.calls("sp_getapplock")
    assert "@LockOwner = 'Session'" in get and "@LockTimeout = 0" in get and "'Exclusive'" in get


def test_a_second_run_is_refused_at_once_and_its_block_never_runs():
    started = datetime(2026, 12, 15, 6, 15)
    conn = FakeConn(grant=-1, running=(41, date(2026, 12, 14), started, "LAPTOP-1"))

    with pytest.raises(RunAlreadyActiveError) as error:
        with pipeline_lock(conn):
            pytest.fail("the run must not start")

    message = str(error.value)
    assert "Another pipeline run is active" in message and "without changing anything" in message
    assert "run_id 41 for 2026-12-14, started 2026-12-15 06:15 on LAPTOP-1" in message
    assert not conn.calls("sp_releaseapplock")  # it never held the lock: nothing to release
    assert not conn.calls("UPDATE") and not conn.calls("INSERT")  # read only


def test_the_lock_is_released_when_the_run_fails():
    conn = FakeConn()
    with pytest.raises(ValueError):
        with pipeline_lock(conn):
            raise ValueError("a step crashed")
    assert len(conn.calls("sp_releaseapplock")) == 1


def test_a_lost_session_on_release_is_not_an_error():
    """SQL Server already released the lock with the session; the run's own result stands."""
    with pipeline_lock(FakeConn(release_fails=True)):
        pass


def test_abandoned_running_rows_are_closed_as_failed():
    conn = FakeConn()
    assert close_abandoned_runs(conn) == 2
    (steps,) = conn.calls("UPDATE audit.step_log")  # leftover RUNNING steps are closed too
    assert "status = 'FAILED'" in steps and "WHERE status = 'RUNNING'" in steps
    (update,) = conn.calls("UPDATE audit.etl_run")
    assert "status = 'FAILED'" in update and "WHERE status = 'RUNNING'" in update and "Abandoned" in update
    assert conn.log[-1] == "commit"


def test_run_exits_with_code_3_and_opens_no_work_connection_when_locked(env, monkeypatch):
    opened: list[FakeConn] = []

    def fake_connect(settings, database=None):
        opened.append(FakeConn(grant=-1))
        return opened[-1]

    monkeypatch.setattr(db, "connect", fake_connect)

    code, days = pipeline.run(load_settings(), date(2026, 11, 28))

    assert code == pipeline.EXIT_ALREADY_RUNNING == 3 and days == []
    assert len(opened) == 1 and opened[0].closed  # only the lock connection, and it was closed
