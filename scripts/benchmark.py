"""Time the pipeline on the large dataset (requirement 6.1): history load, daily run, monthly sales query.

    python scripts\\benchmark.py --label baseline
    python scripts\\benchmark.py --label baseline --sales-lines 500000 --seed 42 --repeat 3 --query-runs 10

One repetition = a FRESH database built from sql\\ (dropped and created again, so every repetition starts
from the same state), a fresh copy of the generated Landing folder, then one pipeline run per business
date, oldest first, exactly as the daily job runs them: Day 0 is the history load, the 7 later dates are
the daily runs. After the last day the monthly sales query (the one in sql\\README.md) runs once to warm
the cache and then --query-runs times; the brief asks for a warm-cache time.

The benchmark owns its database (default RetailDW_Perf, or PERF_SQL_DATABASE): it refuses the names of
SQL_DATABASE and TEST_SQL_DATABASE, because it drops the database it uses. It is dropped again at the end
unless --keep-database (to look at plans afterwards).

Results: <out>\\<label>.json (every number, plus the laptop's CPU, memory and disk, and SQL Server's
version and memory cap) and <out>\\<label>.md (the tables for the performance report). Times are wall
clock around each pipeline run, measured here; the per-phase split comes from audit.step_log.
Alert e-mails are switched off (ALERT_TO empty) so a missing mail server does not add to the times.

Exit code: 0 when every run succeeded (targets missed are reported, not an error), 1 when a run failed,
2 for a wrong argument.
"""

from __future__ import annotations

import argparse
import dataclasses
import fnmatch
import json
import logging
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GENERATOR = REPO / "scripts" / "generate_large_dataset.py"
BUILD = REPO / "scripts" / "build_database.ps1"

# The brief's targets (6.1), in seconds.
TARGETS = {"history_load": 600.0, "daily_run": 120.0, "monthly_query": 2.0}

# The monthly sales query of requirement 6.1 / 7.2: net sales by month, region and store, all years.
# Same text as in sql/README.md (a unit test keeps them equal).
MONTHLY_QUERY = """
SELECT year_month, region, store_code, store_name, order_count, net_sales, average_order_value
FROM gold.vw_monthly_sales
ORDER BY year_month, region, store_code;""".strip()

PHASES = ("discover", "bronze", "silver", "gold", "check")


class BenchmarkError(RuntimeError):
    """A run failed or the database could not be prepared."""


def check_database_name(name: str, settings) -> str:
    """The benchmark drops this database: never the real or the test database, only a plain name."""
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,99}", name):
        raise ValueError(f"database name must be letters, digits and _ only, got {name!r}")
    taken = {
        settings.sql_database.lower(): "SQL_DATABASE",
        settings.test_sql_database.lower(): "TEST_SQL_DATABASE",
    }
    if name.lower() in taken:
        raise ValueError(
            f"the benchmark drops its database: {name} is {taken[name.lower()]}, use another name"
        )
    return name


def phase_of(step_name: str) -> str:
    """audit.step_log step names start with their layer: 'bronze', 'silver pos_sales', 'gold fact_sales'."""
    first = step_name.split()[0] if step_name.strip() else ""
    return first if first in PHASES else "other"


# --- preparing ---------------------------------------------------------------------------------------


def generate(out: Path, sales_lines: int, seed: int) -> float:
    t = time.perf_counter()
    subprocess.run(
        [
            sys.executable,
            str(GENERATOR),
            "--out",
            str(out),
            "--sales-lines",
            str(sales_lines),
            "--seed",
            str(seed),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    return time.perf_counter() - t


def fresh_database(settings, name: str) -> float:
    """Drop the benchmark database if it exists and build it again from sql\\ (build_database.ps1)."""
    drop_database(settings, name)
    t = time.perf_counter()
    done = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(BUILD),
         "-Server", settings.sql_server, "-Database", name],
        capture_output=True,
        text=True,
    )  # fmt: skip
    if done.returncode != 0:
        raise BenchmarkError(f"building {name} failed:\n{done.stdout[-2000:]}\n{done.stderr[-2000:]}")
    return time.perf_counter() - t


