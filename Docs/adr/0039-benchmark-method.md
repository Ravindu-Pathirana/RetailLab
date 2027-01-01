# 0039. The benchmark replays the large dataset on a fresh database, three times, and judges the worst run

- Status: Accepted
- Date: 2026-12-26

## Context

Requirement 6.1: "Loading the large history takes under 10 minutes; a daily run under 2 minutes; the
monthly sales query under 2 seconds. The monthly sales query returns net sales by month, region and store
for all three years, timed on a warm cache. Record the laptop's CPU, memory, and disk in the performance
report." 6.2 then asks for "a short report [that] compares timings before and after the changes you made".
So the baseline must be measured in a way that can be repeated, identically, after each tuning change.

What makes that hard on this laptop:

- Times vary a lot from one run to the next. Task 42 saw the 0.5M bronze load take 156 s once and 31 s the
  next time, and earlier tasks saw 100-160 s stalls after a fresh replay. One run proves little.
- The laptop has 7.8 GB of memory and SQL Server is capped at 3,072 MB. Windows takes memory back from
  SQL Server when it is idle, so the state of the server before a run is not always the same.
- The test database is shared with the e2e tests and must be left empty; the real `RetailDW` must never
  be touched by an experiment.

## Options considered

1. **Time `run-all` by hand once and write the numbers down.** Simple. But it is not repeatable (what was in
   the database, which cache was warm?), one run hides the variance, and "after" can never be compared fairly
   with "before".
2. **Time inside `RetailDW_Test`, cleaning up between runs.** No new database. But deleting 0.5M rows leaves
   a different database each time (file sizes, statistics, IDENTITY values), and a failed cleanup breaks
   the e2e tests.
3. **A script that owns its own database: drop it, build it from `sql\`, replay the generated dataset day by
   day, repeat N times, report the median and the worst.** Every repetition starts from the same state, the
   pipeline runs exactly as the Agent job runs it, and the same command measures before and after.

## Decision

Option 3: `scripts\benchmark.py`.

- **What is timed.** The history load is the Day 0 run (stores, products, customers and the history file,
  through bronze, silver, gold and the checks). A daily run is each later date's run; the slowest of the 7
  counts. Both are wall-clock times around `pipeline.run(as_of)`, one call per business date, oldest first,
  as the daily job does it. The monthly sales query is the query in `sql\README.md` (the one the report must
  match, 7.2; a unit test keeps the texts equal), run once to warm the cache and then 10 times, fetching
  every row: what a client waits for.
- **Fresh database per repetition** (default `RetailDW_Perf`, setting `PERF_SQL_DATABASE`): dropped and built
  again with `build_database.ps1`, then dropped at the end. It refuses the names of `SQL_DATABASE` and
  `TEST_SQL_DATABASE`, and takes only letters, digits and `_` (the name goes into `DROP DATABASE`).
- **Three repetitions; the median describes, the worst judges.** A target is met only if every repetition
  meets it: the daily job does not get to retry until it is lucky.
- **Explain, not only measure.** Each repetition records the phases of every run from `audit.step_log`, the
  slowest steps, SQL Server's memory at the start and its top waits during the history load
  (`sys.dm_os_wait_stats` difference, idle waits left out). The laptop's CPU, cores, memory and disks come from
  Windows (CIM); SQL Server's version, memory cap and MAXDOP from the server.
- **Alerts off** (`ALERT_TO` empty) so a missing mail server does not add to the times; dataset 0.5M lines,
  seed 42, the same files every time (ADR 0038).

## Baseline (before tuning)

Two baseline benchmarks of the code as it is after Task 42, 0.5M lines, seed 42, three repetitions each
(files in `Docs/performance/`):

| Measure | Target | Run 1 (`baseline-first-run`) median / worst | Run 2 (`baseline`) median / worst |
| --- | ---: | ---: | ---: |
| History load (Day 0 run) | < 600 s | 76.2 s / **384.2 s** | 77.7 s / 81.7 s |
| Daily run (slowest of the 7) | < 120 s | 1.97 s / 2.34 s | 1.93 s / 2.00 s |
| Monthly sales query, warm | < 2 s | 0.15 s / 0.16 s | 0.15 s / 0.17 s |

Every target is met in all six repetitions. Where the time goes in a normal history load: silver
`pos_sales` 40-49 s (row rules + load of 500,064 rows), bronze `pos_sales` 22-24 s, gold `fact_sales` 7 s;
SQL Server's top waits are parallelism (CXPACKET). The worst repetition is the first of run 1: its bronze
load took 331 s instead of 22-24 s, and the same happened on the first small trial run (gold `dim_date` 61
s for 1,096 days, then 10 s per daily run, then never again). That run had no wait statistics yet; run 2
records them, and the SQL Server memory at the start (815-1,326 MB of a 3,072 MB cap, with 0.9-1.4 GB free
in Windows): SQL Server gives memory back when idle, so a first heavy load after a pause can wait for
memory. Task 44 must look at this stall (and time five repetitions, not three) as well as at the steady
76-82 s.

## Consequences

- Task 44 (tuning) changes one thing at a time and runs `benchmark.py --label <change>`; the performance
  report (Task 45) compares those JSON files with `baseline.json`.
- A repetition takes about 4 minutes at 0.5M lines (most of it the history load, plus about 30 s to build the
  database), so a full benchmark is about 12 minutes: fine for a tuning step, too slow for CI. CI runs the
  script's logic as unit tests, and the e2e suite runs it at 10,000 lines.
- The benchmark needs the rights to create and drop a database and to read server state (waits); without
  the second it still runs, without waits.

## Later changes

- [ADR 0040](0040-tuning-at-half-a-million-rows.md): The stall was studied and the load tuned. The results are in
  the performance report.
