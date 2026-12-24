"""Write runs and steps to the audit schema (Task 65, requirement 5.2; tables in sql/audit/).

"Every run, file, step, row count and error is recorded and can be queried." Who writes what:

  audit.etl_run   one row per business date run    start_run / finish_run (here)
  audit.step_log  one row per step of a run        start_step / finish_step / step (here)
  audit.file_log  one row per file that arrived    ingest/process.py and bronze_loader.py
  audit.dq_error  one row per rule a row breaks    silver.usp_log_row_rules (sql/silver/209)

A step row is written (RUNNING) and committed when the step starts, and closed when it ends, each in
its own short transaction. So a step that crashes, or a process that is killed, still leaves a row:
the next run marks leftover RUNNING rows FAILED ("Abandoned", lock.close_abandoned_runs).

Steps so far (pipeline.run_day): discover (run-wide: the files found) and bronze (one per file:
hash check, validation, load, move). Silver, gold, data quality and alerts add their own steps with
the step() context manager, e.g.

    with audit.step(conn, run_id, "silver.usp_load_pos_sales", source="pos_sales") as s:
        s.rows = conn.cursor().execute("EXEC silver.usp_load_pos_sales ?", run_id).fetchone()[0]

Step status: SUCCEEDED, FAILED, or SKIPPED when the step did not need to do its work (a file already
loaded, a file rejected by validation: the reason is in error_message and in file_log).
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date

MESSAGE_MAX = 4000  # etl_run.message and step_log.error_message are nvarchar(4000)
RUN_STATUSES = ("SUCCEEDED", "FAILED")
RUN_TYPES = ("DAILY", "REPROCESS", "REBUILD")  # audit.etl_run.run_type (Task 39)
STEP_STATUSES = ("SUCCEEDED", "FAILED", "SKIPPED")


def start_run(conn, as_of: date, trigger: str, run_type: str = "DAILY") -> int:
    """Insert audit.etl_run (RUNNING; host_name defaults to the client's HOST_NAME()), return run_id.

    run_type: DAILY (run, run-all), REPROCESS (reprocess-file) or REBUILD (rebuild-month)."""
    if run_type not in RUN_TYPES:
        raise ValueError(f"run type must be one of {RUN_TYPES}, got {run_type!r}")
    run_id = (
        conn.cursor()
        .execute(
            """INSERT audit.etl_run (as_of_date, trigger_type, status, run_type)
               OUTPUT inserted.run_id
               VALUES (?, ?, 'RUNNING', ?)""",
            as_of,
            trigger,
            run_type,
        )
        .fetchone()[0]
    )
    conn.commit()
    return int(run_id)


def finish_run(conn, run_id: int, status: str, message: str | None = None) -> None:
    """Close the run row. Rolls back first: nothing half-done may be committed with the status."""
    if status not in RUN_STATUSES:
        raise ValueError(f"run status must be one of {RUN_STATUSES}, got {status!r}")
    conn.rollback()
    conn.cursor().execute(
        "UPDATE audit.etl_run SET status = ?, finished_at = SYSDATETIME(), message = ? WHERE run_id = ?",
        status,
        _clip(message),
        run_id,
    )
    conn.commit()


def start_step(conn, run_id: int, step_name: str, source: str | None = None) -> int:
    """Insert audit.step_log (RUNNING) and commit it at once; return step_id."""
    step_id = (
        conn.cursor()
        .execute(
            """INSERT audit.step_log (run_id, step_name, source_name, status)
               OUTPUT inserted.step_id
               VALUES (?, ?, ?, 'RUNNING')""",
            run_id,
            step_name,
            source,
        )
        .fetchone()[0]
    )
    conn.commit()
    return int(step_id)


def finish_step(
    conn,
    step_id: int,
    status: str,
    rows: int | None = None,
    error: str | None = None,
    file_id: int | None = None,
) -> None:
    """Close a step row with its status, rows affected, error text and (for a file step) file_id."""
    if status not in STEP_STATUSES:
        raise ValueError(f"step status must be one of {STEP_STATUSES}, got {status!r}")
    conn.cursor().execute(
        """UPDATE audit.step_log
           SET status = ?, rows_affected = ?, error_message = ?, file_id = COALESCE(?, file_id),
               finished_at = SYSDATETIME()
           WHERE step_id = ?""",
        status,
        rows,
        _clip(error),
        file_id,
        step_id,
    )
    conn.commit()


@dataclass
class Step:
    """What a running step reports back; read by step() when the block ends."""

    step_id: int
    status: str = "SUCCEEDED"
    rows: int | None = None
    error: str | None = None
    file_id: int | None = None


@contextmanager
def step(conn, run_id: int, step_name: str, source: str | None = None):
    """Record a step around a block: SUCCEEDED (or what the block set), FAILED if it raises.

    The exception is re-raised after the FAILED row is written; the caller decides whether the
    run goes on (steps that do not depend on it should, brief 5.x).
    """
    current = Step(start_step(conn, run_id, step_name, source))
    try:
        yield current
    except Exception as e:
        try:
            conn.rollback()  # the step's own unfinished work is not committed with its FAILED row
        except Exception:
            pass
        finish_step(
            conn, current.step_id, "FAILED", current.rows, f"{type(e).__name__}: {e}", current.file_id
        )
        raise
    finish_step(conn, current.step_id, current.status, current.rows, current.error, current.file_id)


def _clip(text: str | None) -> str | None:
    return None if text is None else text[:MESSAGE_MAX]