def drop_database(settings, name: str) -> None:
    import pyodbc

    from brightmart.db import connection_string

    conn = pyodbc.connect(connection_string(settings, "master"), autocommit=True)
    try:
        conn.execute(
            f"IF DB_ID(N'{name}') IS NOT NULL BEGIN "
            f"ALTER DATABASE [{name}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE [{name}]; END"
        )
    finally:
        conn.close()


def fresh_data_root(dataset: Path, root: Path) -> Path:
    if root.exists():
        shutil.rmtree(root)
    shutil.copytree(dataset / "Landing", root / "Landing")
    (root / "Archive").mkdir()
    (root / "Rejected").mkdir()
    return root


# --- measuring ---------------------------------------------------------------------------------------


def run_days(settings, after_first=None) -> list[dict]:
    """One pipeline run per Landing date, oldest first; wall-clock seconds and run_id of each.

    after_first() is called right after the first run (the history load), before the daily runs.
    """
    from brightmart import pipeline

    days = []
    for as_of in pipeline.pending_dates(settings):
        t = time.perf_counter()
        code, results = pipeline.run(settings, as_of)
        seconds = time.perf_counter() - t
        if code != 0:
            message = results[-1].message if results else "no run (lock refused?)"
            raise BenchmarkError(f"the run of {as_of} failed (exit {code}): {message}")
        days.append({"as_of": as_of.isoformat(), "run_id": results[-1].run_id, "seconds": round(seconds, 2)})
        if after_first is not None and len(days) == 1:
            after_first()
    return days


# Waits SQL Server always has, busy or not: left out of the history load's top waits.
IDLE_WAITS = (
    "SLEEP_%", "%_SLEEP", "%_QUEUE", "BROKER_%", "XE_%", "SQLTRACE_%", "HADR_%", "QDS_%", "FT_%",
    "CLR_%", "DISPATCHER_QUEUE_SEMAPHORE", "REQUEST_FOR_DEADLOCK_SEARCH", "DIRTY_PAGE_POLL", "WAITFOR",
    "ONDEMAND_TASK_QUEUE", "SOS_WORK_DISPATCHER", "PVS_PREALLOCATE", "PWAIT_%", "VDI_CLIENT_OTHER",
    "SERVER_IDLE_CHECK", "PARALLEL_REDO_%", "WAIT_XTP_%", "PREEMPTIVE_XE_%", "SESSION_WAIT_STATS_CHILDREN",
)  # fmt: skip


def server_snapshot(conn) -> dict:
    """SQL Server's memory and cumulative waits now (needs VIEW SERVER STATE; an 'error' entry if refused)."""
    try:
        mem = conn.execute(
            "SELECT i.committed_kb / 1024, i.committed_target_kb / 1024, "
            "m.available_physical_memory_kb / 1024 "
            "FROM sys.dm_os_sys_info AS i CROSS JOIN sys.dm_os_sys_memory AS m"
        ).fetchone()
        waits = conn.execute(
            "SELECT wait_type, wait_time_ms FROM sys.dm_os_wait_stats WHERE wait_time_ms > 0"
        ).fetchall()
    except Exception as e:  # noqa: BLE001 - a missing permission must not stop the benchmark
        return {"error": f"{type(e).__name__}: {e}"}
    return {
        "sql_committed_mb": mem[0],
        "sql_target_mb": mem[1],
        "os_available_mb": mem[2],
        "waits": {w: ms for w, ms in waits},
    }


def process_memory() -> dict:
    """This Python process's page faults and memory (Windows), {} elsewhere or if the call fails.

    The pipeline runs in this process, so a history load that pages shows here (Task 44: a stalled load
    with no SQL Server waits at all was the client side).
    """
    if sys.platform != "win32":
        return {}
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (name, ctypes.c_size_t)
            for name in (
                "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage",
            )
        ]  # fmt: skip

    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.K32GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(Counters),
            wintypes.DWORD,
        ]
        c = Counters()
        c.cb = ctypes.sizeof(c)
        if not kernel32.K32GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(c), c.cb):
            return {}
    except (AttributeError, OSError):
        return {}
    return {
        "page_faults": c.PageFaultCount,
        "working_set_mb": round(c.WorkingSetSize / 2**20),
        "peak_working_set_mb": round(c.PeakWorkingSetSize / 2**20),
    }


def _idle(wait_type: str) -> bool:
    return any(fnmatch.fnmatchcase(wait_type, p.replace("%", "*")) for p in IDLE_WAITS)


