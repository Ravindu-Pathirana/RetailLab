# 0014. Logging rejected rows: one procedure per file and table, findings replaced on a re-run

- Status: Proposed
- Date: 2026-12-17

## Context

Brief 3.2: "Each rejected row is stored with the rule it broke, the column, the bad value, and its source
file". The pipeline-health page (7.4) shows "rejected rows by rule". The reject functions (ADR 0012) and the
warning functions (ADR 0013) already say which rows break which rule, but nothing stores that yet.

`audit.dq_error` was created in Task 5 with `file_id`, `source_row_num`, `rule_code`, `column_name`,
`bad_value` and `severity`. Two things were missing:

- **Which bronze table.** One ERP file has two sheets, so "file 12, row 3" can be a category or a product.
- **Which run.** A file's rows can be checked again in a later run: a reprocessed file (M4), or a return
  whose late-arriving sale has since landed (ADR 0012).

## Options considered

1. **Who writes the findings.**
   - (a) Each silver load procedure (Task 22) inserts from the functions itself.
   - (b) One procedure, `silver.usp_log_row_rules @file_id, @table_name, @run_id`, that every load calls.
2. **A second check of the same file.**
   - (a) Append, and keep every check.
   - (b) Replace the file's findings for that table.
3. **What is stored about the row.**
   - (a) A copy of the whole row (JSON) in `dq_error`.
   - (b) A pointer to the bronze row: file, table and row number.
4. **How the load knows which rows to skip.**
   - (a) Call the reject function again.
   - (b) Read the REJECT rows just written to `dq_error`.

## Decision

1. **One procedure** (1b), `sql/silver/209_dq_error.sql`. It has one `IF` branch per bronze table, each
   calling that table's reject function and, if there is one, its warning function.
   - There is no dynamic SQL, and plans are compiled once.
   - A single `UNION ALL` of all nine functions with `OPTION (RECOMPILE)` made the real-data replay 4x
     slower: 110 s instead of 27 s.
   - It returns `@rows_rejected` and `@rows_warned` as OUTPUT parameters. These are rows, not rules, for
     reconciliation (Task 23) and the DQ score (Task 24).
2. **Replace** (2b). The file's earlier findings for that table are deleted and written again in one
   transaction.
   - A reprocessed file is never counted twice.
   - `dq_error` always says what is wrong with the row now; `run_id` is the run that checked it last.
   - What each earlier run saw is kept in `audit.reconciliation` and `audit.dq_score`, which store counts
     per run.
3. **A pointer** (3b). Bronze is an exact copy and is never deleted, so
   `bronze.<table_name>` at `(file_id, source_row_num)` is the whole rejected row. `dq_error` stores:
   - the rule (with a foreign key to `audit.dq_rule`, so every logged code is described);
   - the bronze column;
   - the raw value as delivered (NULL when nothing was sent);
   - the severity.
4. **The load reads `dq_error`** (4b). Task 22 loads the rows of the file and table that have no REJECT row
   there. The rules then run once per file, and the rows skipped are exactly the rows logged.
   - The index `IX_audit_dq_error_row (file_id, table_name, source_row_num)` serves that lookup.

The table gets `run_id` (NOT NULL, foreign key to `etl_run`) and `table_name`; `column_name` becomes
NOT NULL. Nothing wrote the table before, so an upgrade block adds the columns to existing databases.

`audit.v_dq_error` shows every finding with:
- the rule description;
- the source name, file name, path and landing date;
- `is_first_rule_of_row`, so a report can count rows instead of rule breaks.

`Docs/dq_rules.md` lists every rule. A unit test keeps it in step with the SQL seeds.

## Consequences

Real data (all 28 files, logged day by day in load order): 2,040 REJECT findings on 2,036 rows, and 61
WARN findings on 61 rows. The per-rule counts are the ones in ADR 0012 and 0013. (2,048 findings when this
ADR was written; the return fix below removed 6, and the late-return re-check of Task 22, ADR 0015, 2 more.)

- **Call order.** The procedure must run per table, in the silver load order, **before** that table's rows
  of the file are written to silver, because the rules read silver as it is.
- **Returns cannot be re-checked as a whole file.** Calling the procedure again for a returns file whose
  rows are already in silver would count those returns twice ("earlier returns" plus this file's running
  total). The Task 22 re-check of late-arriving orders must therefore only re-check the rows rejected as
  `RETURN_ORDER_ORPHAN`, not the whole file. It does (`silver.usp_recheck_late_returns`, ADR 0015).
- **Returns in the same file (fixed on 2026-12-17).** Logging showed that the running total of a sale
  line's returns in one file also counted returns that were themselves rejected. Each `yesterday` return
  (`RTyyyymmdd9003`) follows a too-big return of the same line (`…9002`, 6–7 units), so 7 rows also got
  `RETURN_QTY_EXCEEDS_SOLD`. Now only accepted returns count (ADR 0012, last consequence), and 1 of the 7 is
  still over: `RT202612039003`, whose 1 sold unit was already returned on 29 Nov.
- Logging adds little time: the whole dataset is logged and loaded day by day in about 17–27 s.
