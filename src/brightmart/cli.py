"""Command line entry point.

Examples:
    python -m brightmart run --as-of 2026-11-27 --dry-run      # validate that day's files, touch nothing
    python -m brightmart run --as-of 2026-11-28                 # one business date: bronze, silver, gold
    python -m brightmart run --as-of 2026-11-28 --bronze-only   # stop after bronze (tests, timing)
    python -m brightmart run --as-of 2026-11-28 --source pos_sales
    python -m brightmart run --as-of 2026-11-28 --catch-up      # earlier days still to do first (Agent job)
    python -m brightmart run-all                                # every date still to do, oldest first
    python -m brightmart run-all --until 2026-11-30 --dry-run   # which days and files it would take
    python -m brightmart check-counts                           # file rows = file_log = bronze, per file
    python -m brightmart check-counts --as-of 2026-11-28
    python -m brightmart reprocess-file 7                       # load file_id 7 again from Archive
    python -m brightmart reprocess-file sales_20261128.csv --dry-run   # find and check it, change nothing
    python -m brightmart rebuild-month 2026-11                  # a month of gold facts again from silver

Exit codes (pipeline.EXIT_*): 0 ok, 1 a file failed to load, a step failed or the run broke (check-counts:
a count differs), 2 settings or arguments wrong, 3 another run is active (nothing changed).
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date

from brightmart import alerts, pipeline
from brightmart.config import SettingsError, load_settings


def _parse_month(value: str) -> str:
    from brightmart.recovery import parse_month

    try:
        parse_month(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return value


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"must be YYYY-MM-DD, got {value!r}") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="brightmart", description="BrightMart data pipeline")
    sub = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--source", action="append", dest="sources", help="Limit to one source folder; repeat for several"
    )
    common.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate the files that would be processed and stop; moves nothing",
    )
    common.add_argument(
        "--trigger",
        choices=pipeline.TRIGGERS,
        default="MANUAL",
        help="Recorded in audit.etl_run (the SQL Agent job passes AGENT)",
    )
    common.add_argument(
        "--bronze-only",
        action="store_true",
        help="Load the files into bronze and stop: no silver, gold or checks",
    )

    run = sub.add_parser("run", parents=[common], help="Process one business date from Landing")
    run.add_argument(
        "--as-of", type=_parse_date, required=True, help="Business (landing) date to process, YYYY-MM-DD"
    )
    run.add_argument(
        "--catch-up",
        action="store_true",
        help="First process every earlier date still to do (waiting in Landing or left unfinished by a "
        "crash), oldest first (the daily job)",
    )

    run_all = sub.add_parser(
        "run-all",
        parents=[common],
        help="Process every date waiting in Landing or left unfinished by a crash, oldest first",
    )
    run_all.add_argument("--until", type=_parse_date, help="Stop after this date, YYYY-MM-DD")

    counts = sub.add_parser(
        "check-counts", help="Check that bronze holds exactly the rows of each loaded file (read only)"
    )
    counts.add_argument("--as-of", type=_parse_date, help="Only files of this business date, YYYY-MM-DD")

    # Task 39 (brief 2.5, ADR 0034): reload one file, rebuild one month, totals unchanged
    recover = argparse.ArgumentParser(add_help=False)
    recover.add_argument(
        "--trigger", choices=pipeline.TRIGGERS, default="MANUAL", help="Recorded in audit.etl_run"
    )
    reprocess = sub.add_parser(
        "reprocess-file",
        parents=[recover],
        help="Load one loaded file again from Archive: bronze, silver, gold and the checks",
    )
    reprocess.add_argument("file", help="The file's file_id, or its file name, as in audit.file_log")
    reprocess.add_argument(
        "--dry-run", action="store_true", help="Find the archived copy and check it; change nothing"
    )
    rebuild = sub.add_parser(
        "rebuild-month",
        parents=[recover],
        help="Delete one month of the gold facts and load it again from silver",
    )
    rebuild.add_argument("month", type=_parse_month, help="The month, YYYY-MM (order date / return date)")
    rebuild.add_argument(
        "--dry-run", action="store_true", help="Show the month's gold totals; change nothing"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings()
    except SettingsError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return pipeline.EXIT_CONFIG

    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    try:
        if args.command == "run":
            if args.dry_run:
                dates = (
                    pipeline.catch_up_dates(settings, args.as_of, args.sources)
                    if args.catch_up
                    else [args.as_of]
                )
                for as_of in dates:
                    if args.catch_up:
                        print(f"== {as_of}")
                    _print_plan(pipeline.plan(settings, as_of, args.sources), settings, as_of)
                return pipeline.EXIT_OK
            code, days = pipeline.run(
                settings, args.as_of, args.sources, args.trigger, args.bronze_only, args.catch_up
            )
        elif args.command == "check-counts":
            return _check_counts(settings, args.as_of)
        elif args.command in ("reprocess-file", "rebuild-month"):
            return _recover(settings, args)
        elif args.command == "run-all":
            if args.dry_run:
                dates = pipeline.pending_dates(settings, args.sources, args.until)
                if not dates:
                    print(f"No files waiting in {settings.landing}")
                for as_of in dates:
                    print(f"== {as_of}")
                    _print_plan(pipeline.plan(settings, as_of, args.sources), settings, as_of)
                return pipeline.EXIT_OK
            code, days = pipeline.run_all(settings, args.sources, args.trigger, args.until, args.bronze_only)
        else:  # pragma: no cover - argparse refuses other commands
            return pipeline.EXIT_CONFIG
    except pipeline.UnknownSourceError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return pipeline.EXIT_CONFIG
    except Exception as exc:  # the run could not start, e.g. SQL Server unreachable: no run row, so mail it
        logging.getLogger("brightmart").exception("The run could not start")
        what = {
            "run": f"as-of {getattr(args, 'as_of', '')}",
            "reprocess-file": f"reprocess-file {getattr(args, 'file', '')}",
            "rebuild-month": f"rebuild-month {getattr(args, 'month', '')}",
        }.get(args.command, args.command)
        alert = alerts.alert_run_not_started(settings, what, exc)
        print(f"The run could not start: {type(exc).__name__}: {exc}", file=sys.stderr)
        print(f"   alert {alert.alert_type:<15} {alert.status:<8} {alert.subject}", file=sys.stderr)
        return pipeline.EXIT_FAILED

    if code == pipeline.EXIT_ALREADY_RUNNING:
        print("Another pipeline run is active: this run exited without changing anything.")
    elif not days:
        print(f"No files waiting in {settings.landing}")
    for day in days:
        _print_day(day)
    return code


def _recover(settings, args) -> int:
    """reprocess-file and rebuild-month (Task 39): print the run and the gold totals before and after."""
    from brightmart import recovery
    from brightmart.db import connect

    try:
        if args.dry_run:
            conn = connect(settings)
            try:
                if args.command == "reprocess-file":
                    file, archived, validation = recovery.check_file(settings, conn, args.file)
                    print(
                        f"file_id {file['file_id']}  {file['source']}/{file['file_name']}  "
                        f"landing date {file['landing_date']}\n   archived copy: {archived}"
                    )
                    if validation.ok:
                        rows = ", ".join(f"{t} {len(df):,}" for t, df in validation.tables.items())
                        print(f"   ok: {rows} rows would be loaded again")
                    else:
                        print(f"   CANNOT be reprocessed: {validation.reason}")
                        return pipeline.EXIT_FAILED
                else:
                    month_key = recovery.parse_month(args.month)
                    print(f"{args.month}: {recovery.gold_totals(conn, month_key)}")
            finally:
                conn.close()
            return pipeline.EXIT_OK
        if args.command == "reprocess-file":
            code, result = recovery.reprocess_file(settings, args.file, args.trigger)
        else:
            code, result = recovery.rebuild_month(settings, args.month, args.trigger)
    except recovery.RecoveryError as exc:
        print(f"Error: {str(exc).rstrip('.')}. Nothing was changed.", file=sys.stderr)
        return pipeline.EXIT_CONFIG
    if code == pipeline.EXIT_ALREADY_RUNNING:
        print("Another pipeline run is active: this run exited without changing anything.")
        return code
    _print_day(result.day)
    for label, before, after in (
        (
            f"month {args.month}" if args.command == "rebuild-month" else None,
            result.month_before,
            result.month_after,
        ),
        ("gold", result.before, result.after),
    ):
        if label and before is not None and after is not None:
            verdict = "unchanged" if before == after else "CHANGED"
            print(f"   {label} before: {before}")
            print(f"   {label} after:  {after}  ({verdict})")
    return code


def _check_counts(settings, as_of: date | None) -> int:
    """Print file / file_log / bronze row counts per LOADED file; exit 1 if any differ."""
    from brightmart.checks.row_counts import check_loaded_files
    from brightmart.contracts import load_contracts
    from brightmart.db import connect

    conn = connect(settings)
    try:
        checks = check_loaded_files(conn, load_contracts(), settings.archive, as_of=as_of)
    finally:
        conn.close()
    if not checks:
        print("No loaded files" + (f" for {as_of}" if as_of else ""))
        return pipeline.EXIT_OK
    print(f"{'':4} {'date':<10} {'source':<15} {'file':<45} {'file':>9} {'logged':>9} {'bronze':>9}")
    for c in checks:
        file_rows = f"{sum(c.file_rows.values()):,}" if c.archived else "-"
        print(
            f"{'OK' if c.ok else 'DIFF':<4} {c.landing_date!s:<10} {c.source:<15} {c.file_name:<45} "
            f"{file_rows:>9} {c.rows_read or 0:>9,} {sum(c.bronze_rows.values()):>9,}"
        )
        if not c.ok:
            print(f"     {c.problem}")
    bad = [c for c in checks if not c.ok]
    total = sum(sum(c.bronze_rows.values()) for c in checks)
    print(
        f"{len(checks)} files, {total:,} bronze rows: "
        + (f"{len(bad)} DIFFER" if bad else "all counts match")
    )
    return pipeline.EXIT_FAILED if bad else pipeline.EXIT_OK


def _print_plan(rows: list[dict], settings, as_of: date) -> None:
    if not rows:
        print(f"No files in {settings.landing} for {as_of}")
    for r in rows:
        if r["ok"]:
            counts = ", ".join(f"{table} {n}" for table, n in r["rows"].items())
            status = f"ok: {counts}" + (f" (schema drift: {r['drift']})" if r["drift"] else "")
        else:
            status = f"REJECT: {r['reason']}"
        print(f"{r['source']:<15} {r['file']:<45} {status}")


def _print_day(day: pipeline.DayResult) -> None:
    kind = "" if day.run_type == "DAILY" else f"  {day.run_type}"
    print(f"== {day.as_of}  run {day.run_id}{kind}  {day.status}: {day.message}")
    for f in day.files:
        if f.status == "LOADED":
            detail = f"{f.rows:,} rows"
        elif f.status == "SKIPPED_DUPLICATE":
            detail = f"same content as file_id {f.duplicate_of.file_id} ({f.duplicate_of.file_name})"
        else:
            detail = f.reason or ""
        print(f"   {f.status:<17} {f.source:<15} {f.file_name:<45} {detail}")
    if day.layers:
        for name, status, error in day.layers.steps:
            if status != "SUCCEEDED":
                print(f"   {status:<17} {name:<61} {error or ''}")
    for alert in day.alerts:
        note = f" ({alert.error})" if alert.error else ""
        print(f"   alert {alert.alert_type:<15} {alert.status:<8} {alert.subject}{note}")


if __name__ == "__main__":
    raise SystemExit(main())