def python_load(before: dict, after: dict) -> dict:
    """Page faults of this process during the history load, and its peak memory so far."""
    if "page_faults" not in before or "page_faults" not in after:
        return {}
    return {
        "page_faults": after["page_faults"] - before["page_faults"],
        "peak_working_set_mb": after["peak_working_set_mb"],
    }


def top_waits(before: dict, after: dict, top: int = 5) -> list[dict]:
    """The waits that grew most between two snapshots, idle waits left out: where the time went."""
    if "waits" not in before or "waits" not in after:
        return []
    grown = {
        w: ms - before["waits"].get(w, 0)
        for w, ms in after["waits"].items()
        if not _idle(w) and ms - before["waits"].get(w, 0) > 0
    }
    ranked = sorted(grown.items(), key=lambda x: -x[1])[:top]
    return [{"wait_type": w, "seconds": round(ms / 1000, 1)} for w, ms in ranked]


def phase_seconds(conn, run_id: int) -> dict[str, float]:
    rows = conn.execute(
        "SELECT step_name, DATEDIFF_BIG(MILLISECOND, started_at, finished_at) "
        "FROM audit.step_log WHERE run_id = ?",
        run_id,
    ).fetchall()
    out = dict.fromkeys(PHASES, 0.0)
    for name, ms in rows:
        out[phase_of(name)] = out.get(phase_of(name), 0.0) + (ms or 0) / 1000
    return {k: round(v, 2) for k, v in out.items()}


def slowest_steps(conn, run_id: int, top: int = 5) -> list[dict]:
    rows = conn.execute(
        f"SELECT TOP ({top}) step_name, source_name, rows_affected, "
        "DATEDIFF_BIG(MILLISECOND, started_at, finished_at) AS ms "
        "FROM audit.step_log WHERE run_id = ? ORDER BY ms DESC",
        run_id,
    ).fetchall()
    return [
        {"step": r[0], "source": r[1], "rows": r[2], "seconds": round((r[3] or 0) / 1000, 2)} for r in rows
    ]


def time_query(conn, sql: str, runs: int) -> dict:
    """Run once to warm the cache, then `runs` times; every run fetches all rows (what a client waits for)."""

    def once() -> tuple[float, int]:
        t = time.perf_counter()
        rows = conn.execute(sql).fetchall()
        return time.perf_counter() - t, len(rows)

    warmup, rows = once()
    times = [once()[0] for _ in range(runs)]
    return {
        "rows": rows,
        "warmup_seconds": round(warmup, 3),
        "runs_seconds": [round(x, 3) for x in times],
        "median_seconds": round(statistics.median(times), 3),
        "max_seconds": round(max(times), 3),
    }


def warehouse_totals(conn) -> dict:
    r = conn.execute(
        "SELECT (SELECT COUNT_BIG(*) FROM gold.fact_sales), (SELECT SUM(net_sales) FROM gold.fact_sales), "
        "(SELECT COUNT_BIG(*) FROM gold.fact_returns), (SELECT COUNT(*) FROM gold.dim_store), "
        "(SELECT COUNT(DISTINCT year_month) FROM gold.vw_monthly_sales), "
        "(SELECT COUNT_BIG(*) FROM silver.sales_line), (SELECT SUM(net_sales) FROM silver.sales_line), "
        "(SELECT SUM(CAST(size AS bigint)) * 8 / 1024 FROM sys.database_files)"
    ).fetchone()
    return {
        "fact_sales_rows": r[0],
        "fact_sales_net_sales": str(r[1]),
        "fact_returns_rows": r[2],
        "stores": r[3],
        "months": r[4],
        "silver_sales_lines": r[5],
        "silver_net_sales": str(r[6]),
        "database_size_mb": r[7],
    }


