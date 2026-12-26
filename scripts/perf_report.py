"""Fill the tables of Docs/performance_report.md from the benchmark results (requirement 6.1, 6.2; Task 45).

    python scripts\\perf_report.py           # rewrite the generated tables in the report
    python scripts\\perf_report.py --check   # exit 1 if the report does not match the results (CI test)

The report's numbers are never typed by hand: each table sits between `<!-- generated:NAME -->` and
`<!-- /generated:NAME -->` and is rebuilt from Docs/performance/*.json (written by scripts\\benchmark.py).
The text around the tables is written by hand. A unit test runs --check, so a new benchmark result that is
copied in without regenerating the report fails CI.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RESULTS = REPO / "Docs" / "performance"
REPORT = REPO / "Docs" / "performance_report.md"

BEFORE, AFTER = "baseline", "tuned"
# Each tuning change measured on its own (ADR 0040), in the order they were made.
STEPS = [
    ("baseline", "Baseline (before tuning)", "kept"),
    ("step1-tablock", "1. Parallel rule check (`WITH (TABLOCK)`)", "kept"),
    ("step2-openjson", "2. + bronze insert through `OPENJSON`", "kept"),
    ("step3-dbfiles", "3. + SIMPLE recovery, 1 GB files", "kept"),
    ("step4-columnstore", "4. + clustered columnstore on the sales fact", "**rejected**"),
    ("tuned", "Final: 1 + 2 + 3 + 5. one string per distinct value in the CSV reader", "kept"),
]
MEASURES = [
    ("history_load", "History load (Day 0 run)"),
    ("daily_run", "Daily run (slowest of the 7)"),
    ("monthly_query", "Monthly sales query (warm cache)"),
]
PHASES = ("bronze", "silver", "gold", "check")


def load(name: str, folder: Path = RESULTS) -> dict:
    return json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))


def _s(x: float) -> str:
    return f"{x:,.2f} s" if x < 10 else f"{x:,.1f} s"


def _change(before: float, after: float) -> str:
    pct = (after - before) / before * 100
    return f"{pct:+.0f}%"


def table_targets(before: dict, after: dict) -> str:
    rows = [
        "| Measure | Target | Before: median / worst | After: median / worst | Change (median) | Met after |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for key, label in MEASURES:
        b, a = before["summary"][key], after["summary"][key]
        rows.append(
            f"| {label} | < {_s(a['target_seconds'])} | "
            f"{_s(b['median_seconds'])} / {_s(b['worst_seconds'])} | "
            f"{_s(a['median_seconds'])} / {_s(a['worst_seconds'])} | "
            f"{_change(b['median_seconds'], a['median_seconds'])} | "
            f"{'yes, every repetition' if a['meets_target'] else 'NO'} |"
        )
    rows.append("")
    rows.append(
        f"Before: {len(before['repetitions'])} repetitions ({before['started_at'][:10]}); after: "
        f"{len(after['repetitions'])} repetitions ({after['started_at'][:10]}); "
        f"{after['sales_lines']:,} sales lines, seed {after['seed']}, a fresh database for every repetition."
    )
    return "\n".join(rows)


def table_laptop(result: dict) -> str:
    m, q = result["machine"], result["sql_server"]
    rows = ["| Part | Value |", "| --- | --- |"]
    rows.append(f"| CPU | {m['cpu']}, {m['cores']} cores, {m['logical_processors']} logical processors |")
    rows.append(f"| Memory | {m['memory_gb']} GB |")
    for d in m["disks"]:
        rows.append(f"| Disk | {d['name']}: {d['media']}, {d['bus']}, {d['size_gb']} GB |")
    rows.append(f"| Operating system | {m['os']} |")
    rows.append(
        f"| SQL Server | {q['version']} {q['edition']}; max server memory {q['max_server_memory_mb']:,} MB; "
        f"MAXDOP {q['maxdop']} |"
    )
    rows.append(f"| Python | {m['python']} |")
    return "\n".join(rows)


def _median_phase(result: dict, phase: str) -> float:
    return statistics.median(r["days"][0]["phases"][phase] for r in result["repetitions"])


def table_phases(before: dict, after: dict) -> str:
    rows = [
        "| Phase of the history load | Before (median) | After (median) | Change |",
        "| --- | ---: | ---: | ---: |",
    ]
    for phase in PHASES:
        b, a = _median_phase(before, phase), _median_phase(after, phase)
        rows.append(f"| {phase} | {_s(b)} | {_s(a)} | {_change(b, a) if b else ''} |")
    b = statistics.median(r["history_load_seconds"] for r in before["repetitions"])
    a = statistics.median(r["history_load_seconds"] for r in after["repetitions"])
    rows.append(f"| **whole run** | **{_s(b)}** | **{_s(a)}** | **{_change(b, a)}** |")
    return "\n".join(rows)


def table_daily(before: dict, after: dict) -> str:
    rows = ["| Business date | Before (median) | After (median) |", "| --- | ---: | ---: |"]
    for i, day in enumerate(before["repetitions"][0]["days"][1:], start=1):
        b = statistics.median(r["days"][i]["seconds"] for r in before["repetitions"])
        a = statistics.median(r["days"][i]["seconds"] for r in after["repetitions"])
        rows.append(f"| {day['as_of']} | {_s(b)} | {_s(a)} |")
    return "\n".join(rows)


def table_steps(folder: Path = RESULTS) -> str:
    rows = [
        "| Change | Repetitions | History load median / worst | bronze | silver | gold | Slowest daily "
        "| Monthly query | Decision |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for name, label, decision in STEPS:
        r = load(name, folder)
        s = r["summary"]
        rows.append(
            f"| {label} | {len(r['repetitions'])} | {_s(s['history_load']['median_seconds'])} / "
            f"{_s(s['history_load']['worst_seconds'])} | "
            + " | ".join(_s(_median_phase(r, p)) for p in ("bronze", "silver", "gold"))
            + f" | {_s(s['daily_run']['median_seconds'])} | {_s(s['monthly_query']['median_seconds'])} "
            f"| {decision} |"
        )
    return "\n".join(rows)


def table_stalls(folder: Path = RESULTS) -> str:
    """Every repetition whose history load took more than twice its run's median: what it waited on."""
    rows = [
        "| Result file | Repetition | History load | Its run's median | Slow phase "
        "| Biggest SQL Server wait (not parallelism) |",
        "| --- | ---: | ---: | ---: | --- | --- |",
    ]
    names = ["baseline-first-run", "baseline"] + [n for n, _, _ in STEPS[1:]]
    names.insert(names.index("tuned"), "tuned-first-run")
    for name in names:
        r = load(name, folder)
        median = r["summary"]["history_load"]["median_seconds"]
        for i, rep in enumerate(r["repetitions"], 1):
            if rep["history_load_seconds"] > 2 * median:
                phases = rep["days"][0]["phases"]
                slow = max(PHASES, key=lambda p: phases[p])
                wait = stall_wait(rep)
                rows.append(
                    f"| {name} | {i} | {_s(rep['history_load_seconds'])} | {_s(median)} | "
                    f"{slow} {_s(phases[slow])} | {wait} |"
                )
    return "\n".join(rows)


