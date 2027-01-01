# Runbook

What to do when the pipeline needs you: run it again, load one file again, rebuild a month, and what each alert means.
Every procedure on this page was carried out on a copy of the real data.

**In a hurry?** Most problems end the same way: remove the cause, then give [the one command](#run-it-again).
It is always safe to give it again.

| What you see | Go to |
| --- | --- |
| An e-mail "Run FAILED" | [RUN_FAILED](#run_failed) |
| An e-mail "Missing file" | [FILE_MISSING](#file_missing) |
| An e-mail "Low data-quality score" | [DQ_SCORE_LOW](#dq_score_low) |
| An e-mail "Run could not start" | [RUN_NOT_STARTED](#run_not_started) |
| No e-mail, but the report shows old data | [Check the morning run](#check-the-morning-run), [no e-mail came](#no-e-mail-came) |
| One file was loaded wrong, or its rows are gone | [Reprocess a file](#reprocess-a-file) |
| The totals of a month look wrong | [Rebuild a month](#rebuild-a-month) |
| A rule was made stricter, or nothing else helps | [Replay everything from Day 0](#replay-everything-from-day-0) |

## Before you start

Open PowerShell. The dates, names and numbers in the examples are from the provided data: put in your own.

```powershell
Set-Location C:\RetailLab
Set-ExecutionPolicy -Scope Process Bypass
.\.venv\Scripts\Activate.ps1
```

Run the SQL on this page in SSMS, in the database `RetailDW` (or the one in `SQL_DATABASE` in `.env`).

Four rules:

1. **Business date = the folder date.** The run of 1 December takes the files of 30 November.
2. **Oldest day first.** Always use `--catch-up` or `run-all`: they do this for you, and stop at a day that fails.
3. **One run at a time.** A second run stops with exit code 3 and changes nothing. Wait and try again.
4. **Do not change `Archive` or the tables by hand.** The pipeline trusts both: it cannot see or repair such a change.

## Check the morning run

The job starts at 06:15 and the report must be ready at 07:00.

```sql
SELECT TOP (5) run_id, as_of_date, trigger_type, run_type, status, started_at, finished_at, is_on_time, message
FROM gold.vw_pipeline_run
ORDER BY run_id DESC;
```

| The newest row | Means | Do |
| --- | --- | --- |
| `SUCCEEDED`, `as_of_date` is yesterday | All is well | Nothing |
| `FAILED` | A file, a step or a check failed | [RUN_FAILED](#run_failed) |
| `RUNNING`, and it started long ago | The process was killed or the laptop went off. No e-mail was sent | [Run it again](#run-it-again): it closes this run as FAILED "Abandoned" |
| No row for yesterday | The job did not start, or could not reach the database | [No e-mail came](#no-e-mail-came) |

A day normally takes a few seconds. The first day, with three years of history, takes about half a minute.

## Run it again

**When:** after any failure, after a file came late, after a crash, or when you are not sure.

```powershell
python -m brightmart run --as-of 2026-12-04 --catch-up    # the date of yesterday
```

It does the same as the morning job: first every earlier date that is not finished, then the date you give. What was
already loaded is not loaded again, so giving it twice changes nothing.

1. Look first, if you want: the same command with `--dry-run` lists and checks the files and changes nothing.
2. Run it. The last lines show each file, each step that did not succeed, and each alert.
3. Look at the [exit code](#exit-codes) with `$LASTEXITCODE`. 0 is good.

To load every date that is waiting, also today's, use `python -m brightmart run-all`. In the morning the command
above is better: today's files may not be complete yet.

## What each alert means

Each run sends at most one e-mail of each kind to `ALERT_TO`. The job tries a failed run once more after 10 minutes, so
the same problem can give two e-mails.

| Alert | In one line | Is the report complete? | Who acts |
| --- | --- | --- | --- |
| `RUN_FAILED` | Something broke, and the run is not finished | No: what failed, and what needs it, is old | You |
| `FILE_MISSING` | A source did not send its file | No: that source is missing for that day | The source team; you run it again |
| `DQ_SCORE_LOW` | Too many rows, or a whole file, were rejected | The good rows are in, the rejected ones are not | The source team |
| `RUN_NOT_STARTED` | The pipeline could not reach the database | No: nothing was loaded | You |

Every alert except `RUN_NOT_STARTED` is also a row in the database, with the full text:

```sql
SELECT TOP (10) created_at, run_id, as_of_date, alert_type, status, error, subject, body
FROM audit.alert_log
ORDER BY alert_id DESC;
```

### RUN_FAILED

**It means:** a file could not be loaded, a step failed, or a check found a difference. Everything that does not depend on
it is loaded. Nothing is lost: what waited is done by the next run.

1. Find the cause. Look at the rows with FAILED. SKIPPED is only a result: that step waited for the one that failed.

   ```sql
   SELECT step_name, step_status, source_name, file_name, error_message
   FROM audit.v_run_log
   WHERE run_id = (SELECT MAX(run_id) FROM audit.etl_run) AND step_status IN ('FAILED', 'SKIPPED')
   ORDER BY step_id;
   ```

2. Remove the cause:

   | The error says | Cause | Do |
   | --- | --- | --- |
   | `PermissionError` | The file is open in another program, such as Excel | Close it |
   | `Value too long for` | A value in the file is longer than any real one: often a broken line | [Take the file out](#a-file-that-can-never-load) |
   | `source(s) do not balance` | Rows were received but not accounted for | Do not ignore it. Query `gold.vw_reconciliation` for the run, and [reprocess](#reprocess-a-file) the file of that source |
   | `gold check(s) differ from silver` | Gold is not equal to silver. Normal when a gold step failed in the same run | Solve the other error first. If this is the only one: [rebuild the month](#rebuild-a-month) |
   | `Run stopped` or `OperationalError` | SQL Server went away during the run | Start SQL Server |
   | `Abandoned` | An earlier run was killed | Nothing: a later run has closed it |

3. [Run it again](#run-it-again).

What waits for what is in [failure_containment.md](failure_containment.md).

#### A file that can never load

Such a file stays in `Landing` and fails again every day, and later days wait for it. So take it out:

```powershell
New-Item -ItemType Directory -Force C:\RetailLab\data\Hold | Out-Null
Move-Item C:\RetailLab\data\Landing\pos_sales\2026\12\02\sales_20261202.csv C:\RetailLab\data\Hold\
python -m brightmart run --as-of 2026-12-03 --catch-up
```

Ask the source team for a correct file. Put it in the same folder with the same name, and [run it again](#run-it-again).

**Write it down:** no `FILE_MISSING` e-mail comes for this file, because it did arrive. Until the new file is loaded, the
report shows the day as `NOT_LOADED` on the page Pipeline health.

### FILE_MISSING

**It means:** a file was expected for this date and did not come. The run itself can be SUCCEEDED, and the other sources
are loaded. Returns of sales that are not there yet wait, and are loaded later by themselves.

1. Look in `Landing`: is the file in the folder of another date or another source? The e-mail names the right folder
   and the right file name. Move it there.
2. If it is not there, ask the source team for it.
3. When it is there, [run it again](#run-it-again). It does not matter if later days are loaded already.

If no file will come, for example because the shops were closed, do nothing. The e-mail is not sent again for that date,
unless you run that date again.

Everything that is missing or not loaded now:

```sql
SELECT business_date, source_name, status, due_at
FROM gold.vw_expected_file
WHERE status IN ('MISSING', 'NOT_LOADED')
ORDER BY business_date, source_name;
```

`NOT_LOADED` means that a file came but was rejected, failed, or was a copy of a file that was loaded before.

### DQ_SCORE_LOW

**It means:** the score of a source is below `DQ_SCORE_ALERT_THRESHOLD` (0.95). The good rows are loaded. The score is
the part of the rows that was accepted; a warning counts half.

**If the score is 0.0000**, the whole file was rejected. It is in `Rejected`, and a note beside it says why:

```powershell
Get-Content C:\RetailLab\data\Rejected\pos_sales\2026\12\01\sales_20261201.csv.reason.txt
```

| The note says | Do |
| --- | --- |
| `Wrong file name` | Give the file its right name, or put it in the folder of its own date |
| `Unreadable file` | Ask for a new file |
| `Wrong columns` | Ask for a file with the right columns. If the source changed a name for good, change `config\contracts\<source>.yaml` |

Put the correct file in the `Landing` folder of its date and [run it again](#run-it-again).

**If the score is higher than 0**, single rows were rejected:

1. Which rules, and how many rows? Compare with other days: is it new?

   ```sql
   SELECT landing_date, source_name, rule_code, rule_description, rows_found, example_bad_value
   FROM gold.vw_rejected_rows
   WHERE severity = 'REJECT' AND landing_date >= '2026-12-01'
   ORDER BY landing_date DESC, source_name, rows_found DESC;
   ```

2. Get the rows for the source team:

   ```sql
   SELECT file_name, source_row_num, column_name, bad_value, rule_description
   FROM audit.v_dq_error
   WHERE landing_date = '2026-12-04' AND source_name = 'returns' AND severity = 'REJECT'
   ORDER BY file_name, source_row_num;
   ```

3. When they send a corrected file, put it in the same folder with the same name and [run it again](#run-it-again).
   Rows that were good already are not loaded twice.

With the provided data, returns are below 0.95 on every day after the first. That is the data, not the pipeline.
All rules are in [dq_rules.md](dq_rules.md).

### RUN_NOT_STARTED

**It means:** the pipeline could not connect to SQL Server, or a setting or contract is wrong. Nothing was loaded and nothing
was changed. There is no row in the database for it.

1. Is SQL Server running? In PowerShell: `Get-Service MSSQLSERVER`. Starting it needs an administrator.
2. Is it running? Then check `SQL_SERVER` and `SQL_DATABASE` in `.env`.
3. Does the e-mail name a file in `config\contracts`? Correct that file.
4. [Run it again](#run-it-again).

### No e-mail came

No e-mail does not prove that all is well. These cases are silent, so look at the
[morning run](#check-the-morning-run):

| Case | How you see it | Do |
| --- | --- | --- |
| The process was killed, or the laptop went off | The newest run is `RUNNING` | [Run it again](#run-it-again) |
| The laptop was off at 06:15, or the job is switched off | No run for yesterday | Run it again, and check the job (below) |
| Python or `.env` is broken | The job history shows a failed step, and there is no run | Read the step log (below) |
| The mail server did not take the e-mail | `audit.alert_log` has status `FAILED` | Read the text there. Check `SMTP_HOST` and `SMTP_PORT`. It is not sent again |
| `ALERT_TO` is empty | `audit.alert_log` has status `NOT_SENT` | Fill it in `.env` |

The job, in SSMS:

```sql
SELECT name, enabled FROM msdb.dbo.sysjobs WHERE name = N'BrightMart daily pipeline';   -- 1 = switched on
EXEC msdb.dbo.sp_help_jobsteplog @job_name = N'BrightMart daily pipeline';              -- what the last run printed
```

To switch it on, use `EXEC msdb.dbo.sp_update_job @job_name = N'BrightMart daily pipeline', @enabled = 1;`.
For off, use `@enabled = 0`.

## Reprocess a file

**When:** the reader or a rule was corrected and a file must go through it again, or rows of a file are gone from bronze.
Only for a file that was **loaded**. For a rejected file, send a correct one to `Landing`.

```powershell
python -m brightmart reprocess-file sales_20261128.csv --dry-run    # finds the file in Archive, changes nothing
python -m brightmart reprocess-file sales_20261128.csv
```

You can also give the number of the file (`file_id`) instead of its name:

```sql
SELECT file_id, source_name, file_name, landing_date, status, rows_read
FROM audit.file_log
WHERE landing_date = '2026-11-28'
ORDER BY file_id;
```

**What it does:** replaces the rows of this file in bronze, then does silver, gold and all checks.

**What you must see:** `SUCCEEDED`, and the gold totals before and after. If no rule changed, they say `(unchanged)`:

```text
== 2026-11-28  run 20149  REPROCESS  SUCCEEDED: Reprocess file_id 40736 (pos_sales/sales_20261128.csv, ...
   gold before: 166,865 sale lines, 286,295 units, net 4,980,576.86; 3,277 returns, 4,411 units, 73,810.68
   gold after:  166,865 sale lines, 286,295 units, net 4,980,576.86; 3,277 returns, 4,411 units, 73,810.68  (unchanged)
```

**Know this:** it adds and corrects rows, but never removes one from silver. If a new rule is stricter, rows that are
already in stay in. Then you need a [replay](#replay-everything-from-day-0).

## Rebuild a month

**When:** gold is not equal to silver, or the loading of the facts was corrected. Which months differ?

```sql
SELECT year_month, silver_lines, gold_lines, silver_net_sales, gold_net_sales, difference
FROM audit.v_sales_reconciliation_by_month
WHERE is_balanced = 0
ORDER BY year_month;
```

```powershell
python -m brightmart rebuild-month 2026-11 --dry-run    # the totals of the month now, changes nothing
python -m brightmart rebuild-month 2026-11
```

**What it does:** deletes the sales and returns of this month from gold and loads them again from silver, in one
transaction: if it fails, the old rows are still there. Then it compares all of gold with silver.

**What you must see:** `SUCCEEDED` and `gold equals silver`. The totals say `(unchanged)` if the month was right, and
`(CHANGED)` if it was not. Changed is then what you wanted.

If the month is wrong in silver too, this does not help: look at the files of that month instead.

## Replay everything from Day 0

**When:** a rule was made stricter, or the database is lost. You build a second database beside the old one, so the report
keeps working and you can compare before you change over.

1. Switch the morning job off ([how](#no-e-mail-came)). You need about 3 GB of free disk.

2. Build an empty database, and give it a copy of all files in `Archive`:

   ```powershell
   .\scripts\build_database.ps1 -Server localhost -Database RetailDW_Replay
   New-Item -ItemType Directory -Force C:\RetailLab\logs\replay\Archive, C:\RetailLab\logs\replay\Rejected | Out-Null
   Copy-Item C:\RetailLab\data\Archive C:\RetailLab\logs\replay\Landing -Recurse
   ```

3. Replay, in this window only with other settings:

   ```powershell
   $env:DATA_ROOT = "C:\RetailLab\logs\replay"
   $env:SQL_DATABASE = "RetailDW_Replay"
   $env:ALERT_TO = " "                         # no e-mails about old days
   python -m brightmart run-all --dry-run      # look for REJECT
   python -m brightmart run-all
   ```

   Two kinds of file can show REJECT here:

   - **A name with `__2`** is a later version of the same file (`__3` is the next one). Load it now, in order, under its normal
     name:

     ```powershell
     $day = "C:\RetailLab\logs\replay\Landing\pos_sales\2026\12\04"
     New-Item -ItemType Directory -Force $day | Out-Null
     Copy-Item C:\RetailLab\data\Archive\pos_sales\2026\12\04\sales_20261204__2.csv $day\sales_20261204.csv
     python -m brightmart run --as-of 2026-12-04
     ```

   - **Any other name** is a copy that was sent again under a wrong name. It was skipped before too: do nothing.

   Then check the counts, and go back to the normal settings:

   ```powershell
   python -m brightmart check-counts
   Remove-Item Env:DATA_ROOT, Env:SQL_DATABASE, Env:ALERT_TO
   ```

4. Compare. Every difference must be one that you can explain by the change you made:

   ```sql
   SELECT 'now' AS version, COUNT(*) AS lines, SUM(net_sales) AS net_sales FROM RetailDW.gold.fact_sales
   UNION ALL
   SELECT 'replay', COUNT(*), SUM(net_sales) FROM RetailDW_Replay.gold.fact_sales;
   ```

5. Change over. Close Power BI and the other windows that use the database first. If the old database is lost, skip
   step 4 and the first `ALTER` line:

   ```sql
   USE master;
   ALTER DATABASE RetailDW MODIFY NAME = RetailDW_Old;
   ALTER DATABASE RetailDW_Replay MODIFY NAME = RetailDW;
   ```

   The error "could not be exclusively locked" means that a program still uses the database. Nothing was changed: close it
   and try again.

6. [Run it again](#run-it-again), refresh the report, and switch the job on. Keep `RetailDW_Old` until you are sure: it also
   holds the history of all earlier runs, which the new database does not have.
   For a later replay, use another name than `RetailDW_Replay`: its files on disk keep that name.

## Exit codes

What a command gives back in `$LASTEXITCODE`, and what the job shows:

| Code | Means | Do |
| --- | --- | --- |
| 0 | Good | Nothing |
| 1 | A file, a step or a check failed, the run could not start, or `check-counts` found a difference | [RUN_FAILED](#run_failed) or [RUN_NOT_STARTED](#run_not_started) |
| 2 | A setting or argument is wrong, or the file cannot be reprocessed. Nothing was changed | Read the message |
| 3 | Another run is active. Nothing was changed | Wait, then run it again |

## More

- How a failure is contained, and how to show it in a demo: [failure_containment.md](failure_containment.md)
- What each table and column means: [data_dictionary.md](data_dictionary.md)
- More queries: [sql/README.md](../sql/README.md)
- Why it works like this: [ADR 0008](adr/0008-run-per-day-and-replay-order.md) (runs), [ADR 0032](adr/0032-email-alerts.md) (alerts),
  [ADR 0034](adr/0034-reprocess-file-rebuild-month.md) (reprocess and rebuild),
  [ADR 0035](adr/0035-crash-recovery.md) (after a crash)
