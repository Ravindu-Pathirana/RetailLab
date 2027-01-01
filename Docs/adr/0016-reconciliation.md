# 0016. Reconciliation: rows received counted in bronze, explained by the silver load's own counts

- Status: Accepted
- Date: 2026-12-17

## Context

Requirement 3.3: "For every source: rows received = rows rejected + duplicates removed + new rows loaded +
updates applied. An update is a row whose business key is already loaded, such as a corrected order line.
Rows loaded with a warning count as loaded." Task 23 asks for it per source per run.

What we have after Task 22 (ADR 0015):

- `silver.usp_load_table` already sorts every row of one bronze table of one file into rejected,
  duplicate, outdated, inserted or updated, and refuses to commit if they don't add up. But it only
  returns these counts, and nothing keeps them.
- Silver holds the current state only (ADR 0009). A row inserted on Monday and corrected on Tuesday leaves
  no trace of "inserted on Monday". The counts can't be worked out again afterwards.
- `audit.dq_error` keeps only the latest findings of a row. The late-return re-check replaces them.
- `audit.reconciliation` (Task 5) was an empty table, one row per source per run, with one stored
  `duplicates_removed` column.
- Some sources have more than one bronze table. `erp_products` has two sheets, and the CRM file has a
  header row (`crm_extract`) beside the customers.
- Late returns (ADR 0015, decision 8) are received and rejected by one run, then loaded by a later one.

## Options considered

1. **Where the counts come from.**
   - (a) Work them out again after the run, from `dq_error` and silver's lineage columns.
   - (b) The silver load stores its own counts, per run, file and table, in the transaction that
     writes the rows.
2. **Where "received" comes from.**
   - (a) The silver load's own `rows_received`.
   - (b) An independent count of the rows in bronze, for the files of the run.
3. **Grain of `audit.reconciliation`.**
   - (a) Per source per run, as the brief asks, with the tables of a source added up.
   - (b) Per bronze table per run.
4. **"Duplicates removed".**
   - (a) Exact duplicates only, with outdated rows as a sixth term.
   - (b) Exact duplicates plus outdated rows, each also kept in its own column.
5. **Late returns.**
   - (a) Change the earlier run's numbers.
   - (b) Count them in the run that loads them, in their own column, outside the balance.

## Decision

1. **New table `audit.silver_load`** (1b): one row per run, file and bronze table, with the counts of
   `usp_load_table`. It is written in the same transaction as the rows, so the counts and the data can't
   disagree. A CHECK constraint holds the same balance. Loading the same file again in the same run
   replaces its row; another run gets its own row.
2. **`rows_received` is counted in bronze** (2b): the rows of the files the run loaded into bronze, plus
   files it loaded into silver again (a reprocess). The other terms come from `audit.silver_load`. If a
   file reaches bronze but its silver load fails or never runs, its rows are received but not explained,
   so `rows_unexplained > 0` and `is_balanced = 0`. Taking "received" from the silver load would hide
   exactly that case.
3. **One row per source per run** (3a), as the brief says. The tables of a source are added up: the
   Categories and Products sheets of `erp_products`. The CRM header is one row about the file, not a
   customer, so it is not counted. The per-table detail stays in `audit.silver_load`.
4. **`duplicates_removed = rows_duplicate + rows_outdated`** (4b), a computed column, with both parts
   kept. An outdated row is a copy of a key that silver already holds in a newer version, so it is
   removed like a duplicate. Keeping it apart still explains it.
5. **Late returns are counted by the run that loads them** (5b), in `rows_late_loaded`, outside the
   balance. The run that received them counted them as rejected, and that stays true of that run.
   A row is never counted as received twice. The re-check adds to `audit.silver_load.rows_late_loaded`
   of the earlier file.
6. **Files**: `files_loaded`, `files_rejected` and `files_skipped` per source. A whole file rejected by
   validation, or skipped as a re-sent copy, never reaches bronze, so it adds no rows. It is still
   visible here.
7. **`audit.usp_reconcile_run @run_id, @sources_unbalanced OUTPUT`**, in
   `sql/silver/220_reconciliation.sql` (it reads bronze and silver; the audit scripts build first).
   Call it after the run's silver load. Running it again replaces the run's rows. Calling it from the
   pipeline, and alerting on an unbalanced source, is Task 67 and the alerts task.
8. **Warned rows count as loaded**: they are inside inserted, updated or duplicate. `rows_warned` is
   shown beside them, but it is not a term of the balance.

`audit.reconciliation` was empty, so the build drops the old Task 5 table and creates the new one
(a guarded upgrade block in `sql/audit/010_audit_tables.sql`).

## Consequences

Real data (all 28 files, one run per landing date, `tests/e2e/test_row_rules_real_data.py`): all 28
source rows of the 8 runs balance. Added up over the runs:

| Source | Files | Received | Rejected | Duplicates removed | New | Updates | Warned | Late loaded |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `store_master` | 2 | 25 | 0 | 11 | 13 | 1 | 0 | 0 |
| `erp_products` | 2 | 309 | 1 | 139 | 155 | 14 | 0 | 0 |
| `crm_customers` | 8 | 2,768 | 0 | 14 | 2,592 | 162 | 61 | 0 |
| `pos_sales` | 8 | 170,464 | 1,932 | 1,663 | 166,865 | 4 | 0 | 0 |
| `returns` | 8 | 3,380 | 106 | 0 | 3,274 | 0 | 0 | 3 |

- The 4 sales corrections are in the run of 1 Dec. The 3 late returns are in the runs of 2 Dec (2) and
  3 Dec (1). The 2,036 rows rejected at the end are the 2,039 rejected on arrival, less those 3.
- Reconciling all 8 runs takes about 0.2 s. Once, right after a slow silver load of a fresh replay,
  it took 105 s. That is the same unexplained stall as in ADR 0015, left for the performance milestone
  (M5).
- What each run saw stays as it was. Reconciling an older run again gives the same numbers, because
  `audit.silver_load` is never changed by later runs (tested).
- The DQ score (Task 24) can be computed from these counts: they are per source per run, as the score
  must be.
- One more write per file and table (a few rows a day): no measurable cost.

## Later changes

- [ADR 0033](0033-failure-containment.md): The balance has one more term, `rows_waiting`: rows whose silver load
  was skipped or failed. The next run loads them.
- [ADR 0040](0040-tuning-at-half-a-million-rows.md): The slow runs were studied: too little free memory on the
  laptop is the likely cause.
