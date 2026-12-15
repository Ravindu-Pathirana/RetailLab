"""Prevent overlapping runs (Task 13, ADR 0007): one pipeline run at a time.

The lock is a SQL Server application lock (sp_getapplock) held by a connection of its own for the
whole run:

  - exclusive, on the resource LOCK_RESOURCE in the pipeline's database;
  - owned by the session, not a transaction, so the run's own commits and rollbacks never release it;
  - asked for with no wait (@LockTimeout = 0): a second run gets "no" at once and exits before
    writing anything (no etl_run row, no file moved);
  - released by SQL Server itself when the session ends: a killed process, a crashed laptop or a
    stopped SQL Server never leaves a stale lock behind, unlike a lock file or a RUNNING row.

Usage (pipeline.run):

    lock_conn = connect(settings)          # dedicated to the lock
    with pipeline_lock(lock_conn):         # RunAlreadyActiveError if another run holds it
        conn = connect(settings)           # the run's work
        close_abandoned_runs(conn)         # RUNNING rows left by a killed run -> FAILED
        ...                                # the whole run

Every command that changes data (run, run-all, reprocess a file, rebuild a month) takes this same
lock. --dry-run does not: it only reads files.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager

log = logging.getLogger(__name__)

LOCK_RESOURCE = "brightmart:pipeline"

# sp_getapplock return codes: 0 granted, 1 granted after waiting; below 0 not granted.
_REFUSED = {-1: "another run holds it", -2: "the request was cancelled", -3: "chosen as deadlock victim"}


class RunAlreadyActiveError(RuntimeError):
    """Another run holds the pipeline lock; this run must exit without changing anything."""


@contextmanager
def pipeline_lock(conn, resource: str = LOCK_RESOURCE):
    """Hold the pipeline lock on conn (a connection used for nothing else) while the block runs.

    Raises RunAlreadyActiveError at once, without waiting, if another session holds it.
    """
    conn.autocommit = True  # a session lock needs no transaction; keep none open for hours
    code = _scalar(
        conn,
        """SET NOCOUNT ON;
           DECLARE @result int;
           EXEC @result = sp_getapplock @Resource = ?, @LockMode = 'Exclusive',
                                        @LockOwner = 'Session', @LockTimeout = 0;
           SELECT @result;""",
        resource,
    )
    if code < 0:
        why = _REFUSED.get(code, f"sp_getapplock returned {code}")
        raise RunAlreadyActiveError(
            f"Another pipeline run is active (lock '{resource}': {why}){_active_run_hint(conn)}. "
            "This run exits without changing anything."
        )
    log.info("Pipeline lock '%s' acquired", resource)
    try:
        yield
    finally:
        try:
            _scalar(
                conn,
                """SET NOCOUNT ON;
                   DECLARE @result int;
                   EXEC @result = sp_releaseapplock @Resource = ?, @LockOwner = 'Session';
                   SELECT @result;""",
                resource,
            )
            log.info("Pipeline lock '%s' released", resource)
        except Exception:  # the session is gone: SQL Server has released the lock with it
            log.warning("Could not release lock '%s'; it ends with the session", resource)


def close_abandoned_runs(conn) -> int:
    """Mark RUNNING audit.etl_run and step_log rows FAILED: call only while holding the pipeline lock.

    Holding the lock proves no other run is active, so a RUNNING row is a run whose process was
    killed or lost SQL Server before it could finish. The files it finished stay loaded and the one it
    was loading was rolled back (ADR 0003); this only closes its audit row. Returns the rows closed.
    """
    cursor = conn.cursor()
    cursor.execute(
        """UPDATE audit.step_log
           SET status = 'FAILED', finished_at = SYSDATETIME(),
               error_message = N'Abandoned: the process ended before the step finished (closed by next run)'
           WHERE status = 'RUNNING'"""
    )
    cursor.execute(
        """UPDATE audit.etl_run
           SET status = 'FAILED', finished_at = SYSDATETIME(),
               message = N'Abandoned: the process ended before the run finished (closed by the next run)'
           WHERE status = 'RUNNING'"""
    )
    closed = cursor.rowcount
    conn.commit()
    if closed:
        log.warning("Closed %s abandoned run(s) left RUNNING by a process that did not finish", closed)
    return closed


def _active_run_hint(conn) -> str:
    """Name the run that is probably holding the lock (read only; best effort)."""
    try:
        row = (
            conn.cursor()
            .execute(
                """SELECT TOP (1) run_id, as_of_date, started_at, host_name
                   FROM audit.etl_run WHERE status = 'RUNNING' ORDER BY run_id DESC"""
            )
            .fetchone()
        )
    except Exception:
        return ""
    if row is None:
        return ""
    return f"; latest RUNNING run: run_id {row[0]} for {row[1]}, started {row[2]:%Y-%m-%d %H:%M} on {row[3]}"


def _scalar(conn, sql: str, *params):
    return conn.cursor().execute(sql, *params).fetchone()[0]
