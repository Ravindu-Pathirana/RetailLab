"""Orchestrates runs: one business date (run), or every date waiting in Landing in order (run_all).

Every run holds the pipeline lock (lock.py, Task 13): a second run started meanwhile exits at once
with EXIT_ALREADY_RUNNING and changes nothing.

One day (Task 14), recorded as one audit.etl_run row:
  1. discover the files in Landing for --as-of (only that day's folders)
  2. per file, process_file (ingest/process.py): skip if already loaded, else validate ->
     reject (Rejected) or load bronze in one transaction -> Archive. A file that fails never stops
     the other files.
  3. silver, gold, data quality and alerts: later milestones (M2-M5), called here once built.
The etl_run row ends SUCCEEDED, or FAILED when a file failed to load (it stays in Landing for the
next run). A REJECTED or SKIPPED file is the pipeline working as designed, not a failed run.

run_all replays the days oldest first (Day 0, then each daily drop) under one lock, and stops at
the first FAILED day: later days hold deltas and corrections that must land after it, so a day is
never loaded before an earlier one is complete.
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

from brightmart.config import Settings
from brightmart.contracts import load_contracts
from brightmart.ingest.process import FileOutcome, process_file
from brightmart.ingest.validate import validate_file
from brightmart.lock import RunAlreadyActiveError, close_abandoned_runs, pipeline_lock
from brightmart.paths import LandedFile, find_landed_files, landing_dates

log = logging.getLogger(__name__)

# Process exit codes (scripts/run_pipeline.ps1 passes them to SQL Server Agent: non-zero = failed step)
EXIT_OK = 0
EXIT_FAILED = 1  # a file failed to load (it stays in Landing), or the run itself broke
EXIT_CONFIG = 2  # settings missing or wrong, or an unknown --source
EXIT_ALREADY_RUNNING = 3  # another run holds the lock; nothing was changed

TRIGGERS = ("MANUAL", "AGENT", "TEST")  # audit.etl_run.trigger_type
MESSAGE_MAX = 4000  # audit.etl_run.message is nvarchar(4000)


class UnknownSourceError(ValueError):
    pass


@dataclass
class DayResult:
    as_of: date
    run_id: int | None = None
    status: str = "FAILED"  # SUCCEEDED | FAILED
    files: list[FileOutcome] = field(default_factory=list)
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "SUCCEEDED"


def select_sources(sources: list[str] | None) -> list[str]:
    """The sources to run: all contracts, or the ones asked for (each must have a contract)."""
    known = sorted(load_contracts())
    if not sources:
        return known
    unknown = sorted(set(sources) - set(known))
    if unknown:
        raise UnknownSourceError(f"Unknown source {unknown}; known sources: {known}")
    return [s for s in known if s in sources]


def plan(settings: Settings, as_of: date, sources: list[str] | None = None) -> list[dict]:
    """List the files a run would process, each with its full file-level validation (Task 8).

    Reads the files (name, read, columns) but moves, writes and loads nothing.
    """
    contracts = load_contracts()
    rows = []
    for landed in find_landed_files(settings.landing, as_of, select_sources(sources)):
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


def pending_dates(
    settings: Settings, sources: list[str] | None = None, until: date | None = None
) -> list[date]:
    """The business dates run_all would process, oldest first."""
    return [
        d for d in landing_dates(settings.landing, select_sources(sources)) if until is None or d <= until
    ]


def run(
    settings: Settings, as_of: date, sources: list[str] | None = None, trigger: str = "MANUAL"
) -> tuple[int, list[DayResult]]:
    """Run one business date. Returns (exit code, [its DayResult])."""
    return _locked(settings, [as_of], sources, trigger)


def run_all(
    settings: Settings, sources: list[str] | None = None, trigger: str = "MANUAL", until: date | None = None
) -> tuple[int, list[DayResult]]:
    """Run every date waiting in Landing, oldest first, stopping at the first failed day."""
    return _locked(settings, None, sources, trigger, until)


def _locked(settings, dates, sources, trigger, until=None) -> tuple[int, list[DayResult]]:
    from brightmart.db import connect

    if trigger not in TRIGGERS:
        raise ValueError(f"trigger must be one of {TRIGGERS}, got {trigger!r}")
    selected = select_sources(sources)
    lock_conn = connect(settings)  # holds the lock only; the run's work uses its own connection
    try:
        with pipeline_lock(lock_conn):
            conn = connect(settings)
            try:
                close_abandoned_runs(conn)
                # Dates are read under the lock: a run that just finished may have emptied some days.
                days = dates if dates is not None else pending_dates(settings, selected, until)
                if dates is None:
                    log.info("Replaying %s day(s) from Landing: %s", len(days), ", ".join(map(str, days)))
                results = []
                for as_of in days:
                    results.append(run_day(conn, settings, as_of, selected, trigger))
                    if not results[-1].ok and dates is None:
                        log.error("Stopping the replay at %s: later days must wait for it", as_of)
                        break
                return (EXIT_OK if all(r.ok for r in results) else EXIT_FAILED), results
            finally:
                conn.close()
    except RunAlreadyActiveError as e:
        log.warning("%s", e)
        return EXIT_ALREADY_RUNNING, []
    finally:
        lock_conn.close()


def run_day(conn, settings: Settings, as_of: date, sources: list[str], trigger: str) -> DayResult:
    """One business date, recorded as one audit.etl_run row. Call only while holding the lock."""
    contracts = load_contracts()
    result = DayResult(as_of=as_of)
    result.run_id = _start_run(conn, as_of, trigger)
    log.info("Run %s for %s started (%s)", result.run_id, as_of, trigger)
    try:
        for landed in find_landed_files(settings.landing, as_of, sources):
            result.files.append(_process_one(conn, landed, contracts, result.run_id, settings))
        failed = [f for f in result.files if f.status == "FAILED"]
        result.status = "FAILED" if failed else "SUCCEEDED"
        result.message = summarize(result.files)
    except Exception as e:  # the run itself broke (e.g. SQL Server gone): record it if we still can
        result.status, result.message = "FAILED", f"Run stopped: {type(e).__name__}: {e}"
        log.exception("Run %s for %s stopped", result.run_id, as_of)
    _finish_run(conn, result)
    log.info("Run %s for %s %s: %s", result.run_id, as_of, result.status, result.message)
    return result


def _process_one(conn, landed: LandedFile, contracts, run_id: int, settings: Settings) -> FileOutcome:
    """process_file; an unexpected error in one file (e.g. a file open in Excel) never stops the rest."""
    try:
        return process_file(
            conn, landed, contracts[landed.source], run_id, settings.archive, settings.rejected
        )
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        log.exception("Unexpected error on %s/%s; it stays in Landing", landed.source, landed.path.name)
        return FileOutcome(
            file_name=landed.path.name,
            source=landed.source,
            status="FAILED",
            reason=f"{type(e).__name__}: {e}",
        )


def summarize(files: list[FileOutcome]) -> str:
    """One line for audit.etl_run.message, e.g. '5 files: 4 LOADED (171,433 rows), 1 REJECTED'."""
    if not files:
        return "No files in Landing for this date"
    counts = Counter(f.status for f in files)
    parts = []
    for status in ("LOADED", "SKIPPED_DUPLICATE", "REJECTED", "FAILED"):
        if counts[status]:
            rows = sum(f.rows for f in files if f.status == status)
            parts.append(f"{counts[status]} {status}" + (f" ({rows:,} rows)" if status == "LOADED" else ""))
    text = f"{len(files)} file{'s' if len(files) != 1 else ''}: " + ", ".join(parts)
    for f in files:
        if f.status == "FAILED":
            text += f"; FAILED {f.source}/{f.file_name}: {f.reason}"
    return text[:MESSAGE_MAX]


def _start_run(conn, as_of: date, trigger: str) -> int:
    """Insert the run's audit.etl_run row (RUNNING; host_name defaults to the client's HOST_NAME())."""
    cursor = conn.cursor()
    run_id = cursor.execute(
        """INSERT audit.etl_run (as_of_date, trigger_type, status)
           OUTPUT inserted.run_id
           VALUES (?, ?, 'RUNNING')""",
        as_of, trigger,
    ).fetchone()[0]  # fmt: skip
    conn.commit()
    return int(run_id)


def _finish_run(conn, result: DayResult) -> None:
    try:
        conn.rollback()  # nothing of a broken file may ride along with the run's status
        conn.cursor().execute(
            "UPDATE audit.etl_run SET status = ?, finished_at = SYSDATETIME(), message = ? WHERE run_id = ?",
            result.status,
            result.message,
            result.run_id,
        )
        conn.commit()
    except Exception:  # SQL Server is gone: the next run closes this row as abandoned (lock.py)
        log.exception("Could not record the end of run %s", result.run_id)
