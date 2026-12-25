# 0036. A file whose name date is not its folder date is rejected

- Status: Proposed
- Date: 2026-12-25

## Context

Brief 1.5: "The seven daily drops can be replayed day by day, each run picking up only that day's files."

How a run finds its files:

- The folder decides the business date: `Landing\<source>\yyyy\mm\dd\` (ADR 0001, `paths.py`).
- `run --as-of D` looks only in D's folders, and each date is its own `audit.etl_run` row (ADR 0008).
- `run-all` and `--catch-up` run the dates oldest first (ADR 0031, 0035).

That already gives "each run picks up only that day's *folder*". A replay of the real dataset, one `run
--as-of` per date, confirmed it: every run logged exactly the files of its date, and the later dates'
files stayed in Landing (`tests/e2e/test_daily_replay.py`).

The gap is a file in the **wrong folder**. Every contract's file name carries a date
(`sales_20261128.csv`; a history file ends with the last day it covers,
`sales_history_20231129_20261127.csv`). Nothing compared that date with the folder.

Suppose `sales_20261129.csv` is dropped into the 28 Nov folder. The 28 Nov run would load 29 Nov's sales
as 28 Nov data:

- silver's "latest landing date wins" (ADR 0015) would date those rows a day early;
- gold's SCD2 `valid_from` would also be a day early (ADR 0021, 0022);
- the real 29 Nov run would then find a file whose hash is already LOADED, and skip it (ADR 0003).

So the day's own data would be skipped, and nothing would show that it was dated wrongly.

## Options considered

1. **Trust the folder** (as before). This is simple, but a misfiled drop loads under the wrong date.
2. **Trust the name**: move the file to its named date's folder, or load it under that date. The pipeline
   would then change Landing itself, or a file would be logged under a date that is not its folder. Both
   break "the folder is the business date" for Archive and Rejected, which keep the same sub-path
   (ADR 0006).
3. **Reject it at the name check**, with a reason. Someone puts it in the right folder, and the right
   day's run loads it.
4. **A date field per contract** (which part of the name is the date). This is more configuration for a
   rule that is the same for all five sources today.

## Decision

- Option 3. `validate.check_file_name` gains a second test:
  - The file's date is the **last** `yyyymmdd` in its name.
  - It must equal the folder date, or the file is REJECTED with failed check `name` and the reason
    "Wrong file name: the date in the name (20261129) is not the folder date (20261128)".
  - The file moves to Rejected with its note, like every other rejected file.
- A name with no 8-digit date is left to the contract pattern. Every pattern today has one.
- Re-sent files are not affected, because the hash is checked before the name (ADR 0003). A loaded file
  re-sent into any folder is still SKIPPED_DUPLICATE.
- A rejected file does not count as loaded. So when the stray copy is rejected, the same file in its
  right folder still loads.

## Consequences

- "Each run picks up only that day's files" now holds for the file *contents' date*, not only the folder.
  A misfiled file is a REJECTED row, a `.reason.txt` and a DQ score of 0 for that source that day (the DQ
  mail), and the run is not FAILED. Its real date's run loads its own copy.
- Reprocess (ADR 0034) checks the logged name against the logged landing date. These always agree for a
  file that was LOADED.
- If a source ever sends a name whose last date is not the business date (for example an extract date
  after the business date), its contract will need an explicit date field (option 4).
- Tests:
  - `tests/unit/test_validate_file.py` covers wrong-day names, history files and the dry-run output.
  - `tests/e2e/test_daily_replay.py` covers two things:
    - The whole dataset replayed one `run --as-of` per date. It checks each run's files and Landing
      after each run, check-counts per day, a pinned table of what each day changed in silver and gold,
      a second run of a date changing nothing, and the end state equal to `run-all`.
    - A stray Day 1 file in the Day 0 folder of the fixtures. It is rejected, and the warehouse is the
      same as without it.