# Parallelism waits are in every run (each thread counts its own wait), so they do not explain a stall.
PARALLELISM = ("CXPACKET", "CXCONSUMER", "CXSYNC_PORT", "CXSYNC_CONSUMER")
NOTABLE_WAIT_SECONDS = 30


def stall_wait(rep: dict) -> str:
    """The biggest wait of a slow history load other than parallelism, or why there is none."""
    if "history_top_waits" not in rep:
        return "not recorded yet (before the benchmark recorded waits)"
    waits = [w for w in rep["history_top_waits"] if w["wait_type"] not in PARALLELISM]
    top = max(waits, key=lambda w: w["seconds"], default=None)
    if top is None or top["seconds"] < NOTABLE_WAIT_SECONDS:
        return "none: SQL Server was not waiting on anything, so the time went outside it (the client)"
    return f"{top['wait_type']} {top['seconds']:,.0f} s"


def tables(folder: Path = RESULTS) -> dict[str, str]:
    before, after = load(BEFORE, folder), load(AFTER, folder)
    return {
        "targets": table_targets(before, after),
        "laptop": table_laptop(after),
        "phases": table_phases(before, after),
        "daily": table_daily(before, after),
        "steps": table_steps(folder),
        "stalls": table_stalls(folder),
    }


BLOCK = re.compile(r"(<!-- generated:(\w+) -->\n)(.*?)(<!-- /generated:\2 -->)", re.S)


def render(text: str, generated: dict[str, str]) -> str:
    """The report with every generated block replaced; an unknown or missing block is an error."""
    found = set()

    def replace(m: re.Match) -> str:
        name = m.group(2)
        if name not in generated:
            raise KeyError(f"the report has a block {name!r} that this script does not generate")
        found.add(name)
        return f"{m.group(1)}{generated[name]}\n{m.group(4)}"

    out = BLOCK.sub(replace, text)
    missing = set(generated) - found
    if missing:
        raise KeyError(f"the report has no block for: {', '.join(sorted(missing))}")
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="only check that the report is up to date")
    args = p.parse_args(argv)
    text = REPORT.read_text(encoding="utf-8")
    new = render(text, tables())
    if args.check:
        if new != text:
            print(
                "Docs/performance_report.md is out of date: run python scripts\\perf_report.py",
                file=sys.stderr,
            )
            return 1
        print("Docs/performance_report.md matches Docs/performance/*.json")
        return 0
    REPORT.write_text(new, encoding="utf-8", newline="\n")
    print(
        "Docs/performance_report.md updated"
        if new != text
        else "Docs/performance_report.md already up to date"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
