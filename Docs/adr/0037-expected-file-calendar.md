# 0037. The expected-file calendar lives in the contracts and is copied to the database by every run

- Status: Proposed
- Date: 2026-12-25

## Context

Brief 5.3: "A failed run, a missing expected file or a low data-quality score sends an e-mail." Brief 7.4:
"A page shows last load time, failed runs, rejected rows by rule, late files and data-quality scores." The
source table of the brief says when each feed arrives:

- sales, returns and customers arrive daily;
- stores arrive on Day 0 and on day 3 (a new store and a rename);
- products arrive on Day 0 and again when something changed.

What existed before this task:

- Task 37 (ADR 0032) put `arrival: daily | on_change` in each contract, and the FILE_MISSING alert reads
  it. That calendar was only in Python.
- Task 68 (ADR 0030) added `gold.vw_file_arrival`, one row per file that **arrived**, with a due time
  "D+1 07:00" hard-coded in SQL. A file that never came had no row, so the report could not show it.
- The brief says "Configure, don't hardcode" (8.2).

Points to settle:

1. Where the calendar is defined.
2. How SQL (and so Power BI) gets the same calendar as the alert.
3. What "late" and "missing" mean per business date.
4. Whether the calendar can say more than daily or on change.

## Options considered

1. **A separate `config/expected_files.yaml`.** This is one more file to keep in step with the contracts,
   and a source could be in one file and not the other.
2. **A calendar table seeded by a SQL script.** SQL could use it directly, but there would be two
   definitions, the YAML for the alert and the SQL for the report, and they would drift apart.
3. **The contracts stay the definition, and the pipeline copies them to a table** at the start of every
   run.
4. **The alert reads the SQL view instead of the contracts.** This gives one definition in SQL. But the
   alert runs at 06:15 on D+1, before the due time of 07:00, when the view would still say "NOT_DUE".
   It would also make the alert depend on the report layer.

## Decision

- **The calendar is in each contract** (option 3):
  - `arrival`: `daily`, `weekly` (with `weekdays: [Mon, Thu]`) or `on_change`;
  - `due`: when a file of business date D must be loaded, written "D+N HH:MM" (today `D+1 07:00` for
    every source).
  - All of these are checked when the contract loads. A weekly source without weekdays, weekdays on
    a non-weekly source, a missing `due`, or another `due` form all stop the run before it writes
    anything ("The run could not start" with the reason, exit 1, RUN_NOT_STARTED mail).
- **Every run copies it into `audit.expected_file`** (`expected_files.sync`):
  - The copy runs under the run lock, after closing abandoned runs, in one transaction.
  - It uses MERGE, so an unchanged row keeps its `changed_at`. A removed contract's row is deleted.
  - The table is never edited by hand: the next run overwrites it.
- **The alert keeps reading the contracts.** `Contract.scheduled_on(date)` decides, now also for weekly
  sources. A unit test checks that the SQL view uses the same rules (ISO weekday, "until the first file
  is loaded", the due minutes).
- **`gold.vw_expected_file`** has one row per business date and source:
  - **Which rows.** A row is there when the calendar expected a file that day, or when the source sent
    one anyway (an `on_change` file after the first, `is_scheduled` 0). The dates run from the first
    landing date to the newest daily run's as-of date, using `gold.dim_date`.
  - **Which status.**
    - ON_TIME: a file was LOADED by `due_at`.
    - LATE: a file was LOADED after `due_at`.
    - NOT_LOADED: files came, but none loaded (rejected, failed, or only a re-sent copy).
    - MISSING: no file, and the due time has passed.
    - NOT_DUE: no file, and it is not due yet.
  - **How late.** `hours_late` runs until the file loaded, or until now when it is still MISSING.
- **An `on_change` source is expected until its first file is loaded**, the day it loads included, as in
  the alert.
- **`gold.vw_file_arrival` takes `due_at` from the calendar** instead of the hard-coded 31 hours.
- `gold.vw_pipeline_run.due_at` stays at D+1 07:00. It is the job's deadline from brief 5.1, not a file's.

## Consequences

- Changing when a feed arrives, or its deadline, is a change to one YAML file. The next run carries it
  into the alert and the report.
- The report's late-files page (7.4) can show missing files, not only late ones. A missing file that
  arrives later is loaded by the next run (catch-up), and its row turns from MISSING to LATE.
- Before the first run on a new database, `audit.expected_file` is empty and the view has no rows.
- A replay of old dates shows every file LATE, because that is when they were processed (as in ADR 0030).
- Real data: 2 Dec's returns file was removed, then `run-all` ran (35 s, every day SUCCEEDED).
  - The FILE_MISSING alert and the view agreed: one MISSING row, returns on 2026-12-02. The other 27
    rows were LATE: 5 on Day 0, 3 daily sources on each later day, and the products (29 Nov) and stores
    (30 Nov) files with `is_scheduled` 0.
  - The file was then delivered. The next `run-all` loaded it, the row turned LATE, and gold equalled a
    clean replay (3,277 returns / 73,810.68, 166,865 lines / 4,980,576.86).
- Tests:
  - `tests/unit/test_expected_files.py` covers parsing, refusals, the dates, the sync, and the SQL
    rules matching the Python ones.
  - `tests/unit/test_alerts.py` covers a weekly source that is missing only on its weekdays.
  - `tests/e2e/test_expected_files.py` covers the sync against SQL Server, every status of the view on
    rows with known times, and a real run.