def repetition(settings, dataset: Path, work: Path, database: str, query_runs: int) -> dict:
    from brightmart.db import connect

    build_seconds = fresh_database(settings, database)
    run_settings = dataclasses.replace(
        settings, sql_database=database, data_root=fresh_data_root(dataset, work / "data"), alert_to=""
    )
    server = connect(settings, "master")
    server.autocommit = True
    try:
        before, after = server_snapshot(server), {}
        python_before, python_after = process_memory(), {}

        def history_done() -> None:
            after.update(server_snapshot(server))
            python_after.update(process_memory())

        days = run_days(run_settings, after_first=history_done)
    finally:
        server.close()
    conn = connect(run_settings)
    try:
        for day in days:
            day["phases"] = phase_seconds(conn, day["run_id"])
            day["slowest_steps"] = slowest_steps(conn, day["run_id"], top=3)
        return {
            "build_seconds": round(build_seconds, 1),
            "history_load_seconds": days[0]["seconds"],
            "daily_run_seconds": [d["seconds"] for d in days[1:]],
            "days": days,
            "history_slowest_steps": slowest_steps(conn, days[0]["run_id"]),
            "history_top_waits": top_waits(before, after),
            "memory_at_start": {k: v for k, v in before.items() if k != "waits"},
            "python_history_load": python_load(python_before, python_after),
            "monthly_query": time_query(conn, MONTHLY_QUERY, query_runs),
            "totals": warehouse_totals(conn),
        }
    finally:
        conn.close()


# --- the laptop ---------------------------------------------------------------------------------------

_MACHINE_PS = (
    "$c = Get-CimInstance Win32_Processor"
    " | Select-Object -First 1 Name, NumberOfCores, NumberOfLogicalProcessors;"
    "$m = (Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory;"
    "$d = Get-PhysicalDisk | Select-Object FriendlyName, MediaType, BusType, Size;"
    "$o = (Get-CimInstance Win32_OperatingSystem).Caption;"
    "@{cpu=$c; memory_bytes=$m; disks=@($d); os=$o} | ConvertTo-Json -Depth 4 -Compress"
)


def machine_info() -> dict:
    """CPU, memory, disks and OS of this laptop (Windows CIM); an 'error' entry instead if that fails."""
    info: dict = {"python": platform.python_version(), "machine": platform.machine()}
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-Command", _MACHINE_PS], capture_output=True, text=True, timeout=60
        )
        raw = json.loads(done.stdout)
        cpu = raw.get("cpu") or {}
        info["cpu"] = (cpu.get("Name") or "").strip()
        info["cores"] = cpu.get("NumberOfCores")
        info["logical_processors"] = cpu.get("NumberOfLogicalProcessors")
        info["memory_gb"] = round((raw.get("memory_bytes") or 0) / 1024**3, 1)
        info["os"] = raw.get("os")
        info["disks"] = [
            {
                "name": d.get("FriendlyName"),
                "media": d.get("MediaType"),
                "bus": d.get("BusType"),
                "size_gb": round((d.get("Size") or 0) / 1000**3),
            }
            for d in raw.get("disks") or []
        ]
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        info["error"] = f"{type(e).__name__}: {e}"
    return info


def sql_server_info(settings) -> dict:
    from brightmart.db import connect

    conn = connect(settings, "master")
    try:
        r = conn.execute(
            "SELECT CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(50)), "
            "CAST(SERVERPROPERTY('Edition') AS nvarchar(100)), i.cpu_count, i.physical_memory_kb / 1024, "
            "(SELECT CAST(value_in_use AS int) FROM sys.configurations "
            " WHERE name = 'max server memory (MB)'), "
            "(SELECT CAST(value_in_use AS int) FROM sys.configurations "
            " WHERE name = 'max degree of parallelism') "
            "FROM sys.dm_os_sys_info AS i"
        ).fetchone()
    finally:
        conn.close()
    return {
        "version": r[0],
        "edition": r[1],
        "cpu_count": r[2],
        "server_memory_mb": r[3],
        "max_server_memory_mb": r[4],
        "maxdop": r[5],
    }


# --- reporting ----------------------------------------------------------------------------------------


def summarize(reps: list[dict]) -> dict:
    """Median and worst over the repetitions, and whether the WORST time meets the brief's target."""
    history = [r["history_load_seconds"] for r in reps]
    daily = [max(r["daily_run_seconds"]) for r in reps]
    query = [t for r in reps for t in r["monthly_query"]["runs_seconds"]]
    measures = {"history_load": history, "daily_run": daily, "monthly_query": query}
    return {
        name: {
            "median_seconds": round(statistics.median(values), 3),
            "worst_seconds": round(max(values), 3),
            "target_seconds": TARGETS[name],
            "meets_target": max(values) < TARGETS[name],
        }
        for name, values in measures.items()
    }


