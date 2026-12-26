# 0040. Tuning at 0.5M rows: parallel rule check, set-based bronze insert, less client memory; no columnstore

- Status: Proposed
- Date: 2026-12-26

## Context

Requirement 6.2: "Show the effect of tuning. A short report compares timings before and after the changes
you made." The baseline (Task 43, ADR 0039, `Docs/performance/baseline.md`) already met every 6.1 target:
history load 77.7 s median (target 600 s), slowest daily run 1.9 s (120 s), monthly sales query 0.15 s
warm (2 s). But one repetition out of six had stalled at 384 s, and nobody knew why.

So the aim was not "meet the targets" but: find where the time really goes, remove the biggest costs, find
the cause of the stalls, and keep only what the benchmark proves. Each change was measured on its own with
`scripts\benchmark.py` (3 fresh-database repetitions of the 0.5M dataset, seed 42), the final state with 5.

Where the time went, from Query Store on a kept benchmark database (history load):

| Statement | Time | Why |
| --- | ---: | --- |
| `INSERT #found ... FROM silver.fn_reject_pos_sales(@file_id)` (row rules, `usp_log_row_rules`) | 26-31 s | **serial plan**: 500,064 rows x 18 rules on one thread; the same SELECT ad hoc ran in 4.4 s |
| bronze `INSERT bronze.pos_sales VALUES (?, ...)` via pyodbc `fast_executemany` | 16-21 s | the server executes the parameter array **row by row** (Query Store: 504,929 executions); batch size 5k/20k/100k and the `nvarchar(max)` column made no difference |
| silver `sales_line` outcome UPDATE / INSERT, gold `fact_sales` INSERT | 12 / 12 / 9 s | parallel, set-based already |

## Options considered and measured

Medians of 3 repetitions (history load phases from `audit.step_log`); files in `Docs/performance/`.

| Change | History load median / worst | bronze | silver | gold | Slowest daily | Monthly query |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline (Task 43) | 77.7 / 81.7 s | 23.8 | 43.9 | 8.9 | 1.93 s | 0.15 s |
| 1. `WITH (TABLOCK)` on the rule findings insert | 102.9 / 1,946.8 s (bronze stalls in 2 of 3, see below; silver is the change) | 66.5 | **29.6** | 10.2 | 2.54 s | 0.18 s |
| 2. + bronze insert through `OPENJSON` | **52.1** / 63.3 s | **15.5** | 25.0 | 10.4 | 2.45 s | 0.19 s |
| 3. + SIMPLE recovery, files sized 1 GB, 256 MB growth | 59.0 / 181.0 s | 17.5 | 29.5 | 9.0 | 2.19 s | 0.16 s |
| 4. + clustered columnstore on `gold.fact_sales` (**rejected**) | 56.2 / 61.0 s | 15.9 | 25.5 | **13.4** | **2.98 s** | 0.14 s |
| 5. + one string per distinct value in the CSV reader (final, 5 repetitions) | **57.8** / 209.4 s | 15.8 | 29.0 | 9.8 | 2.54 s | 0.19 s |

1. **Rule check.** `OPTION (RECOMPILE)` and `MAXDOP 1` stayed at 25-26 s; `WITH (TABLOCK)` on `#found` and
   the `ENABLE_PARALLEL_PLAN_PREFERENCE` hint both gave 5 s. TABLOCK chosen: a plain table hint on a
   session-private temp table, no undocumented-looking hint. Cost: a parallel plan for the small daily files
   too, a few hundredths of a second per table (daily run about +0.3 s, partly noise).
2. **Bronze insert.** Tried first: `fast_executemany` with other batch sizes (17-22 s, no gain), binding
   `extra_columns` as `nvarchar(4000)` (no gain). Not available: BCP / `bulk copy` (no extra tools on the
   laptop, and it would bypass the one-transaction design of ADR 0003). Chosen: each batch of 20,000 rows is
   ONE statement, `INSERT ... SELECT FROM OPENJSON(@batch) WITH (...)`, the rows as a JSON array of arrays
   (Python builds it in 1.3 s): 9.4 s instead of 16.8 s for the history file, identical rows (count,
   checksum, values). Lengths are still checked before (`_check_lengths`), so OPENJSON never cuts a value.
   Same transaction, same batches, same FAILED handling.
