# 0015. Silver load: one row per key, the latest landing date wins, every row counted once

- Status: Accepted
- Date: 2026-12-17

## Context

Task 22 writes the checked rows into silver (requirement 3.1). The brief asks for:

- **Exact duplicate rows → "one row per business key".** In the data, 1,683 sales lines appear twice in the
  same file, and so do SKU-10001 (products of 27 Nov) and C000006 (the FULL customer file).
- **Corrections → "the existing row updated, not duplicated; the version from the latest landing date
  wins".** Five sales lines of 30 Nov come again on 1 Dec with a new quantity. One of them has an empty
  quantity, so that one is rejected. Stores and products are full snapshots: most rows come again
  unchanged, and some change (STR005 renamed, 14 products). 92 customers are new in the deltas; the
  other customers in the deltas are updates.
- **Reconciliation (3.3, Task 23):** rows received = rejected + duplicates removed + new + updates.
- **Late-arriving orders:** "loaded correctly whenever they arrive". Three returns land before their
  sale (ADR 0012, decision 8).
- **Reprocessing (2.5)** must leave totals unchanged. Files may be processed in any order.

Silver holds one row per business key (ADR 0009). Rejects and warnings are logged to `audit.dq_error`
before a file is loaded (ADR 0014).

## Options considered

1. **Which copy wins.** (a) The first row of a key in the file; (b) the last row; (c) for customers,
   the newest CRM `updated_at`.
2. **Applying it.** (a) `MERGE`; (b) classify every row first, then one `UPDATE` and one `INSERT`.
3. **"Changed".** (a) Compare silver's `row_hash` with a hash computed again in the procedure;
   (b) compare the columns that `row_hash` covers, read from the catalog.
4. **One procedure per table or one for all.** (a) Six hand-written procedures; (b) one procedure,
   driven by the catalog (key = primary key, columns = silver's business columns).
5. **A row that comes from an older landing date than silver's row.** (a) It overwrites
   (last processed wins); (b) it is left out.
6. **Late returns.** (a) Re-check the whole returns file again; (b) re-check only the rows that were
   rejected as orphans and whose sale line is now in silver.

## Decision

1. **`silver.usp_load_table @file_id, @table_name, @run_id`** (4b), in `sql/silver/210_silver_procs.sql`.
   One call = one bronze table of one file, in **one transaction**: log the rules (209), load, check the
   counts. A failure keeps nothing of that file.
2. **The rows with no REJECT in `dq_error`**, read from the clean view, typed like silver.
3. **Per key, the last row of the file wins** (1b). An earlier copy with the same values is a
   **duplicate**; an earlier copy with other values is an **update** that the later row replaces (the data
   has none). Copies are compared after cleaning, so `' str001 '` and `STR001` are the same value.
   Customers use the same rule as every other table: in the data a later landing date never carries
   an older `updated_at` (0 of 167 customers sent more than once).
4. **The last row against silver** decides the outcome:

   | Outcome | When | Silver |
   | --- | --- | --- |
   | `INSERTED` | the key is new | row added |
   | `DUPLICATE` | silver holds exactly these values | untouched (lineage too) |
   | `OUTDATED` | the values differ, but silver's row has a later landing date (5b) | untouched |
   | `UPDATED` | otherwise: a correction | overwritten in place, `updated_at` set |

   So the latest landing date wins whatever order the files are processed in, for example after a
   reprocess. On the same landing date, the file processed last wins.
5. **"Changed" = a column that `row_hash` covers differs** (3b). The procedure reads those columns from
   `sys.sql_expression_dependencies`, so the hash and the comparison can't drift apart. Text is compared
   with a binary collation, because the database collation ignores case (`'Smith' = 'SMITH'`).
   `customer.updated_at_source` is not covered: a customer re-sent with only a new timestamp is a
   duplicate (13 in the data).
6. **Classify, then `UPDATE` and `INSERT`** (2b), rather than `MERGE`: each row gets one outcome that can
   be counted, and the statements are easier to read.
7. **Every row is counted once**, and the procedure fails if not:
   `received = rejected + duplicate + outdated + inserted + updated`. Warned rows are loaded, so they are
   inside the last four. For the brief's equation, duplicates removed = `duplicate + outdated`. The
   counts are kept in `audit.silver_load` for reconciliation (Task 23, ADR 0016).
8. **`silver.usp_recheck_late_returns @run_id`** (6b) runs every day after the sales and before the day's
   returns. It takes the returns rejected as `RETURN_ORDER_ORPHAN` whose sale line is now in silver,
   replaces their findings with a fresh check (this run's `run_id`), and loads the file again without
   logging. The rows already in silver come out as `DUPLICATE`, so only the late returns are written.
   Re-checking the whole file would count its loaded returns against the returns that came after them
   (ADR 0014).

Load order per landing date: `store_master`, `erp_category`, `erp_product`, `crm_customer`, `pos_sales`,
the late-returns re-check, `returns`. The ERP contract lists the Products sheet before the Categories
sheet, so the order must not be taken from the contract. Calling this from the pipeline is Task 67.

## Consequences

Real data (all 28 files, day by day, `tests/e2e/test_row_rules_real_data.py`):

| Bronze table | Received | Rejected | Duplicate | Inserted | Updated |
| --- | ---: | ---: | ---: | ---: | ---: |
| `store_master` | 25 | 0 | 11 | 13 | 1 (STR005) |
| `erp_category` | 16 | 0 | 8 | 8 | 0 |
| `erp_product` | 293 | 1 | 131 | 147 | 14 |
| `crm_customer` | 2,768 | 0 | 14 | 2,592 | 162 |
| `pos_sales` | 170,464 | 1,932 | 1,663 | 166,865 | 4 |
| `returns` | 3,380 | 106 | 0 | 3,274 (+3 late) | 0 |

No row is `OUTDATED` when the files are replayed in landing order. An independent query finds, per key,
the latest row with no REJECT: for every table it is the row silver holds, with the same values.

- **Late returns.** All three now load. `RETURN_ORDER_ORPHAN` goes from 39 to 36. One of them
  (RT2026120100015, 1 of the 2 units of SO00074844/2) now counts against a return of 3 Dec
  (RT2026120300079, 2 units), so `RETURN_QTY_EXCEEDS_SOLD` goes from 60 to 61. Before, the late return
  was never loaded and the 3 Dec return passed by mistake. In the end, 2,036 rows are rejected.
- **Reprocessing** a file changes nothing: every row comes out as `DUPLICATE` or `OUTDATED`, and its
  findings are replaced, not added (tested).
- **Speed:** the whole dataset loads in about 17 s (the 168,831-row history file in 14 s, a daily file
  in under 1 s). Three runs out of about eight right after a fresh replay took 100–160 s instead. The
  time went to the parallel read of the history file (87 s elapsed, 11 s of CPU). The same statement
  normally takes 1.1 s in parallel and 5.6 s serial, so `MAXDOP 1` is not the fix. To look at in the
  performance milestone (M5).
- **Dynamic SQL**, in one place: the table name is checked against a fixed list first, and every name in
  the SQL text is quoted or read from the catalog. A unit test checks both.
- A row rejected on a later day (for example a correction with an empty quantity) leaves silver's row as
  it was. The rejected value is in `dq_error`.

## Later changes

- [ADR 0029](0029-pipeline-wiring.md): The pipeline calls these procedures, in the order given above.
- [ADR 0040](0040-tuning-at-half-a-million-rows.md): The rule check now runs in parallel. The slow runs were
  studied: too little free memory on the laptop is the likely cause.