def _seconds(x: float) -> str:
    return f"{x:,.2f} s" if x < 10 else f"{x:,.1f} s"


def markdown(result: dict) -> str:
    s, m, q = result["summary"], result["machine"], result["sql_server"]
    labels = {
        "history_load": "History load (Day 0 run)",
        "daily_run": "Daily run (slowest of the 7)",
        "monthly_query": "Monthly sales query (warm)",
    }
    lines = [
        f"# Benchmark: {result['label']}",
        "",
        f"{result['started_at'][:16].replace('T', ' ')}, {result['sales_lines']:,} sales lines (seed "
        f"{result['seed']}), {len(result['repetitions'])} repetition(s), commit `{result['commit']}`.",
        "",
        "| Measure | Median | Worst | Target | Met |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for name, label in labels.items():
        v = s[name]
        lines.append(
            f"| {label} | {_seconds(v['median_seconds'])} | {_seconds(v['worst_seconds'])} | "
            f"< {_seconds(v['target_seconds'])} | {'yes' if v['meets_target'] else 'NO'} |"
        )
    lines += ["", "Per repetition (seconds; phases of the history load from audit.step_log):", ""]
    lines += [
        "| # | History load | bronze | silver | gold | check | Daily runs | Query median |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |",
    ]
    for i, r in enumerate(result["repetitions"], 1):
        p = r["days"][0]["phases"]
        daily = ", ".join(f"{x:.1f}" for x in r["daily_run_seconds"])
        lines.append(
            f"| {i} | {r['history_load_seconds']:.1f} | {p['bronze']:.1f} | {p['silver']:.1f} | "
            f"{p['gold']:.1f} | {p['check']:.1f} | {daily} | {r['monthly_query']['median_seconds']:.3f} |"
        )
    if any(r.get("history_top_waits") for r in result["repetitions"]):
        lines += [
            "",
            "What SQL Server waited on during the history load (wait statistics, idle waits left out; "
            "parallel threads each count their own wait, so CX* waits can be longer than the run), "
            "its memory when the repetition started, and the page faults of the Python process that ran "
            "the pipeline during the history load:",
            "",
            "| # | SQL Server memory | Free OS memory | Python page faults | Top waits (seconds) |",
            "| ---: | ---: | ---: | ---: | --- |",
        ]
        for i, r in enumerate(result["repetitions"], 1):
            mem = r.get("memory_at_start", {})
            waits = ", ".join(f"{w['wait_type']} {w['seconds']:,.1f}" for w in r.get("history_top_waits", []))
            faults = r.get("python_history_load", {}).get("page_faults")
            lines.append(
                f"| {i} | {mem.get('sql_committed_mb', '?'):,} MB | {mem.get('os_available_mb', '?'):,} MB "
                f"| {'' if faults is None else f'{faults:,}'} | {waits} |"
            )
    last = result["repetitions"][-1]
    lines += ["", "Every run of the last repetition (seconds):", ""]
    lines += [
        "| Business date | Run | bronze | silver | gold | check | Slowest step |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for day in last["days"]:
        p, top = day["phases"], day["slowest_steps"][0] if day["slowest_steps"] else None
        slowest = f"{top['step']} {top['seconds']:.1f}" if top else ""
        lines.append(
            f"| {day['as_of']} | {day['seconds']:.1f} | {p['bronze']:.1f} | {p['silver']:.1f} | "
            f"{p['gold']:.1f} | {p['check']:.1f} | {slowest} |"
        )
    lines += ["", "Slowest steps of the history load (last repetition):", ""]
    lines += ["| Step | Rows | Seconds |", "| --- | ---: | ---: |"]
    for step in last["history_slowest_steps"]:
        name = step["step"] + (f" ({step['source']})" if step["source"] and step["step"] == "bronze" else "")
        lines.append(f"| {name} | {step['rows'] or 0:,} | {step['seconds']:.1f} |")
    t = last["totals"]
    lines += [
        "",
        f"Warehouse after the run: {t['fact_sales_rows']:,} sales lines, net {t['fact_sales_net_sales']} "
        f"(silver {t['silver_net_sales']}), {t['fact_returns_rows']:,} returns, {t['stores']} stores, "
        f"{t['months']} months in the monthly query ({last['monthly_query']['rows']:,} rows), database "
        f"{t['database_size_mb']:,} MB.",
        "",
        "Laptop:",
        "",
        f"- CPU: {m.get('cpu', '?')} ({m.get('cores', '?')} cores, "
        f"{m.get('logical_processors', '?')} logical)",
        f"- Memory: {m.get('memory_gb', '?')} GB; "
        f"SQL Server max server memory {q['max_server_memory_mb']:,} MB",
    ]
    for d in m.get("disks", []):
        lines.append(f"- Disk: {d['name']} ({d['media']}, {d['bus']}, {d['size_gb']} GB)")
    lines += [
        f"- OS: {m.get('os', '?')}; SQL Server {q['version']} {q['edition']}, MAXDOP {q['maxdop']}; "
        f"Python {m['python']}",
        "",
    ]
    return "\n".join(lines)


def git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True, text=True
        )
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=REPO, capture_output=True, text=True)
        return out.stdout.strip() + ("+changes" if dirty.stdout.strip() else "")
    except OSError:
        return "unknown"


