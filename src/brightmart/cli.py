"""Command line entry point.

Examples:
    python -m brightmart run --as-of 2026-11-27 --dry-run      # validate that day's files, touch nothing
    python -m brightmart run --as-of 2026-11-28                 # one business date: bronze, silver, gold
    python -m brightmart run --as-of 2026-11-28 --bronze-only   # stop after bronze (tests, timing)
    python -m brightmart run --as-of 2026-11-28 --source pos_sales
    python -m brightmart run --as-of 2026-11-28 --catch-up      # earlier days in Landing first (Agent job)
    python -m brightmart run-all                                # every date in Landing, oldest first
    python -m brightmart run-all --until 2026-11-30 --dry-run   # which days and files it would take
    python -m brightmart check-counts                           # file rows = file_log = bronze, per file
    python -m brightmart check-counts --as-of 2026-11-28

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
        help="First process every earlier date still waiting in Landing, oldest first (the daily job)",
    )

    run_all = sub.add_parser(
        "run-all", parents=[common], help="Process every date waiting in Landing, oldest first (Day 0 first)"
    )
    run_all.add_argument("--until", type=_parse_date, help="Stop after this date, YYYY-MM-DD")

    counts = sub.add_parser(
        "check-counts", help="Check that bronze holds exactly the rows of each loaded file (read only)"
    )
    counts.add_argument("--as-of", type=_parse_date, help="Only files of this business date, YYYY-MM-DD")

    # TODO(you): add commands such as `reprocess-file` and `rebuild-month` (brief, Reliability).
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
        what = f"as-of {args.as_of}" if args.command == "run" else "run-all"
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
    print(f"== {day.as_of}  run {day.run_id}  {day.status}: {day.message}")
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
