"""Command line entry point.

Examples:
    python -m brightmart run --as-of 2026-11-27 --dry-run
    python -m brightmart run --as-of 2026-11-28
    python -m brightmart run --as-of 2026-11-28 --source pos_sales
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date

from brightmart import pipeline
from brightmart.config import SettingsError, load_settings


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"--as-of must be YYYY-MM-DD, got {value!r}") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="brightmart", description="BrightMart data pipeline")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Process one business date from Landing")
    run.add_argument(
        "--as-of", type=_parse_date, required=True, help="Business (landing) date to process, YYYY-MM-DD"
    )
    run.add_argument(
        "--source", action="append", dest="sources", help="Limit to one source folder; repeat for several"
    )
    run.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate the files that would be processed and stop; moves nothing",
    )

    # TODO(you): add commands such as `reprocess-file` and `rebuild-month` (brief, Reliability).
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings()
    except SettingsError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.command == "run":
        if args.dry_run:
            rows = pipeline.plan(settings, args.as_of, args.sources)
            if not rows:
                print(f"No files in {settings.landing} for {args.as_of}")
            for r in rows:
                if r["ok"]:
                    counts = ", ".join(f"{table} {n}" for table, n in r["rows"].items())
                    status = f"ok: {counts}" + (f" (schema drift: {r['drift']})" if r["drift"] else "")
                else:
                    status = f"REJECT: {r['reason']}"
                print(f"{r['source']:<15} {r['file']:<45} {status}")
            return 0
        return pipeline.run(settings, args.as_of, args.sources)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
