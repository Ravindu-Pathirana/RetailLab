"""E-mail alerts (Task 37, brief 5.3, ADR 0032): failed run, missing expected file, low data-quality score.

"A failed run, a missing expected file or a low data-quality score sends an e-mail."

After each day's run is recorded (pipeline.run_day), raise_alerts decides what to report and sends one e-mail
per kind of problem:

  RUN_FAILED     the run is FAILED: a file failed to load, a step failed, a check found a difference, or the
                 run broke. The mail lists the failed files and steps with their errors.
  FILE_MISSING   a source the expected-file calendar (contract `arrival`, Task 69 ADR 0037) schedules for the
                 date (`daily`, or `weekly` on one of its weekdays) has no file for it (in this run or an
                 earlier run of the same date, whatever its status), or a source with `arrival: on_change`
                 (stores, products: a snapshot only when something changed) has never been loaded.
  DQ_SCORE_LOW   a source scored below DQ_SCORE_ALERT_THRESHOLD (audit.dq_score). The mail shows the
                 score, the counts and the rules that rejected most rows. A rejected file scores 0, so it
                 alerts here.

Every alert is written to audit.alert_log with its status: SENT, FAILED (the mail server did not take it:
logged, the run's status is not changed) or NOT_SENT (ALERT_TO is empty: tests, or alerts switched off).
A run that cannot start at all (SQL Server down) is reported by the CLI with alert_run_not_started, which
needs no database.

For local testing run smtp4dev or Papercut and point SMTP_HOST/SMTP_PORT at it.
"""

from __future__ import annotations

import logging
import smtplib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from email.message import EmailMessage
from typing import TYPE_CHECKING

from brightmart.config import Settings
from brightmart.contracts import Contract

if TYPE_CHECKING:  # pipeline imports this module
    from brightmart.pipeline import DayResult

log = logging.getLogger(__name__)

SUBJECT_PREFIX = "[BrightMart pipeline]"
TOP_RULES = 3  # rules listed per source in a DQ alert
BODY_MAX = 4000  # audit.alert_log.body


@dataclass
class Alert:
    alert_type: str  # RUN_FAILED | FILE_MISSING | DQ_SCORE_LOW | RUN_NOT_STARTED
    subject: str
    body: str
    status: str = "PENDING"  # SENT | FAILED | NOT_SENT once delivered
    error: str | None = None


@dataclass(frozen=True)
class LowScore:
    source: str
    score: float
    threshold: float
    rows_checked: int
    rows_rejected: int
    rows_warned: int
    files_rejected: int
    top_rules: tuple[tuple[str, int], ...] = ()  # (rule_code, rows), most rows first


def send_alert(settings: Settings, subject: str, body: str) -> None:
    """Send one e-mail to ALERT_TO (comma-separated addresses). Raises on any mail error."""
    msg = EmailMessage()
    msg["From"] = settings.alert_from
    msg["To"] = settings.alert_to
    msg["Subject"] = f"{SUBJECT_PREFIX} {subject}"
    msg.set_content(body)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as smtp:
        if settings.smtp_user:  # smtp4dev / Papercut need no login; a real server does
            smtp.starttls()
            smtp.login(settings.smtp_user, settings.smtp_password or "")
        smtp.send_message(msg)


def deliver(settings: Settings, alert: Alert) -> Alert:
    """Send the alert and set its status; never raises (a mail problem must not break the pipeline)."""
    if not settings.alert_to.strip():
        alert.status, alert.error = "NOT_SENT", "ALERT_TO is not set"
        log.warning("Alert not sent (ALERT_TO is not set): %s", alert.subject)
        return alert
    try:
        send_alert(settings, alert.subject, alert.body)
    except Exception as e:  # OSError (no server), smtplib.SMTPException, ...
        alert.status, alert.error = "FAILED", f"{type(e).__name__}: {e}"[:1000]
        log.error(
            "Alert could not be sent via %s:%s: %s (%s)",
            settings.smtp_host,
            settings.smtp_port,
            alert.subject,
            alert.error,
        )
    else:
        alert.status, alert.error = "SENT", None
        log.info("Alert sent to %s: %s", settings.alert_to, alert.subject)
    return alert


# --- what to report --------------------------------------------------------------------------------------


def missing_sources(
    contracts: dict[str, Contract],
    sources: Iterable[str],
    arrived: set[str],
    ever_loaded: set[str],
    as_of: date,
) -> list[str]:
    """Sources whose expected file is missing: scheduled for as_of by the calendar (daily, weekly on its
    weekdays) with no file for the date (arrived), or on_change ones never loaded up to the date."""
    missing = []
    for source in sources:
        contract = contracts[source]
        if (contract.scheduled_on(as_of) and source not in arrived) or (
            contract.arrival == "on_change" and source not in ever_loaded
        ):
            missing.append(source)
    return missing


