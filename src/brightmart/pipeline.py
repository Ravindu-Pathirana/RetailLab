"""Orchestrates one run for one business date.

The whole run holds the pipeline lock (lock.py, Task 13): a second run started meanwhile exits at
once with EXIT_ALREADY_RUNNING and changes nothing.

Steps (each logged in audit.step_log; a failed step should not stop independent steps):
  1. discover files in Landing for --as-of
  2. per file: validate_file (name -> read -> columns; a failure -> reject_file, run goes on)
               -> load bronze -> move to Archive
  3. silver:   EXEC silver.usp_load_<source> for the files just loaded
  4. gold:     EXEC gold.usp_load_dimensions, gold.usp_load_facts
  5. dq:       compute scores and reconciliation, alert if below threshold
"""

from __future__ import annotations

import logging
from datetime import date

from brightmart.config import Settings
from brightmart.contracts import load_contracts
from brightmart.ingest.validate import validate_file
from brightmart.lock import RunAlreadyActiveError, close_abandoned_runs, pipeline_lock
from brightmart.paths import find_landed_files

log = logging.getLogger(__name__)

# Process exit codes (scripts/run_pipeline.ps1 passes them to SQL Server Agent: non-zero = failed step)
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CONFIG = 2  # cli.py: settings missing or wrong
EXIT_ALREADY_RUNNING = 3  # another run holds the lock; nothing was changed


def plan(settings: Settings, as_of: date, sources: list[str] | None = None) -> list[dict]:
    """List the files a run would process, each with its full file-level validation (Task 8).

    Reads the files (name, read, columns) but moves, writes and loads nothing.
    """
    contracts = load_contracts()
    selected = sources or sorted(contracts)
    rows = []
    for landed in find_landed_files(settings.landing, as_of, selected):
        check = validate_file(landed, contracts[landed.source])
        rows.append(
            {
                "source": landed.source,
                "file": landed.path.name,
                "ok": check.ok,
                "reason": check.reason,
                "rows": {table: len(df) for table, df in check.tables.items()},
                "drift": check.drift_summary,
            }
        )
    return rows


def run(settings: Settings, as_of: date, sources: list[str] | None = None) -> int:
    """Run the pipeline for one business date. Returns a process exit code."""
    from brightmart.db import connect

    log.info("Run for as-of %s (data root %s)", as_of, settings.data_root)
    lock_conn = connect(settings)  # holds the lock only; the run's work uses its own connection
    try:
        with pipeline_lock(lock_conn):
            conn = connect(settings)
            try:
                close_abandoned_runs(conn)
                return _run_locked(conn, settings, as_of, sources)
            finally:
                conn.close()
    except RunAlreadyActiveError as e:
        log.warning("%s", e)
        return EXIT_ALREADY_RUNNING
    finally:
        lock_conn.close()


def _run_locked(conn, settings: Settings, as_of: date, sources: list[str] | None) -> int:
    """The run itself, called only while holding the pipeline lock (Task 14 builds it)."""
    raise NotImplementedError("The run steps are Task 14. Start with --dry-run.")
