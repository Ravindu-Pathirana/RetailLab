# 0034. Reprocess a file from its archived copy; rebuild a month of gold from silver

- Status: Accepted
- Date: 2026-12-24

## Context

Brief 2.5: "A single file can be reloaded and a single month rebuilt, with totals unchanged." The brief's
"Should" list includes "rebuild a single month", and the runbook must explain "how to rerun, reprocess a
file, rebuild a month".

What already exists:

- A file is loaded once. Its SHA-256 hash in `audit.file_log` makes a re-sent copy SKIPPED (ADR 0003),
  and a unique index allows only one LOADED row per hash. ADR 0003 left this open: "Reprocessing a file on
  purpose needs an explicit command that bypasses the hash check (and deletes that file's bronze rows
  first)".
- Archived files are never changed or deleted. A clash gets a `__2` name (ADR 0006), and
  `row_counts.find_archived` finds the copy by its hash.
- Silver is idempotent: a row seen before is a DUPLICATE (or OUTDATED), and a file's findings are
  replaced, not added (ADR 0014, 0015).
- The gold facts load incrementally from silver through a watermark (ADR 0026). They carry natural keys
  (order line, return id), and their amounts are copied from silver (ADR 0023, 0024).
- Every command that changes data must take the pipeline lock (ADR 0007).

Points to settle:

1. **What "reload a file" reloads.** (a) Only silver, from the bronze rows already there. (b) Bronze too,
   from the archived file.
2. **Under which file_id.** (a) A new `file_log` row. (b) The same row.
3. **What "a month" is, and which layer is rebuilt.** Silver holds current state built from many files,
   with no month in it. Gold facts have a date.
4. **How the rebuild loads the rows.** (a) Its own INSERT. (b) The daily fact loads, limited to the month.
5. **"Totals unchanged": a check or a report.**
6. **How these runs appear** in the audit trail, the health view and the alerts.

## Options considered

1. **Reprocess = silver again from bronze (1a).** This is simple, but it is not a reload: bronze rows that
   were lost, or a reader that was fixed, would never be picked up.
2. **Reprocess = a new file_log row (2a).** This means two LOADED rows with the same hash. The unique index
   would have to go, and the silver and dq_error rows of the old file_id would be left pointing at a file
   that is no longer current.
3. **Rebuild a month of silver.** A month isn't a unit in silver: a customer or a product row isn't in any
   month, and a sale line's current values come from the latest file that sent it.
4. **Rebuild a month of gold with its own INSERT (4a).** This would be a second definition of every amount
   and every dimension lookup, and the two would drift apart.

## Decision

- **reprocess-file `<file_id | file name>`** reloads bronze from the archived copy (1b), under the **same
  file_id** (2b):
  - First it finds the archived copy by its hash, and checks it again: the logged name (a `__2` copy keeps
    its contract name), the read, and the columns.
  - Then, in one transaction, it deletes the file's bronze rows, inserts the rows read again (tagged with
    the reprocess run), and updates `rows_read` and `schema_drift` (`bronze_loader.reload_bronze`). The
    `file_log` row stays LOADED with the same hash, so the unique index is untouched and every lineage
    column still points at the right file.
  - Then the file's tables go through silver again (`run_layers(only=...)`), followed by gold and the
    checks, exactly as in a daily run.
  - Only a LOADED file can be reprocessed. A rejected file is fixed by sending a new file.
- **rebuild-month `<yyyy-mm>`** rebuilds the **gold facts** of the month from silver:
  - The month means sale lines by order date and returns by return date. The returns of the month's sale
    lines are included too, because a return points at its sale line.
  - `gold.usp_rebuild_month` deletes those rows and loads them again **with the daily loads** (4b).
    `usp_load_fact_sales` and `usp_load_fact_returns` took a new optional `@month_key`: it reads every
    silver line of the month instead of those past the watermark, and leaves the watermark alone.
  - All of it is one transaction: a failure (a missing dimension row: THROW 50102) never leaves the month
    half empty.
  - Then `audit.usp_reconcile_gold` checks that gold equals silver.
- **Totals are reported, not enforced** (5). Both commands record the gold totals before and after in the
  run's message, and the CLI prints them: sale lines, units, net sales, return lines, units and returned
  value, for the whole warehouse and, for a rebuild, for the month. With silver unchanged they are equal,
  and the message says "unchanged".
  - A month whose gold had drifted from silver comes back *equal to silver*, so its totals change, and the
    message says CHANGED and shows both. That is the point of a rebuild.
  - What must always hold is gold = silver. `check reconcile_gold` checks that, and its failure fails the
    run.
- **Their own run row** (6): `audit.etl_run.run_type` is DAILY, REPROCESS or REBUILD (new column, guarded
  upgrade, default DAILY).
  - `as_of_date` is the file's landing date, or the 1st of the month.
  - Both take the lock (exit 3 when refused, nothing changed). A file that cannot be reprocessed (unknown,
    never loaded, archived copy missing, no longer valid) is refused before any run row: exit 2, nothing
    changed.
  - `gold.vw_pipeline_run` shows `run_type`. `is_on_time` and `is_last_success` look at DAILY runs only.
  - Alerts: RUN_FAILED only. No files are expected for their date, and an old file's DQ score was already
    alerted by its daily run.

## Consequences

- Fixing a reader or a cleaning rule and reprocessing a file is one command. Rows the fix now accepts are
  inserted, and rows it reads differently are updated. **Silver never deletes**: a row that a stricter rule
  would now reject stays in silver. For that, replay from Day 0 (`reset_data.ps1`, rebuild the database,
  `run-all`).
- A reprocess of an *older* file than silver's rows changes nothing in silver (the latest landing date
  wins, ADR 0015). That is safe, but it means "reprocess" cannot roll silver back to an older file.
- A rebuild keeps the same fact rows, keys and amounts. Only `inserted_run_id` and `inserted_at` say the
  rebuild run wrote them. The dimensions are not rebuilt, because SCD2 history is not monthly.
- Speed on the real data: reprocessing the 168,831-row history file takes about 50 s. Of that, 34 s is the
  bronze delete and re-insert in one transaction, against 8 s for the first load, which only inserts; the
  rest is 14 s of silver, where every row is a duplicate. A daily file takes 2 s, and a month rebuild 2 s.
- Gold facts can be rebuilt month by month, which is what the 0.5M-row performance work may use for a
  backfill.
- Tests: `tests/e2e/test_recovery.py` covers:
  - reprocessing with totals unchanged and every row a duplicate;
  - lost bronze rows coming back from a `__2` copy;
  - a rebuild with the same rows and marks, then a normal daily run;
  - a drifted month coming back equal to silver;
  - refusals, the dry runs, the lock, and the health view.

  `tests/unit/test_recovery.py` covers the helpers, the CLI and the SQL shape.

## Later changes

- [ADR 0040](0040-tuning-at-half-a-million-rows.md): The bronze insert is a different, faster statement now. The
  times above were measured before that.
