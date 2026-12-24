"""Reprocess one file, rebuild one month (Task 39, brief 2.5, ADR 0034).

"A single file can be reloaded and a single month rebuilt, with totals unchanged."

reprocess-file <file_id | file name>
    A file that was LOADED is loaded again from its archived copy (found by its hash, so a `__2` copy is
    found too, ADR 0006), under the same file_id: the file-level checks again (name as logged, read,
    columns), then its bronze rows are replaced in one transaction (bronze_loader.reload_bronze), then its
    tables go through silver again (silver.usp_load_table: every unchanged row is a DUPLICATE, nothing is
    written), then gold and the checks, exactly as in a daily run (transform.run_layers). Use it after a
    rule or a reader was fixed: rows the fix now accepts are inserted, rows it reads differently updated.
    Silver never deletes, so a row a stricter rule would now reject stays: rebuild from Day 0 for that.

rebuild-month <yyyy-mm>
    The month's sale lines (by order date) and returns (by return date, plus the returns of the month's
    sale lines) are deleted from gold and loaded again from silver in one transaction (gold.usp_rebuild_month,
    with the daily fact loads themselves), then gold is reconciled with silver (audit.usp_reconcile_gold).
    Use it when gold may have drifted from silver, or after a fact-load fix.

Both take the pipeline lock (ADR 0007) and are one audit.etl_run row each (run_type REPROCESS / REBUILD),
with a step row per piece of work, so they show in gold.vw_pipeline_run like any run. Both record the gold
totals before and after in the run's message (for a rebuild: the month's and the whole warehouse's): with
silver unchanged they must be equal, and the message says "unchanged" or shows both.
A failure alerts (RUN_FAILED); a reprocess or rebuild never sends FILE_MISSING or DQ_SCORE_LOW.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from brightmart import audit
from brightmart.alerts import raise_alerts
from brightmart.checks.row_counts import find_archived
from brightmart.config import Settings
from brightmart.contracts import load_contracts
from brightmart.ingest.bronze_loader import reload_bronze
from brightmart.ingest.validate import validate_file
from brightmart.lock import RunAlreadyActiveError, close_abandoned_runs, pipeline_lock
from brightmart.paths import LandedFile
from brightmart.pipeline import EXIT_ALREADY_RUNNING, EXIT_FAILED, EXIT_OK, MESSAGE_MAX, TRIGGERS, DayResult
from brightmart.transform import SILVER_TABLES, LayerResult, Waiting, _out, run_layers

log = logging.getLogger(__name__)


class RecoveryError(ValueError):
    """The file or month cannot be reprocessed or rebuilt as asked; nothing was changed."""


@dataclass(frozen=True)
class Totals:
    """What the report adds up: sale lines, units, net sales; return lines, units, returned value."""

    sales_lines: int
    sales_quantity: int
    net_sales: Decimal
    return_lines: int
    return_quantity: int
    returned_value: Decimal

    def __str__(self) -> str:
        return (
            f"{self.sales_lines:,} sale lines, {self.sales_quantity:,} units, net {self.net_sales:,.2f}; "
            f"{self.return_lines:,} returns, {self.return_quantity:,} units, {self.returned_value:,.2f}"
        )


@dataclass
class RecoveryResult:
    day: DayResult | None = None  # None: refused by the lock (exit 3)
    before: Totals | None = None  # whole warehouse
    after: Totals | None = None
    month_before: Totals | None = None  # rebuild-month only
    month_after: Totals | None = None
    file: dict | None = None  # reprocess-file: the file_log row (file_id, source, name, date, path, hash)


# --- the gold totals ------------------------------------------------------------------------------------


def gold_totals(conn, month_key: int | None = None) -> Totals:
    """The gold totals: the whole warehouse, or one month (sales by order date, returns by return date)."""
    where = ""
    params: list = []
    if month_key is not None:
        first, after = month_range(month_key)
        where = " WHERE date_key >= ? AND date_key < ?"
        params = [_key(first), _key(after)]
    row = (
        conn.cursor()
        .execute(
            f"""SELECT (SELECT COUNT(*) FROM gold.fact_sales{where}),
                       (SELECT ISNULL(SUM(CAST(quantity AS bigint)), 0) FROM gold.fact_sales{where}),
                       (SELECT ISNULL(SUM(net_sales), 0) FROM gold.fact_sales{where}),
                       (SELECT COUNT(*) FROM gold.fact_returns{where}),
                       (SELECT ISNULL(SUM(CAST(quantity AS bigint)), 0) FROM gold.fact_returns{where}),
                       (SELECT ISNULL(SUM(returned_value), 0) FROM gold.fact_returns{where})""",
            *(params * 6),
        )
        .fetchone()
    )
    conn.commit()
    return Totals(int(row[0]), int(row[1]), Decimal(row[2]), int(row[3]), int(row[4]), Decimal(row[5]))


def compare(what: str, before: Totals, after: Totals) -> str:
    """One line for the run message: unchanged, or both sets of totals."""
    if before == after:
        return f"{what} totals unchanged ({after})"
    return f"{what} totals CHANGED: before {before}; after {after}"


def parse_month(value: str) -> int:
    """'2026-11' -> 202611 (month_key)."""
    match = re.fullmatch(r"(\d{4})-(\d{2})", value.strip())
    if not match or not 1 <= int(match.group(2)) <= 12:
        raise ValueError(f"must be YYYY-MM, got {value!r}")
    return int(match.group(1)) * 100 + int(match.group(2))


def month_range(month_key: int) -> tuple[date, date]:
    """(first day of the month, first day of the next month)."""
    year, month = divmod(month_key, 100)
    return date(year, month, 1), date(year + month // 12, month % 12 + 1, 1)


def _key(day: date) -> int:
    return day.year * 10000 + day.month * 100 + day.day


# --- reprocess-file -------------------------------------------------------------------------------------


def find_file(conn, ref: str) -> dict:
    """The LOADED file_log row of a file_id or a file name (the latest load of that name)."""
    sql = """SELECT file_id, source_name, file_name, landing_date, relative_path, file_hash, status
             FROM audit.file_log WHERE """
    if ref.strip().isdigit():
        rows = conn.cursor().execute(sql + "file_id = ?", int(ref)).fetchall()
    else:
        rows = conn.cursor().execute(sql + "file_name = ? ORDER BY file_id DESC", ref.strip()).fetchall()
    conn.commit()
    if not rows:
        raise RecoveryError(f"No file {ref!r} in audit.file_log")
    loaded = [r for r in rows if r.status == "LOADED"]
    if not loaded:
        raise RecoveryError(
            f"File {ref!r} was never loaded (status {rows[0].status}): only a LOADED file can be "
            "reprocessed. A rejected file is corrected by sending a new file to Landing."
        )
    r = loaded[0]
    return {
        "file_id": int(r.file_id),
        "source": r.source_name,
        "file_name": r.file_name,
        "landing_date": r.landing_date,
        "relative_path": r.relative_path,
        "file_hash": r.file_hash,
    }


def check_file(settings: Settings, conn, ref: str):
    """(file_log row, archived path, validation) of a file to reprocess; RecoveryError if it cannot be."""
    file = find_file(conn, ref)
    contract = load_contracts()[file["source"]]
    archived = find_archived(settings.archive, file["relative_path"], file["file_hash"])
    if archived is None:
        raise RecoveryError(
            f"The archived copy of file_id {file['file_id']} ({file['file_name']}) is not in "
            f"{settings.archive / file['relative_path']} (or a numbered copy with the same content)"
        )
    landed = LandedFile(file["source"], file["landing_date"], archived)
    validation = validate_file(landed, contract, logged_name=file["file_name"])
    return file, archived, validation


def reprocess_file(settings: Settings, ref: str, trigger: str = "MANUAL") -> tuple[int, RecoveryResult]:
    """Load one LOADED file again from Archive: bronze, silver, gold and the checks, under the lock."""
    if trigger not in TRIGGERS:
        raise ValueError(f"trigger must be one of {TRIGGERS}, got {trigger!r}")
    return _locked(settings, lambda conn: _reprocess(conn, settings, ref, trigger))


def _reprocess(conn, settings: Settings, ref: str, trigger: str) -> RecoveryResult:
    file, archived, validation = check_file(settings, conn, ref)
    if not validation.ok:
        raise RecoveryError(f"The archived file no longer passes the file checks: {validation.reason}")
    contracts = load_contracts()
    source, file_id, as_of = file["source"], file["file_id"], file["landing_date"]
    result = RecoveryResult(file=file, before=gold_totals(conn))
    day = DayResult(as_of=as_of, run_type="REPROCESS")
    result.day = day
    day.run_id = audit.start_run(conn, as_of, trigger, "REPROCESS")
    log.info("Run %s: reprocessing file_id %s (%s/%s)", day.run_id, file_id, source, file["file_name"])
    parts = [f"Reprocess file_id {file_id} ({source}/{file['file_name']}, landing date {as_of})"]
    try:
        with audit.step(conn, day.run_id, "reprocess", source) as step:
            step.file_id = file_id
            loaded = reload_bronze(conn, file_id, contracts[source], validation, day.run_id)
            step.rows = loaded.rows
        parts.append(f"{loaded.rows:,} rows back in bronze from {archived.name}")
        tables = [Waiting(file_id, source, table, as_of) for s, table in SILVER_TABLES if s == source]
        day.layers = run_layers(
            conn, day.run_id, as_of, [source], settings.dq_score_alert_threshold, only=tables
        )
        parts.append(day.layers.summary())
        day.status = "FAILED" if day.layers.failed else "SUCCEEDED"
    except Exception as e:  # the bronze reload failed (bronze unchanged), or the run broke
        day.status = "FAILED"
        parts.append(f"FAILED: {type(e).__name__}: {e}")
        log.exception("Run %s: reprocess of file_id %s failed", day.run_id, file_id)
    _finish(conn, settings, day, result, parts, [source], contracts)
    return result


# --- rebuild-month --------------------------------------------------------------------------------------


def rebuild_month(settings: Settings, month: str, trigger: str = "MANUAL") -> tuple[int, RecoveryResult]:
    """Delete one month of gold facts and load it again from silver, then reconcile gold, under the lock."""
    if trigger not in TRIGGERS:
        raise ValueError(f"trigger must be one of {TRIGGERS}, got {trigger!r}")
    month_key = parse_month(month)
    return _locked(settings, lambda conn: _rebuild(conn, settings, month_key, trigger))


def _rebuild(conn, settings: Settings, month_key: int, trigger: str) -> RecoveryResult:
    first, _ = month_range(month_key)
    label = f"{first:%Y-%m}"
    result = RecoveryResult(before=gold_totals(conn), month_before=gold_totals(conn, month_key))
    day = DayResult(as_of=first, run_type="REBUILD")
    result.day = day
    day.run_id = audit.start_run(conn, first, trigger, "REBUILD")
    log.info("Run %s: rebuilding %s of the gold facts", day.run_id, label)
    layers = day.layers = LayerResult()
    parts = [f"Rebuild {label}"]

    def step(name: str, work) -> None:
        try:
            with audit.step(conn, day.run_id, name) as s:
                s.rows, problem = work(conn.cursor())
                if problem:
                    s.status, s.error = "FAILED", problem
            layers.steps.append((name, "FAILED" if problem else "SUCCEEDED", problem))
        except Exception as e:  # recorded FAILED by audit.step; the rebuild was rolled back as a whole
            layers.steps.append((name, "FAILED", f"{type(e).__name__}: {e}"))
            log.exception("Step %s failed", name)

    def rebuild(cur):
        deleted_sales, sales, deleted_returns, returns = _out(
            cur, "gold.usp_rebuild_month", [day.run_id, month_key], 4
        )
        parts.append(
            f"{deleted_sales:,} sale lines and {deleted_returns:,} returns deleted, "
            f"{sales:,} and {returns:,} loaded again from silver"
        )
        return sales + returns, None

    def reconcile_gold(cur):
        layers.gold_checks_failed = _out(cur, "audit.usp_reconcile_gold", [day.run_id], 1)[0]
        n = layers.gold_checks_failed
        return n, (f"{n} gold check(s) differ from silver: see audit.v_gold_reconciliation" if n else None)

    try:
        step("gold rebuild_month", rebuild)
        step("check reconcile_gold", reconcile_gold)  # always: after a failure it shows where gold stands
        if layers.failed:
            parts += [
                f"{status} {name}: {error}" for name, status, error in layers.steps if status == "FAILED"
            ]
        else:
            parts.append("gold equals silver")
        result.month_after = gold_totals(conn, month_key)
        parts.append(compare(f"month {label}", result.month_before, result.month_after))
        day.status = "FAILED" if layers.failed else "SUCCEEDED"
    except Exception as e:  # the run broke (e.g. SQL Server gone)
        day.status = "FAILED"
        parts.append(f"FAILED: {type(e).__name__}: {e}")
        log.exception("Run %s: rebuild of %s failed", day.run_id, label)
    _finish(conn, settings, day, result, parts, [], load_contracts())
    return result


# --- shared ---------------------------------------------------------------------------------------------


def _finish(conn, settings, day: DayResult, result: RecoveryResult, parts, sources, contracts) -> None:
    """Totals after, the run row closed with its message, then the alerts (RUN_FAILED only)."""
    try:
        result.after = gold_totals(conn)
        parts.append(compare("gold", result.before, result.after))
    except Exception:
        log.exception("Run %s: could not read the gold totals", day.run_id)
    day.message = "; ".join(p for p in parts if p)[:MESSAGE_MAX]
    try:
        audit.finish_run(conn, day.run_id, day.status, day.message)
    except Exception:
        log.exception("Could not record the end of run %s", day.run_id)
    log.info("Run %s %s: %s", day.run_id, day.status, day.message)
    try:
        day.alerts = raise_alerts(conn, settings, day, sources, contracts)
    except Exception:
        log.exception("Run %s: alerts failed", day.run_id)


def _locked(settings: Settings, work) -> tuple[int, RecoveryResult]:
    """Run work(conn) under the pipeline lock, like pipeline.run (ADR 0007)."""
    from brightmart.db import connect

    lock_conn = connect(settings)
    try:
        with pipeline_lock(lock_conn):
            conn = connect(settings)
            try:
                close_abandoned_runs(conn)
                result = work(conn)
            finally:
                conn.close()
    except RunAlreadyActiveError as e:
        log.warning("%s", e)
        return EXIT_ALREADY_RUNNING, RecoveryResult()
    finally:
        lock_conn.close()
    return (EXIT_OK if result.day.ok else EXIT_FAILED), result
