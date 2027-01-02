# BrightMart Retail Data Platform

[![CI](https://github.com/Ravindu-Pathirana/RetailLab/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Ravindu-Pathirana/RetailLab/actions/workflows/ci.yml)

Files dropped in a landing folder are validated, loaded once into SQL Server, cleaned through
bronze, silver and gold layers, and served to a Power BI report every morning by 07:00.

One command takes a day from Landing to the report's tables. Every row that is rejected is kept with the reason,
every run is reconciled and scored, and a SQL Server Agent job does it each morning at 06:15 and e-mails when
something is wrong. On the provided data (28 files, three years of sales) the whole load takes less than a minute.

```text
Landing folder ──► bronze (as delivered) ──► silver (typed, clean) ──► gold (star schema) ──► Power BI
      │                                                                                   ▲
      └──────────────────────────── audit (runs, files, steps, rejects, DQ) ───────────────┘
```

The full picture: [architecture](Docs/architecture.md) and [data model (ERD)](Docs/data_model.md).

**New here?** Read these three, in this order: [Setup on Windows](#setup-on-windows),
[First run](#first-run), [Design summary](#design-summary).

| Then, when you need it | |
| --- | --- |
| Run it | [Running the pipeline](#running-the-pipeline), [Daily job](#daily-job-sql-server-agent), [Reset the data](#reset-the-data) |
| Watch it | [Alerts](#alerts-e-mail), [Expected files](#expected-files-the-calendar), [Checking the report's numbers](#checking-the-reports-numbers) |
| Show it | [Demo script, 30 minutes](Docs/demo.md) |
| Repair it | **[Runbook](Docs/runbook.md)**, [When something fails](#when-something-fails), [Reprocess a file, rebuild a month](#reprocess-a-file-rebuild-a-month), [After a crash](#after-a-crash) |
| Change it | [Configuration](#configuration), [Tests](#tests), [Pull requests](#pull-requests) |
| Measure it | [Large dataset](#large-dataset-05-million-sales-lines), [Performance benchmark](#performance-benchmark), [Power BI storage mode](#power-bi-storage-mode) |

All written documents are listed in [Docs/README.md](Docs/README.md).

## Repository layout

```text
RetailLab\
├── src\brightmart\          Python package: command line, settings, pipeline, alerts, recovery
│   ├── ingest\              validate, read, load bronze, move files
│   └── checks\              row counts of the files against the database
├── config\contracts\        one YAML contract per source (file name, columns, keys, when it is due)
├── sql\                     database build scripts: 00_setup, audit, bronze, silver, gold
├── scripts\                 set up, build the database, daily job, reset data, large data, benchmark
├── tests\                   unit tests (run in CI) and e2e tests (need a test database)
├── Docs\                    decision notes (ADRs) and the other written documents
├── powerbi\                 the Power BI project (model and report as text), see powerbi\README.md
└── .github\workflows\       CI: lint + unit tests on every push and pull request

Local only, ignored by Git: data\ (Landing, Archive, Rejected), data_original\, .env, .venv\, logs\
```

## Setup on Windows

You need Python 3.11 or 3.12, Git, SQL Server 2025 Developer Edition with SQL Server Agent,
[ODBC Driver 18 for SQL Server](https://learn.microsoft.com/sql/connect/odbc/download-odbc-driver-for-sql-server),
`sqlcmd`, and Power BI Desktop. Your Windows account must be allowed to create databases, and each database takes
2 GB of disk from the start.

In PowerShell. The examples use `C:\RetailLab`. For another folder, also change `@repo` at the top of
`scripts\create_agent_job.sql` before you install the daily job.

```powershell
# 1. The code
git clone https://github.com/Ravindu-Pathirana/RetailLab.git C:\RetailLab
Set-Location C:\RetailLab
Set-ExecutionPolicy -Scope Process Bypass     # allow the scripts, in this window only

# 2. Python: virtual environment and packages
py -3.12 -m venv .venv     # use py -3.11 -m venv .venv if Python 3.12 is not installed
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pip install -e .

# 3. Settings: check DATA_ROOT and SQL_SERVER. An empty SQL_USER means Windows sign-in
Copy-Item .env.example .env
notepad .env

# 4. Databases: the warehouse, and a separate one for the end-to-end tests.
#    Use your own names here if you changed SQL_SERVER, SQL_DATABASE or TEST_SQL_DATABASE in .env
.\scripts\build_database.ps1 -Server localhost -Database RetailDW
.\scripts\build_database.ps1 -Server localhost -Database RetailDW_Test
#    The server can be empty: the script creates everything. With a SQL login, add: -User <login>

# 5. Is everything there? Reports only, changes nothing
.\scripts\setup_env.ps1 -CheckOnly
pytest
```

Then the data: extract `BrightMart_dataset.zip` so that you have `C:\RetailLab\data\Landing\...`. Create the empty
folders `Archive` and `Rejected` beside `Landing` if they are missing. **Before the first run**, make the untouched
copy described in [Reset the data](#reset-the-data): a run moves the files out of `Landing`.

| If you see | Then |
| --- | --- |
| "running scripts is disabled on this system" | Run the `Set-ExecutionPolicy` line again: it only lasts for one window |
| "certificate chain ... not trusted" | The local server signs its own certificate. Add `-C` to `sqlcmd`; tick **Trust server certificate** in SSMS |
| "Configuration error" | `.env` is missing, or `DATA_ROOT` in it is empty |
| "sqlcmd was not found" | `winget install Microsoft.Sqlcmd`, then open a new window |
| "Could not create ... on ..." | The server name or sign-in is wrong, or your login may not create a database |
| "The run could not start" | SQL Server is stopped, or `SQL_SERVER` in `.env` is wrong |

## First run

```powershell
python -m brightmart run-all --dry-run     # what it would do: 8 dates, 28 files. Changes nothing
python -m brightmart run-all               # load everything, oldest day first
python -m brightmart check-counts          # rows in every file = rows in the database

# The result, from the same server and database the pipeline just used (your settings)
$server, $database = python -c "from brightmart.config import load_settings; s = load_settings(); print(s.sql_server); print(s.sql_database)"
sqlcmd -S $server -E -C -I -d $database -Q "SELECT COUNT(*) AS lines, SUM(net_sales) AS net_sales FROM gold.fact_sales"
```

`-E` is Windows sign-in; if you set `SQL_USER`, use `-U <user>` instead and type the password when asked.

With the provided data the last command must show **166,865** lines and net sales of **4,980,576.86**. `Landing` is
then empty and the files are in `Archive`. Running `run-all` again finds nothing to do and changes nothing.

To see the report, open `powerbi\BrightMart.pbip` in Power BI Desktop and click **Refresh**
([powerbi/README.md](powerbi/README.md) explains the first sign-in). To run every morning, install the
[daily job](#daily-job-sql-server-agent).

## Design summary

**The problem.** Files from five systems were joined by hand in Excel every Monday. Duplicates inflated sales, dates
and codes came in many forms, and nobody knew if yesterday was included. So the design puts trust first: load each file
once, lose no row silently, and prove that the totals agree.

### One layer, one job

| Layer | Holds | Why it exists |
| --- | --- | --- |
| Landing folder | Files not yet processed | The source teams keep their "drop a file" habit and need no database access |
| `bronze` | Every row as delivered, all text | A bad value cannot stop a load, and everything after it can be rebuilt ([ADR 0005](Docs/adr/0005-bronze-table-design.md)) |
| `silver` | One clean, typed row per business key | Rules, duplicates and corrections are handled in one place ([ADR 0009](Docs/adr/0009-silver-table-design.md), [0015](Docs/adr/0015-silver-load-duplicates-and-corrections.md)) |
| `gold` | Star schema: sales, returns, date, store, product, customer | Simple and fast for Power BI, with history ([ADR 0023](Docs/adr/0023-sales-fact.md), [0024](Docs/adr/0024-returns-fact.md)) |
| `audit` | Runs, files, steps, rejected rows, scores, alerts | Answers "what happened?" and lets a run continue where the last one stopped |

Python moves files, reads them and decides the order of the steps. SQL does all the work on rows, close to the data
([ADR 0001](Docs/adr/0001-layered-architecture.md)).

### The decisions that matter most

| Question | Decision | Why |
| --- | --- | --- |
| How is a file loaded only once? | By its content (SHA-256), not its name. Rows and the status LOADED are saved in one transaction | A copy under a new name is skipped, and a crash leaves no half-loaded file ([ADR 0003](Docs/adr/0003-idempotent-file-loading-and-audit.md)) |
| What if a file is wrong? | Checked against its contract. A wrong name or a missing column rejects the file; an extra column is kept and logged | One bad file does not stop the others, and a source can add a column without breaking the load |
| What if a row is wrong? | The row is rejected and kept, with the rule, the column, the value and the file. A missing city is only a warning | No row disappears silently ([ADR 0012](Docs/adr/0012-reject-rules.md), [0013](Docs/adr/0013-warning-rules.md), [rules](Docs/dq_rules.md)) |
| Which dates are valid? | `YYYY-MM-DD`, `DD/MM/YYYY`, `YYYYMMDD`. All others are rejected | Guessing could move a sale to another month ([ADR 0011](Docs/adr/0011-date-format-rule.md)) |
| Which version of a row wins? | The one from the latest landing date, updated in place | A corrected order line stays one row ([ADR 0015](Docs/adr/0015-silver-load-duplicates-and-corrections.md)) |
| How is history kept? | Products and customers keep versions. Each sale points to the version valid on its order date. Stores are overwritten | Margin and loyalty tier stay as they were at the sale; a renamed store shows its new name everywhere ([ADR 0004](Docs/adr/0004-scd-type-2-for-product-and-customer.md)) |
| A sale comes before its customer? | It gets a placeholder customer, filled in when the CRM sends the real one | The sale is kept, and no sale has to be changed later ([ADR 0022](Docs/adr/0022-customer-dimension-scd2-inferred-members.md)) |
| A sale has no customer? | It points to one fixed "Walk-in" customer | Walk-in sales stay in every total ([ADR 0025](Docs/adr/0025-walk-in-member.md)) |
| How is a daily run fast? | The sales and returns facts read only the silver rows that are newer than their last load | A day takes seconds, not a full reload ([ADR 0026](Docs/adr/0026-incremental-watermarks.md)) |
| What if a step fails? | Only the steps that need it are skipped. The next run finishes the work, oldest day first | One problem does not cost the whole morning, and a rerun is always safe ([ADR 0033](Docs/adr/0033-failure-containment.md), [0035](Docs/adr/0035-crash-recovery.md)) |
| Can two runs collide? | No. A lock in SQL Server lets one run in; the second stops and changes nothing | The lock goes away by itself if the process dies ([ADR 0007](Docs/adr/0007-run-lock-with-sp-getapplock.md)) |
| How does Power BI read it? | Imported, through one simple view per table. Regional managers get a role that filters on their region | Pages are fast and the tables can change behind the views ([ADR 0030](Docs/adr/0030-reporting-views.md), [0045](Docs/adr/0045-region-roles.md), [0046](Docs/adr/0046-import-storage-mode.md)) |

### How we know the numbers are right

Three checks run after every load, and one more for the report:

1. **Per source:** rows received = rejected + duplicates + new + updates ([ADR 0016](Docs/adr/0016-reconciliation.md)).
   If not, the run is FAILED.
2. **Gold against silver:** counts, quantities and amounts, to the cent, and line by line
   ([ADR 0027](Docs/adr/0027-gold-reconciliation.md)). If not equal, the run is FAILED.
3. **A data-quality score per source** ([ADR 0017](Docs/adr/0017-dq-score.md)). Below 0.95 an e-mail is sent, but
   the run is not failed.
4. **The report against SQL**, on demand: [Checking the report's numbers](#checking-the-reports-numbers).

### What it does not do

- **It never deletes from silver.** A stricter rule therefore needs a replay from Day 0.
- **The report is not live.** It shows new data after a refresh, once a day.
- **It runs on one laptop.** If the laptop is off at 06:15, the next morning's run catches up.

All decisions, with the options that were not chosen: [Docs/adr/](Docs/adr/README.md).
## Running the pipeline

```powershell
python -m brightmart run-all                           # every date still to do, oldest first (Day 0 first)
python -m brightmart run-all --dry-run                 # which days and files it would take, change nothing
python -m brightmart run-all --until 2026-11-30        # replay up to a date
python -m brightmart run --as-of 2026-11-27            # one business date only (Day 0: initial load)
python -m brightmart run --as-of 2026-11-28 --source pos_sales
python -m brightmart run --as-of 2026-11-28 --dry-run  # list and validate files, change nothing
python -m brightmart run --as-of 2026-11-28 --bronze-only  # load the files into bronze and stop
python -m brightmart check-counts                      # rows in each file = file_log = bronze (read only)
```

Each date is one row in `audit.etl_run`. A run loads the day's files into bronze, then every file
still waiting for silver (normally the day's; after a failure also what an earlier run left), then the
gold dimensions and facts, then the checks: reconciliation per source, DQ score per source and gold
against silver. Each is a row in `audit.step_log` (`audit.v_run_log`). A step that fails skips only
the steps that need it (sales wait for stores and products, the facts for the dimensions); the rest
runs, the checks always run, and the run is FAILED. So is a run where a file failed to load (it stays
in Landing) or a check found a difference; a low DQ score only alerts. `run-all` stops at the first
failed day so that later days never land before it. Exit codes: 0 ok, 1 failed, 2 settings or
arguments wrong, 3 another run is active. On the provided data, Day 0 takes about 30 s and each daily
drop about 1 s.

The days can also be replayed one command per date, as the daily job does each morning (brief 1.5):

```powershell
python -m brightmart run --as-of 2026-11-27     # Day 0: the 5 initial files
python -m brightmart run --as-of 2026-11-28     # then each daily drop, in date order ... 2026-12-04
python -m brightmart check-counts --as-of 2026-11-28   # that day's files = file_log = bronze
```

Each run takes only the files in its own date's folders. The later days' files stay in Landing. A file
whose name date is not its folder date (`sales_20261129.csv` in the 28 Nov folder) is rejected with the
reason, instead of being loaded a day early (ADR 0036). `tests/e2e/test_daily_replay.py` replays the
real dataset this way and pins what each day loaded:

| Date | Files | Rows read | Silver rejected / inserted / updated / duplicates | Gold sale lines | Gold returns |
| --- | --- | --- | --- | --- | --- |
| 2026-11-27 (Day 0) | 5 | 174,285 | 1,942 / 170,689 / 0 / 1,653 | 165,264 | 2,761 |
| 2026-11-28 | 3 | 411 | 9 / 374 / 24 / 3 | 165,546 | 2,836 |
| 2026-11-29 | 4 | 517 | 6 / 331 / 36 / 143 | 165,789 | 2,914 |
| 2026-11-30 | 4 | 293 | 11 / 243 / 25 / 13 | 165,937 | 2,989 |
| 2026-12-01 | 3 | 323 | 23 / 269 / 26 / 4 | 166,121 | 3,061 |
| 2026-12-02 | 3 | 301 | 15 / 259 / 21 / 5 | 166,299 | 3,134 |
| 2026-12-03 | 3 | 369 | 16 / 325 / 25 / 2 | 166,536 | 3,207 |
| 2026-12-04 | 3 | 455 | 17 / 409 / 24 / 4 | 166,865 | 3,277 |

Rows read includes the CRM header row (1 per day), which is not loaded to silver.

### Daily job (SQL Server Agent)

The job **BrightMart daily pipeline** runs `scripts\run_pipeline.ps1` every day at 06:15, i.e.
`run --as-of <yesterday> --catch-up --trigger AGENT`: first any earlier day still waiting in Landing
(a morning the laptop was off), oldest first, then yesterday. A failed run fails the job step and is
retried once after 10 minutes (ADR 0031).

```powershell
sqlcmd -S localhost -E -C -I -d msdb -i scripts\create_agent_job.sql      # install / update (re-runnable)
sqlcmd -S localhost -E -C -I -d msdb -Q "EXEC dbo.sp_start_job @job_name = N'BrightMart daily pipeline'"
sqlcmd -S localhost -E -C -I -d msdb -Q "EXEC dbo.sp_help_jobsteplog @job_name = N'BrightMart daily pipeline'"
```

Each run is an AGENT row in `gold.vw_pipeline_run`; `is_on_time` says whether it finished by 07:00.

### Alerts (e-mail)

After each run the pipeline mails `ALERT_TO` (ADR 0032), one e-mail per kind of problem. What to do for each one is
in the [runbook](Docs/runbook.md#what-each-alert-means):

| Alert | When | What the mail says |
| --- | --- | --- |
| `RUN_FAILED` | the run is FAILED (a file failed to load, a step failed, a check found a difference) | failed files and steps with their errors |
| `FILE_MISSING` | the expected-file calendar (below) expected a file for the date and none came | the source, the folder and the file name expected |
| `DQ_SCORE_LOW` | a source scored below `DQ_SCORE_ALERT_THRESHOLD` (0.95) | score, counts and the rules that rejected most rows |
| `RUN_NOT_STARTED` | the run could not start (e.g. SQL Server stopped) | the error |

Every alert except `RUN_NOT_STARTED` is in `audit.alert_log` with status SENT, FAILED (the mail server did
not take it) or NOT_SENT (`ALERT_TO` empty). On the laptop the mails go to smtp4dev
(`SMTP_HOST=localhost`, `SMTP_PORT=25`; web page at http://localhost:5000).

### Expected files (the calendar)

Each contract in `config\contracts\` says when its file is expected and by when (ADR 0037):

```yaml
arrival: daily          # daily = every business date; weekly = only on `weekdays`; on_change = see below
# weekdays: [Mon, Thu]  # weekly only
due: D+1 07:00          # a file of business date D must be loaded by 07:00 the next day
```

Sales, returns and customers are `daily`. Stores and products are `on_change`: they send a full snapshot
only when something changed, so they are expected only until the first one is loaded. Every run copies
the calendar into `audit.expected_file`, so the missing-file alert and the report use the same calendar.
`gold.vw_expected_file` has one row per business date and expected source, with status ON_TIME, LATE,
NOT_LOADED (it came, but was rejected or failed), MISSING (past due, no file) or NOT_DUE (not due yet).
An `on_change` file that comes after the first one (stores on 30 Nov, products on 29 Nov) also gets a
row, with `is_scheduled` 0: filter on `is_scheduled = 1` to count only what the calendar expected.
A missing file that arrives later is loaded by the next run, and the row turns LATE. To change the
calendar, edit the contract: nothing in SQL or Python changes.

### When something fails

A failure stops only what depends on it (brief 5.4, ADR 0033). A file that cannot be loaded stays in
Landing, and the other files go on. A step that fails or waits makes every step that needs it SKIPPED,
with the reason ("waits for silver pos_sales (FAILED)"). Everything else runs, the checks always run, and
the run is FAILED (exit code 1, RUN_FAILED mail). The rows that waited are counted as `rows_waiting` in
the reconciliation. The next run loads them first, in date order, so fixing the cause and running again
is all it takes. [Docs/failure_containment.md](Docs/failure_containment.md) lists what each step needs,
what happens for each kind of failure, and how to show it.

### Reprocess a file, rebuild a month

Both take the pipeline lock, are a run of their own (`run_type` REPROCESS / REBUILD in
`gold.vw_pipeline_run`), and print the gold totals before and after (ADR 0034):

```powershell
python -m brightmart reprocess-file 7 --dry-run               # find the archived copy and check it
python -m brightmart reprocess-file sales_20261128.csv        # by file_id or file name (audit.file_log)
python -m brightmart rebuild-month 2026-11 --dry-run          # the month's gold totals
python -m brightmart rebuild-month 2026-11
```

- `reprocess-file` loads a loaded file again from Archive, under the same file_id. Its bronze rows are
  replaced, then it goes through silver (unchanged rows are duplicates), gold and the checks. Use it after
  a reader or a rule was fixed, or when bronze rows were lost.
- `rebuild-month` deletes the month's sale lines (order date) and returns (return date, plus the returns
  of those sales) from the gold facts and loads them again from silver, then checks gold = silver. Use it
  when gold may have drifted from silver.

With silver unchanged the totals come back the same, and the run's message says "totals unchanged".

### After a crash

If the process is killed or SQL Server stops mid-run, run `run-all` again (or let the next morning's
Agent job run): nothing else is needed (brief 2.3, ADR 0035). The open transaction was rolled back and
the lock went with the session. The next run closes the crashed run as FAILED "Abandoned". It also runs
again, before any later date, every date that is not finished: a date with a loaded file but no successful
run since, or a file that never reached silver, even when its files are already in Archive. So each day's
silver and gold still load on their own day. `tests/e2e/test_crash_recovery.py` crashes a run at 6
points (`python -m tests.crash <point> <cli args>`) and checks that one `run-all` gives the same warehouse
as a run that did not crash.

## Tests

Two levels (requirement 8.3):

| Level | Command | Needs | Where it runs |
| --- | --- | --- | --- |
| Lint + unit tests | `ruff check . ; ruff format --check . ; pytest` | nothing (no database, no data) | CI on every push and pull request; required to merge into `main` |
| End-to-end | `pytest -m e2e` | SQL Server with `RetailDW_Test` built (`.\scripts\build_database.ps1 -Server localhost -Database RetailDW_Test`) | locally, before a PR that touches loading or SQL |

The end-to-end tests run the pipeline against `RetailDW_Test` and delete what they wrote.
`tests/e2e/test_one_day.py` runs Day 0 and Day 1 end to end on the small hand-made files in
`tests/fixtures/landing/`: the CLI loads bronze, then silver, gold and the reconciliations run, and it
checks every layer, row by row (about 2 s). `tests/e2e/test_pipeline_layers.py` shows a failed step
contained and recovered, and replays the whole real dataset with `run-all` (about 45 s) when it is
present under `DATA_ROOT`; `tests/e2e/test_row_counts.py` replays the whole real dataset when
it is present under `DATA_ROOT`; `tests/e2e/test_daily_replay.py` replays it one `run --as-of` per date
(about 80 s). CI loads (collects) the end-to-end tests without running them, so
a broken import in them still fails the check.

## Reset the data

Runs move files out of `Landing`, so to replay from Day 0 you need the untouched copy. Make it once,
right after extracting the dataset (`data_original\` is git-ignored):

```powershell
Copy-Item C:\RetailLab\data\Landing C:\RetailLab\data_original\Landing -Recurse
Copy-Item C:\RetailLab\data\README_DATA.md C:\RetailLab\data_original\
Get-ChildItem C:\RetailLab\data_original\Landing -Recurse -File | ForEach-Object {
    "{0} *{1}" -f (Get-FileHash $_.FullName).Hash.ToLower(),
        $_.FullName.Substring("C:\RetailLab\data_original\".Length).Replace('\', '/')
} | Set-Content C:\RetailLab\data_original\MANIFEST.sha256
```

Then, whenever you want to start again:

```powershell
.\scripts\reset_data.ps1          # asks first; -Force skips the question
```

It empties `Landing`, `Archive` and `Rejected` under `DATA_ROOT`, copies `Landing` back from
`<DATA_ROOT>_original`, and checks every file against `MANIFEST.sha256`. It does not touch the database:
to start empty, drop the database first and then run `build_database.ps1` (the script only adds what is missing). This is the only script that deletes data files; the pipeline
itself only moves them.

## Large dataset (0.5 million sales lines)

For the performance work, `scripts\generate_large_dataset.py` writes a large copy of the provided data
(brief "Dataset", ADR 0038). It has the same 28 files, names, columns, folder layout and calendar, and the
same kinds of data-quality problems at the rates measured on the provided data (`DQ_RATES` in the script):

```powershell
python scripts\generate_large_dataset.py --out C:\RetailLab\data_large --sales-lines 500000 --seed 42
$env:DATA_ROOT = "C:\RetailLab\data_large"; python -m brightmart run-all   # load it like the real data
```

`--sales-lines` sets the history file's size; stores, products, customers, daily files and returns are
scaled with it. The same `--sales-lines` and `--seed` always give byte-identical files. It refuses to
write into a `Landing` folder that already has files. Generating 0.5 million lines takes about 20 s.

## Performance benchmark

`scripts\benchmark.py` times the three things requirement 6.1 sets targets for (ADR 0039): loading the
large history (under 10 minutes), a daily run (under 2 minutes) and the monthly sales query (under 2 s, warm
cache). It generates the 0.5 million-line dataset, then for each repetition builds a **fresh** database
`RetailDW_Perf` from `sql\`, copies the Landing folder, and runs one pipeline run per business date, oldest
first, as the daily job does. After the last day it runs the monthly sales query of `sql\README.md` once to
warm the cache, then 10 times.

```powershell
python scripts\benchmark.py --label baseline          # 0.5M lines, 3 repetitions: about 12 minutes
python scripts\benchmark.py --label tuned --repeat 5  # after a change, to compare
```

It writes `perf_output\<label>.json` (every number) and `perf_output\<label>.md` (the tables), with the
laptop's CPU, memory and disk, SQL Server's memory cap, the per-phase split of every run (from
`audit.step_log`), the slowest steps and SQL Server's top waits during the history load. A target is met
only if the **worst** repetition meets it. It never touches `RetailDW` or `RetailDW_Test` (it refuses those
names, because it drops its own database at the end; `--keep-database` keeps it to look at plans). Alert
e-mails are off during the benchmark. The baseline before tuning is in
[Docs/performance/baseline.md](Docs/performance/baseline.md), the result after tuning (ADR 0040) in
[Docs/performance/tuned.md](Docs/performance/tuned.md):

| 0.5M sales lines | Target | Before (median / worst) | After (median / worst) |
| --- | ---: | ---: | ---: |
| History load (Day 0 run) | < 10 min | 77.7 s / 81.7 s (384.2 s in an earlier run) | 57.8 s / 209.4 s |
| Daily run (slowest of 7) | < 2 min | 1.93 s / 2.00 s | 2.54 s / 2.76 s |
| Monthly sales query, warm | < 2 s | 0.15 s / 0.17 s | 0.19 s / 0.22 s |

The history load is faster in its bronze (23.8 -> 15.8 s) and silver (43.9 -> 29.0 s) steps; the worst
runs on both sides are the laptop (memory, disk), see ADR 0040. The benchmark also records the page faults
of its own Python process during the history load, to tell a paging client from a waiting server.
The full write-up, with the laptop's CPU, memory and disk, is the
[performance report](Docs/performance_report.md): its tables are generated from `Docs/performance/*.json`
by `python scripts\perf_report.py` (`--check` in CI keeps them equal).

## Checking the report's numbers

```powershell
python scripts\check_report.py    # the report against SQL; exit code 1 on any difference
```

It compares net sales, order count and average order value of the Power BI model with SQL that starts from the
cleaned source rows: in total, per year, per month, and per month and store. How to check it by eye, and the result on
the provided data: [Docs/report_check.md](Docs/report_check.md).

## Configuration

All settings come from environment variables, loaded from `.env`. [.env.example](.env.example) lists them all with a
comment. File contracts live in `config\contracts\`. Folders, servers, passwords and mail addresses are never in the code.
A real environment variable wins over `.env`, so one run can use another folder or database without an edit.
See [ADR 0002](Docs/adr/0002-data-root-as-setting.md).

## Power BI storage mode

The report uses **Import**: Power BI keeps a compressed copy of the data. The other choice, DirectQuery, sends SQL to the
warehouse for every visual. Both were measured with 0.5 million sales rows:

<!-- generated by scripts/measure_model.py -->
| 494,327 sales rows, 9,688 returns | Import (chosen) | DirectQuery for Sales and Returns |
| --- | ---: | ---: |
| Model size, saved | 9.8 MB | 0.8 MB |
| Full refresh, median / worst of 5 | 3.7 s / 3.9 s | 0.5 s / 0.6 s |
| All 92 visuals, one after another | 1.7 s | 9.9 s |
| Slowest page | 0.4 s (8 Sales to date) | 1.9 s (4 Customers) |
| Slowest visual | 0.19 s | 1.42 s |
<!-- /generated -->

Why Import:

- **Pages are fast.** They answer from memory and do not load SQL Server.
- **It is small and quick to refresh** at this size.
- **Fresh data every minute is not needed.** The warehouse is loaded once a day, at 06:15.

The price: the report shows new data only after a refresh. By hand that is **Refresh** in Power BI Desktop; a published
report can refresh on a schedule after 07:00.

**The Refresh button in Power BI Desktop took 168 s** with the same data (timed by hand, once, on 2026-12-28). The 3.7 s
in the table is the Power BI engine alone, reading the views directly. The button also uses Power Query, and Desktop and
SQL Server share the laptop's 7.8 GB of memory: 0.8 GB was free just after. SQL Server needed 1.8 s of processor time for the
sales rows, but handing them over took 163 s; the same query took 10.6 s in a refresh 12 minutes earlier. For one refresh a
day this is acceptable. Closing other programs first should help.

"Saved" is the compressed size on disk. Each visual's query ran 3 times with an empty Power BI cache, and the median counts.
Measure again: `python scripts\measure_model.py --database RetailDW_Perf`. The decision is in
[ADR 0046](Docs/adr/0046-import-storage-mode.md).

## Pull requests

`main` is protected: every change goes through a pull request, the CI check `test` must pass, and the
branch must be up to date with `main`. Merging is done by hand.

After each merge into `main`, the workflow `.github/workflows/auto-update-pr-branches.yml` updates every
open PR branch that is behind (the same as clicking **Update branch**), and CI then runs on it. A PR with a
merge conflict is skipped with a warning in the workflow run; resolve that one by hand.

The workflow needs the repository secret `UPDATE_BRANCH_TOKEN`, a fine-grained personal access token so
that the merge commits belong to you and CI starts (GitHub does not run CI for pushes made with the
built-in `GITHUB_TOKEN`). To create or renew it:

1. GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token.
2. Repository access: *Only select repositories* → this repository. Permissions: **Contents** and
   **Pull requests**: Read and write. Pick an expiry date and note it.
3. Repository → Settings → Secrets and variables → Actions → New repository secret,
   name `UPDATE_BRANCH_TOKEN`, paste the token. (Or: `gh secret set UPDATE_BRANCH_TOKEN` and paste when asked.)

Without the secret the workflow does nothing and says so; when the token expires, renew it the same way.
