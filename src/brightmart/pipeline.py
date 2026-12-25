"""Orchestrates runs: one business date (run), or every date still to do, in order (run_all).

Every run holds the pipeline lock (lock.py, Task 13): a second run started meanwhile exits at once
with EXIT_ALREADY_RUNNING and changes nothing.

One day (Task 14), recorded as one audit.etl_run row, each step as an audit.step_log row (Task 65):
  1. discover   the files in Landing for --as-of (only that day's folders); rows = files found
  2. bronze     one step per file, process_file (ingest/process.py): skip if already loaded, else
                validate -> reject (Rejected) or load bronze in one transaction -> Archive. A file
                that fails never stops the other files.
  3. silver, gold and the checks (transform.run_layers, Task 67): every file waiting for silver, the
                gold dimensions and facts, then reconciliation, DQ score and gold reconciliation, each
                its own step; a step that fails skips only the steps that need it.
  4. alerts     after the run is recorded (alerts.raise_alerts, Task 37): an e-mail for a failed run, a
                missing expected file or a low DQ score, each written to audit.alert_log.
The etl_run row ends SUCCEEDED, or FAILED when a file failed to load (it stays in Landing for the
next run) or a step failed. A REJECTED or SKIPPED file is the pipeline working as designed, not a
failed run. bronze_only=True (CLI --bronze-only) stops after step 2: the e2e tests that drive silver
and gold procedure by procedure use it.

run_all replays the days oldest first (Day 0, then each daily drop) under one lock, and stops at
the first FAILED day: later days hold deltas and corrections that must land after it, so a day is
never loaded before an earlier one is complete.

run(..., catch_up=True) is what the daily SQL Server Agent job uses (Task 36, ADR 0031): it first runs
every EARLIER date still waiting in Landing, oldest first and stopping at the first FAILED day like
run_all, then --as-of itself, which always gets a run row, files or not. A morning the laptop was off
is then caught up by the next morning's job, in date order.

"Still to do" (dates_to_run, Task 40, ADR 0035) = a date with files waiting in Landing OR an
unfinished date: a LOADED file whose date has no SUCCEEDED DAILY run, or that silver never loaded.
That is a run killed after its files were archived (process killed, SQL Server gone): the next
run-all / catch-up runs that date again before any later date, so its silver and gold are loaded
on their own day (one gold load over two days would collapse SCD2 history). --dry-run still lists
only the Landing dates (it does not connect).
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta

from brightmart import audit, expected_files
from brightmart.alerts import Alert, raise_alerts
from brightmart.config import Settings
from brightmart.contracts import load_contracts
from brightmart.ingest.process import FileOutcome, process_file
from brightmart.ingest.validate import validate_file
from brightmart.lock import RunAlreadyActiveError, close_abandoned_runs, pipeline_lock
from brightmart.paths import LandedFile, find_landed_files, landing_dates
from brightmart.transform import LayerResult, run_layers

log = logging.getLogger(__name__)

# Process exit codes (scripts/run_pipeline.ps1 passes them to SQL Server Agent: non-zero = failed step)
EXIT_OK = 0
EXIT_FAILED = 1  # a file failed to load (it stays in Landing), or the run itself broke
EXIT_CONFIG = 2  # settings missing or wrong, or an unknown --source
EXIT_ALREADY_RUNNING = 3  # another run holds the lock; nothing was changed

TRIGGERS = ("MANUAL", "AGENT", "TEST")  # audit.etl_run.trigger_type
MESSAGE_MAX = audit.MESSAGE_MAX  # audit.etl_run.message is nvarchar(4000)


class UnknownSourceError(ValueError):
    pass


@dataclass
class DayResult:
    as_of: date
    run_id: int | None = None
    status: str = "FAILED"  # SUCCEEDED | FAILED
    files: list[FileOutcome] = field(default_factory=list)
    message: str = ""
    layers: LayerResult | None = None  # silver, gold and the checks; None with bronze_only
    alerts: list[Alert] = field(default_factory=list)  # raised after the run was recorded (Task 37)
    run_type: str = "DAILY"  # DAILY, or REPROCESS / REBUILD (recovery.py, Task 39)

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
    """The business dates with files waiting in Landing, oldest first (no database needed: --dry-run)."""
    return [
        d for d in landing_dates(settings.landing, select_sources(sources)) if until is None or d <= until
    ]


def unfinished_dates(
    conn, sources: list[str], until: date | None = None, bronze_only: bool = False
) -> list[date]:
    """Business dates whose work is not finished although their files left Landing (Task 40, ADR 0035).

    A date with a LOADED file that is still waiting for silver, or with no SUCCEEDED daily run since the
    file was loaded (the file's own run or a later one; an older run of the date proves nothing): the
    process was killed or SQL Server stopped after its files reached bronze (its run was closed as
    abandoned), or a silver/gold/check step failed. Its files are in Archive, so Landing alone does not show
    it; it must be run again before any later date, or the next date's run would load both days' changes
    in one gold load and lose the earlier day's SCD2 version.

    bronze_only: a --bronze-only run leaves silver out on purpose, so only the run's status counts.
    """
    if not sources:
        return []
    marks = ", ".join("?" * len(sources))
    silver = "OR NOT EXISTS (SELECT 1 FROM audit.silver_load AS l WHERE l.file_id = f.file_id)"
    no_silver = "" if bronze_only else "\n                     " + silver
    sql = f"""SELECT DISTINCT f.landing_date
              FROM audit.file_log AS f
              WHERE f.status = 'LOADED' AND f.source_name IN ({marks})
                AND (NOT EXISTS (SELECT 1 FROM audit.etl_run AS r
                                 WHERE r.as_of_date = f.landing_date AND r.status = 'SUCCEEDED'
                                   AND r.run_type = 'DAILY' AND r.run_id >= f.run_id){no_silver})"""
    params: list = list(sources)
    if until is not None:
        sql += " AND f.landing_date <= ?"
        params.append(until)
    rows = conn.cursor().execute(sql + " ORDER BY f.landing_date", *params).fetchall()
    conn.commit()
    return [r[0] for r in rows]


def dates_to_run(
    conn, settings: Settings, sources: list[str], until: date | None = None, bronze_only: bool = False
) -> list[date]:
    """What run-all and --catch-up run, oldest first: dates waiting in Landing or unfinished in the DB."""
    unfinished = unfinished_dates(conn, sources, until, bronze_only)
    return sorted(set(pending_dates(settings, sources, until)) | set(unfinished))


def run(
    settings: Settings,
    as_of: date,
    sources: list[str] | None = None,
    trigger: str = "MANUAL",
    bronze_only: bool = False,
    catch_up: bool = False,
) -> tuple[int, list[DayResult]]:
    """Run one business date. Returns (exit code, [its DayResult]).

    catch_up: first run each earlier date still to do (waiting in Landing or unfinished, oldest
    first, stop at the first FAILED day), then as_of. The DayResults are in run order, as_of last.
    """
    return _locked(settings, [as_of], sources, trigger, bronze_only=bronze_only, catch_up=catch_up)


def catch_up_dates(settings: Settings, as_of: date, sources: list[str] | None = None) -> list[date]:
    """For --dry-run: earlier dates waiting in Landing, then as_of (unfinished dates need the database)."""
    return pending_dates(settings, sources, as_of - timedelta(days=1)) + [as_of]


def run_all(
    settings: Settings,
    sources: list[str] | None = None,
    trigger: str = "MANUAL",
    until: date | None = None,
    bronze_only: bool = False,
) -> tuple[int, list[DayResult]]:
    """Run every date still to do (dates_to_run), oldest first, stopping at the first failed day."""
    return _locked(settings, None, sources, trigger, until, bronze_only)


def _locked(
    settings, dates, sources, trigger, until=None, bronze_only=False, catch_up=False
) -> tuple[int, list[DayResult]]:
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
                # the expected-file calendar from config, for the health views (Task 69, ADR 0037)
                expected_files.sync(conn, load_contracts())
                # Dates are read under the lock: a run that just finished may have emptied some days.
                # Also the dates whose files left Landing but whose run never finished (Task 40).
                if dates is None:
                    days = dates_to_run(conn, settings, selected, until, bronze_only)
                    log.info("Replaying %s day(s): %s", len(days), ", ".join(map(str, days)))
                elif catch_up:
                    earlier = dates_to_run(
                        conn, settings, selected, dates[0] - timedelta(days=1), bronze_only
                    )
                    days = earlier + [dates[0]]
                    if len(days) > 1:
                        log.info(
                            "Catching up %s earlier day(s) first: %s",
                            len(days) - 1,
                            ", ".join(map(str, days[:-1])),
                        )
                else:
                    days = dates
                stop_at_failure = dates is None or catch_up
                results = []
                for as_of in days:
                    results.append(run_day(conn, settings, as_of, selected, trigger, bronze_only))
                    if not results[-1].ok and stop_at_failure:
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


def run_day(
    conn, settings: Settings, as_of: date, sources: list[str], trigger: str, bronze_only: bool = False
) -> DayResult:
    """One business date: one audit.etl_run row, one audit.step_log row per step. Hold the lock."""
    contracts = load_contracts()
    result = DayResult(as_of=as_of)
    result.run_id = audit.start_run(conn, as_of, trigger)
    log.info("Run %s for %s started (%s)", result.run_id, as_of, trigger)
    try:
        with audit.step(conn, result.run_id, "discover") as discover:
            landed_files = find_landed_files(settings.landing, as_of, sources)
            discover.rows = len(landed_files)
        for landed in landed_files:
            result.files.append(_process_one(conn, landed, contracts, result.run_id, settings))
        failed = [f for f in result.files if f.status == "FAILED"]
        result.message = summarize(result.files)
        if not bronze_only:
            result.layers = run_layers(
                conn,
                result.run_id,
                as_of,
                sources,
                settings.dq_score_alert_threshold,
                failed_sources={f.source for f in failed},
            )
            if result.layers.summary():
                result.message = f"{result.message}; {result.layers.summary()}"[:MESSAGE_MAX]
        layers_failed = result.layers is not None and result.layers.failed
        result.status = "FAILED" if failed or layers_failed else "SUCCEEDED"
    except Exception as e:  # the run itself broke (e.g. SQL Server gone): record it if we still can
        result.status, result.message = "FAILED", f"Run stopped: {type(e).__name__}: {e}"
        log.exception("Run %s for %s stopped", result.run_id, as_of)
    try:
        audit.finish_run(conn, result.run_id, result.status, result.message)
    except Exception:  # SQL Server is gone: the next run closes this row as abandoned (lock.py)
        log.exception("Could not record the end of run %s", result.run_id)
    log.info("Run %s for %s %s: %s", result.run_id, as_of, result.status, result.message)
    try:  # after the run is recorded: the alerts read its final status, files and scores
        result.alerts = raise_alerts(conn, settings, result, sources, contracts)
    except Exception:  # an alert must never break the pipeline
        log.exception("Run %s: alerts failed", result.run_id)
    return result


def _process_one(conn, landed: LandedFile, contracts, run_id: int, settings: Settings) -> FileOutcome:
    """The bronze step for one file, recorded in audit.step_log.

    An unexpected error in one file (e.g. a file open in Excel) is recorded and never stops the rest.
    """
    step_id = audit.start_step(conn, run_id, "bronze", landed.source)
    try:
        outcome = process_file(
            conn, landed, contracts[landed.source], run_id, settings.archive, settings.rejected
        )
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        log.exception("Unexpected error on %s/%s; it stays in Landing", landed.source, landed.path.name)
        outcome = FileOutcome(
            file_name=landed.path.name,
            source=landed.source,
            status="FAILED",
            reason=f"{type(e).__name__}: {e}",
        )
    status, rows, error = file_step(outcome)
    audit.finish_step(conn, step_id, status, rows, error, outcome.file_id)
    return outcome


def file_step(outcome: FileOutcome) -> tuple[str, int, str | None]:
    """(step status, rows affected, error text) of a file's bronze step, from its outcome.

    LOADED -> SUCCEEDED with its rows. A duplicate or a rejected file -> SKIPPED: nothing to load,
    by design (ADR 0008), with the reason. FAILED -> FAILED with the reason.
    """
    if outcome.status == "LOADED":
        return "SUCCEEDED", outcome.rows, None
    if outcome.status == "SKIPPED_DUPLICATE":
        earlier = outcome.duplicate_of
        return (
            "SKIPPED",
            0,
            f"Same content as file_id {earlier.file_id} ({earlier.file_name}), already loaded",
        )
    if outcome.status == "REJECTED":
        return "SKIPPED", 0, f"Rejected: {outcome.reason}"
    return "FAILED", 0, outcome.reason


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