def build_alerts(
    day: DayResult,
    missing: list[str],
    low_scores: list[LowScore],
    contracts: dict[str, Contract],
    settings: Settings,
) -> list[Alert]:
    """The alerts for one day's run, in a fixed order: failed run, missing files, low DQ score."""
    alerts = []
    where = f"for {day.as_of} (run {day.run_id})"
    if day.status == "FAILED":
        alerts.append(Alert("RUN_FAILED", f"Run FAILED {where}", _failed_body(day)))
    if missing:
        alerts.append(
            Alert(
                "FILE_MISSING",
                f"Missing file {where}: {', '.join(missing)}",
                _missing_body(day, missing, contracts, settings),
            )
        )
    if low_scores:
        scores = ", ".join(f"{s.source} {s.score:.4f}" for s in low_scores)
        alerts.append(
            Alert(
                "DQ_SCORE_LOW",
                f"Low data-quality score {where}: {scores} (threshold {low_scores[0].threshold:.2f})",
                _low_score_body(day, low_scores),
            )
        )
    return alerts


def _failed_body(day: DayResult) -> str:
    lines = [
        f"The pipeline run {day.run_id} for business date {day.as_of} FAILED.",
        "",
        f"Summary: {day.message}",
    ]
    failed_files = [f for f in day.files if f.status == "FAILED"]
    if failed_files:
        lines += ["", "Files that failed to load (they stay in Landing; the next run tries them again):"]
        lines += [f"  - {f.source}/{f.file_name}: {f.reason}" for f in failed_files]
    steps = [s for s in (day.layers.steps if day.layers else []) if s[1] in ("FAILED", "SKIPPED")]
    if steps:
        lines += ["", "Steps that failed or were skipped:"]
        lines += [f"  - {name}: {status}" + (f" - {error}" if error else "") for name, status, error in steps]
    lines += [
        "",
        "What to do: find the cause in the audit trail, fix it, then run the date again",
        f"(python -m brightmart run --as-of {day.as_of}). Every step and its error:",
        f"  SELECT * FROM audit.v_run_log WHERE run_id = {day.run_id};",
    ]
    return "\n".join(lines)


def _missing_body(day: DayResult, missing: list[str], contracts: dict[str, Contract], settings) -> str:
    lines = [f"Business date {day.as_of}: these expected files did not arrive (run {day.run_id}):", ""]
    folder = f"{day.as_of:%Y}\\{day.as_of:%m}\\{day.as_of:%d}"
    for source in missing:
        contract = contracts[source]
        expected = {
            "daily": f"a file every day in {settings.landing}\\{source}\\{folder}",
            "weekly": f"a file on {day.as_of:%A}s in {settings.landing}\\{source}\\{folder}",
        }.get(contract.arrival, "a first full snapshot (none was ever loaded)")
        lines.append(f"  - {source}: {expected}, name like {contract.file_pattern.pattern}")
    lines += [
        "",
        "Ask the source system for the file. When it lands in that folder, the next morning's run loads it",
        f"first (catch-up), or run it now: python -m brightmart run --as-of {day.as_of}",
        "Data for this date is incomplete in the report until then.",
    ]
    return "\n".join(lines)


def _low_score_body(day: DayResult, low_scores: list[LowScore]) -> str:
    lines = [
        f"Business date {day.as_of} (run {day.run_id}): data-quality score below the threshold "
        f"{low_scores[0].threshold:.2f}.",
        "Score = (rows received - rejected - 0.5 x warned) / rows received; a rejected file scores 0.",
        "",
    ]
    for s in low_scores:
        lines.append(
            f"  - {s.source}: {s.score:.4f} ({s.rows_checked:,} rows received, {s.rows_rejected:,} rejected, "
            f"{s.rows_warned:,} warned, {s.files_rejected} file(s) rejected)"
        )
        if s.top_rules:
            lines.append("      most rejected by: " + ", ".join(f"{rule} {n:,}" for rule, n in s.top_rules))
    lines += [
        "",
        "The run itself succeeded: good rows are loaded, rejected rows are kept with the reason in",
        f"audit.dq_error. Rows: SELECT * FROM audit.v_dq_error WHERE run_id = {day.run_id};",
        "Send the rejected rows back to the source owner if the problem is new.",
    ]
    return "\n".join(lines)


# --- database --------------------------------------------------------------------------------------------


