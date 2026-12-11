"""Write runs, steps and file loads to the audit schema (sql/audit/).

TODO(you): implement against the tables in sql/audit/010_audit_tables.sql.
"""

from __future__ import annotations

from datetime import date


def start_run(conn, as_of: date, trigger: str) -> int:
    """Insert audit.etl_run (status RUNNING) and return run_id."""
    raise NotImplementedError


def finish_run(conn, run_id: int, status: str, message: str | None = None) -> None:
    raise NotImplementedError


def log_step(
    conn, run_id: int, step_name: str, status: str, rows: int | None = None, error: str | None = None
) -> None:
    raise NotImplementedError