3. **Database files.** No measurable speed-up (within the noise of 2), but it removed the log-file zeroing
   wait seen in step 2 (`PREEMPTIVE_OS_WRITEFILEGATHER` 10 s) and settles the old TODO in
   `000_create_database.sql`: the warehouse is rebuilt from archived files, never restored to a point in time,
   so SIMPLE recovery; 1 GB data and log, 256 MB growth steps. Kept for that reason, not for speed.
4. **Columnstore.** By hand on a full database: monthly query 0.25 s rowstore, 0.14 s with a nonclustered
   columnstore, 0.14 s clustered columnstore (table 39 MB). What is left of the query is
   `COUNT(DISTINCT order_id)` per month and store (serial, 134 ms CPU), not reading the table. In the
   benchmark the clustered columnstore made the history fact load 3.5 s slower and every daily fact load
   0.5 s slower (new rows go through the delta store), to save 0.02 s on a query already 14x under its
   target. **Rejected**: the fact stays a rowstore clustered on `date_key`; worth measuring again at tens of
   millions of rows.
5. **Client memory** (the stalls, below): reading the history file kept 5 million separate `str` objects;
   sharing one object per distinct value (`seen.setdefault(v, v)`) made the read 331 MB -> 152 MB (peak
   working set 440 -> 261 MB) for +0.3 s. Values are unchanged (strings are immutable).

Not changed: the server's MAXDOP (12; the CX* waits are large but they add up over threads and the plans
that matter are parallel on purpose), and anything at server level (below).

## The stalls

Five of the 28 recorded repetitions took 3-30x longer. Until change 5 it was always the bronze step of the history load, always
on a laptop with 0.7-1.3 GB free memory while SQL Server (cap 3,072 MB, holding 0.5-1.7 GB at the start
because Windows takes idle memory back) grows during the load:

- step 1, 1,894 s: SQL Server waited 1,852 s on `ASYNC_NETWORK_IO`, i.e. on the Python client, which with
  `fast_executemany` must take one answer per row;
- step 3, 142 s: SQL Server waited 111 s on `MEMORY_ALLOCATION_EXT` (getting memory from Windows);
- final run 1, 1,680 s: no SQL Server wait at all, so the time was in the Python process itself.

The common cause is memory pressure on a 7.8 GB laptop; the Python process held about 500 MB for the
history file. Changes 2 and 5 make the client part smaller and less chatty (25 statements instead of 500,064
row answers; 180 MB less), and the benchmark now records the Python process's page faults during the
history load, so a future stall shows which side paged. After change 5 (final run, 5 repetitions) bronze
never stalled (13-22 s) and the Python process's peak working set fell from about 505 MB to 338 MB, with the
same page faults in every repetition (about 235,000, soft faults). One repetition was still slow, in silver
this time: 185 s with `WRITELOG` 173 s, the laptop's disk slow to flush the log. That one is the laptop's
disk, not the pipeline, and the worst run (209 s) is still a third of the 10-minute target.

## Decision

Keep 1, 2, 3 and 5; reject 4. Server-level memory settings (`min server memory`, Lock Pages in Memory)
would stop Windows taking SQL Server's memory back, but they are the laptop owner's decision (they reserve
memory from every other program); they are recorded as a recommendation, not made.

## Consequences

- History load 77.7 s -> 57.8 s median (-26%), bronze 23.8 -> 15.8 s, silver 43.9 -> 29.0 s; the stalls
  moved out of the pipeline's own code. Daily runs (1.9 -> 2.5 s) and the query (0.15 -> 0.19 s) did not get
  faster: they were never the problem, and both are far under target (the daily run's +0.6 s is TABLOCK's
  parallel plans on tiny files plus noise; gold and the checks, unchanged, were also +0.1 s).
- Bronze no longer uses `fast_executemany`: `bronze_loader._bulk_insert` builds `INSERT ... OPENJSON`;
  the unit fakes count OPENJSON batches.
- `000_create_database.sql` changes RetailDW and RetailDW_Test to SIMPLE recovery and grows their files to
  1 GB on the next build.
- The performance report (Task 45) compares `baseline.json` with `tuned.json`; the step files show each
  change on its own.
