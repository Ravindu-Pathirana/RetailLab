"""audit.py (Task 65): run and step rows, in CI with a fake connection (no SQL Server).

The real tables and the view audit.v_run_log are exercised in tests/e2e/test_audit_trail.py.
"""

from __future__ import annotations

from datetime import date

import pytest

from brightmart import audit


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, *params):
        self.conn.log.append((" ".join(sql.split()), params))
        self._row = (41,)
        return self

    def fetchone(self):
        return self._row


class FakeConn:
    def __init__(self):
        self.log: list[tuple] = []

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.log.append(("commit", ()))

    def rollback(self):
        self.log.append(("rollback", ()))

    def statements(self):
        return [entry[0] for entry in self.log]


def test_a_run_row_is_started_and_finished_each_in_its_own_commit():
    conn = FakeConn()
    assert audit.start_run(conn, date(2026, 11, 28), "AGENT") == 41
    audit.finish_run(conn, 41, "SUCCEEDED", "3 files: 3 LOADED (411 rows)")

    steps = conn.statements()
    assert steps[0].startswith("INSERT audit.etl_run") and steps[1] == "commit"
    assert steps[2] == "rollback"  # nothing half-done rides along with the status
    assert steps[3].startswith("UPDATE audit.etl_run") and steps[4] == "commit"
    assert conn.log[3][1] == ("SUCCEEDED", "3 files: 3 LOADED (411 rows)", 41)


def test_a_step_is_committed_as_running_before_its_work_starts():
    conn = FakeConn()
    with audit.step(conn, 7, "silver.usp_load_pos_sales", source="pos_sales") as s:
        assert conn.statements()[:2] == [conn.statements()[0], "commit"]  # RUNNING row already saved
        assert conn.log[0][1] == (7, "silver.usp_load_pos_sales", "pos_sales")
        s.rows = 286

    update, params = conn.log[2]
    assert update.startswith("UPDATE audit.step_log") and params == ("SUCCEEDED", 286, None, None, 41)
    assert conn.statements()[-1] == "commit"


def test_a_step_that_raises_is_recorded_failed_and_the_error_goes_on():
    conn = FakeConn()
    with pytest.raises(ConnectionError):
        with audit.step(conn, 7, "gold.usp_load_facts"):
            raise ConnectionError("SQL Server stopped")

    statements = conn.statements()
    rollback = statements.index("rollback")  # the step's own unfinished work is dropped first
    update, params = conn.log[rollback + 1]
    assert update.startswith("UPDATE audit.step_log")
    assert params[0] == "FAILED" and params[2] == "ConnectionError: SQL Server stopped"
    assert statements[-1] == "commit"


def test_a_step_can_report_skipped_with_a_reason_and_its_file():
    conn = FakeConn()
    with audit.step(conn, 7, "bronze", source="returns") as s:
        s.status, s.rows, s.error, s.file_id = "SKIPPED", 0, "Rejected: Wrong file name", 12
    assert conn.log[2][1] == ("SKIPPED", 0, "Rejected: Wrong file name", 12, 41)


def test_long_error_text_is_cut_to_the_column_size():
    conn = FakeConn()
    audit.finish_step(conn, 41, "FAILED", error="x" * 5000)
    assert len(conn.log[0][1][2]) == audit.MESSAGE_MAX == 4000


@pytest.mark.parametrize(
    "call",
    [
        lambda c: audit.finish_step(c, 1, "DONE"),
        lambda c: audit.finish_run(c, 1, "SKIPPED"),
    ],
)
def test_unknown_statuses_are_refused_before_touching_the_database(call):
    conn = FakeConn()
    with pytest.raises(ValueError, match="must be one of"):
        call(conn)
    assert conn.log == []