def files_seen(conn, as_of: date) -> tuple[set[str], set[str]]:
    """(sources with a file for as_of, any status; sources with a file LOADED on or before as_of)."""
    rows = (
        conn.cursor()
        .execute(
            "SELECT source_name, "
            "MAX(CASE WHEN landing_date = ? THEN 1 ELSE 0 END) AS arrived, "
            "MAX(CASE WHEN status = 'LOADED' AND landing_date <= ? THEN 1 ELSE 0 END) AS loaded "
            "FROM audit.file_log GROUP BY source_name",
            as_of,
            as_of,
        )
        .fetchall()
    )
    return {r.source_name for r in rows if r.arrived}, {r.source_name for r in rows if r.loaded}


def low_scores(conn, run_id: int) -> list[LowScore]:
    """Sources of the run below their threshold (audit.dq_score), with the rules that rejected most rows."""
    cur = conn.cursor()
    scores = cur.execute(
        "SELECT source_name, score, threshold, rows_checked, rows_rejected, rows_warned, files_rejected "
        "FROM audit.dq_score WHERE run_id = ? AND is_below_threshold = 1 ORDER BY source_name",
        run_id,
    ).fetchall()
    if not scores:
        return []
    rules: dict[str, list[tuple[str, int]]] = {}
    for r in cur.execute(
        "SELECT f.source_name, e.rule_code, COUNT(DISTINCT CONCAT(e.table_name, '|', e.source_row_num)) AS n "
        "FROM audit.dq_error AS e JOIN audit.file_log AS f ON f.file_id = e.file_id "
        "WHERE e.run_id = ? AND e.severity = 'REJECT' "
        "GROUP BY f.source_name, e.rule_code ORDER BY f.source_name, n DESC, e.rule_code",
        run_id,
    ).fetchall():
        rules.setdefault(r.source_name, []).append((r.rule_code, r.n))
    return [
        LowScore(
            s.source_name,
            float(s.score),
            float(s.threshold),
            s.rows_checked,
            s.rows_rejected,
            s.rows_warned,
            s.files_rejected,
            tuple(rules.get(s.source_name, [])[:TOP_RULES]),
        )
        for s in scores
    ]


def record(conn, run_id: int, as_of: date, alert: Alert, recipients: str) -> None:
    conn.cursor().execute(
        "INSERT audit.alert_log (run_id, as_of_date, alert_type, subject, body, recipients, status, error) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        run_id,
        as_of,
        alert.alert_type,
        alert.subject[:400],
        alert.body[:BODY_MAX],
        recipients[:400],
        alert.status,
        alert.error,
    )
    conn.commit()


def raise_alerts(
    conn, settings: Settings, day: DayResult, sources: list[str], contracts: dict[str, Contract]
) -> list[Alert]:
    """Decide, send and record the alerts of a recorded run. Never raises.

    If the database cannot be read (the run broke because SQL Server went away), the failed-run alert is
    still mailed; only the missing-file and DQ checks, and the audit row, are lost.

    A reprocess or rebuild run (Task 39) only alerts when it fails: it expects no files for its date, and
    the scores of a reprocessed file were alerted by the daily run that first loaded it.
    """
    if day.run_id is None:
        return []
    missing: list[str] = []
    scores: list[LowScore] = []
    try:
        if day.run_type == "DAILY":
            arrived, ever_loaded = files_seen(conn, day.as_of)
            # a file the run found but could not even read (held open by another program) has no file_log
            # row: it arrived, and the RUN_FAILED alert names it (Task 38)
            arrived |= {f.source for f in day.files}
            missing = missing_sources(contracts, sources, arrived, ever_loaded, day.as_of)
            scores = low_scores(conn, day.run_id)
            conn.commit()
    except Exception:
        log.exception("Run %s: could not read the audit tables for alerts", day.run_id)
        _rollback(conn)
    alerts = build_alerts(day, missing, scores, contracts, settings)
    for alert in alerts:
        deliver(settings, alert)
        try:
            record(conn, day.run_id, day.as_of, alert, settings.alert_to)
        except Exception:
            log.exception("Run %s: could not record alert %s", day.run_id, alert.alert_type)
            _rollback(conn)
    return alerts


def alert_run_not_started(settings: Settings, what: str, error: BaseException) -> Alert:
    """The run could not start (e.g. SQL Server unreachable): mail it; no database to record it in."""
    alert = Alert(
        "RUN_NOT_STARTED",
        f"Run could not start ({what})",
        "\n".join(
            [
                f"The pipeline run ({what}) could not start, so nothing was loaded:",
                f"  {type(error).__name__}: {error}",
                "",
                "Check that SQL Server is running and reachable with the settings in .env, then run again.",
                "Files stay in Landing; the next morning's run catches up every waiting date.",
            ]
        ),
    )
    return deliver(settings, alert)


def _rollback(conn) -> None:
    try:
        conn.rollback()
    except Exception:
        pass