# --- main ---------------------------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--label", required=True, help="name of the result files, e.g. baseline or tuned")
    p.add_argument("--sales-lines", type=int, default=500_000)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--repeat", type=int, default=3, help="fresh database + full replay, this many times")
    p.add_argument(
        "--query-runs", type=int, default=10, help="timed runs of the monthly query (after one warm-up)"
    )
    p.add_argument("--database", help="default: PERF_SQL_DATABASE (.env), else RetailDW_Perf")
    p.add_argument("--out", type=Path, default=REPO / "perf_output")
    p.add_argument("--work", type=Path, help="folder for the generated data (default: a temp folder)")
    p.add_argument(
        "--keep-database", action="store_true", help="leave the database after the last repetition"
    )
    args = p.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", args.label):
        p.error("--label: letters, digits, '.', '_' and '-' only")
    if args.repeat < 1 or args.query_runs < 1:
        p.error("--repeat and --query-runs must be at least 1")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    sys.path.insert(0, str(REPO / "src"))
    from brightmart.config import load_settings

    settings = load_settings()  # loads .env, so PERF_SQL_DATABASE can come from there
    args.database = args.database or os.getenv("PERF_SQL_DATABASE", "").strip() or "RetailDW_Perf"
    try:
        check_database_name(args.database, settings)
    except ValueError as e:
        print(f"benchmark: {e}", file=sys.stderr)
        return 2
    logging.basicConfig(level="WARNING", format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    work = args.work or Path(tempfile.mkdtemp(prefix="brightmart-bench-"))
    dataset = work / "dataset"
    result = {
        "label": args.label,
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "commit": git_commit(),
        "sales_lines": args.sales_lines,
        "seed": args.seed,
        "database": args.database,
        "machine": machine_info(),
        "sql_server": sql_server_info(settings),
        "repetitions": [],
    }
    try:
        if not (dataset / "Landing").exists():
            print(f"Generating {args.sales_lines:,} sales lines (seed {args.seed}) ...", flush=True)
            result["generate_seconds"] = round(generate(dataset, args.sales_lines, args.seed), 1)
        for i in range(1, args.repeat + 1):
            print(f"Repetition {i}/{args.repeat}: fresh {args.database}, replay of every day ...", flush=True)
            rep = repetition(settings, dataset, work, args.database, args.query_runs)
            result["repetitions"].append(rep)
            print(
                f"  history {rep['history_load_seconds']:.1f} s, "
                f"slowest daily {max(rep['daily_run_seconds']):.1f} s,"
                f" query {rep['monthly_query']['median_seconds']:.3f} s",
                flush=True,
            )
    except BenchmarkError as e:
        print(f"benchmark: {e}", file=sys.stderr)
        return 1
    finally:
        if not args.keep_database:
            drop_database(settings, args.database)
        if args.work is None:
            shutil.rmtree(work, ignore_errors=True)
    result["finished_at"] = datetime.now().isoformat(timespec="seconds")
    result["summary"] = summarize(result["repetitions"])
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"{args.label}.json").write_text(
        json.dumps(result, indent=2, default=str) + "\n", encoding="utf-8", newline="\n"
    )
    text = markdown(result)
    (args.out / f"{args.label}.md").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
