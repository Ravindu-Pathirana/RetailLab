# 0026. Incremental gold loads: a watermark on the silver run_id, moved with the load

- Status: Proposed
- Date: 2026-12-23

## Context

Requirement 4.6: "Each daily run processes only new and changed data." Requirement 4.4: corrected order lines
show the new quantity in a single row, and late-arriving data is loaded correctly whenever it arrives.

Until now `gold.usp_load_fact_sales` and `gold.usp_load_fact_returns` compared **every** silver row with gold
on every run (166,865 sale lines to find a few hundred new ones), and the customer load read every sale line
to look for late customers. That is fine for 8 days of data but not for the 0.5M-row test (M5) or a year of
daily runs.

`audit.watermark` already existed (Task 5), planned as "silver rows with `file_id` > mark" (ADR 0009), but
nothing used it yet. While building this task I found that a `file_id` mark **loses data**: a late return
(RETURN_ORDER_ORPHAN, loaded by `silver.usp_recheck_late_returns` once its sale arrives) is inserted with the
`file_id` of its old file. That file is below the mark by then, so the return would never reach gold. The real
data has 3 such returns (files of 30 Nov and 1 Dec, loaded on 2 and 3 Dec).

## Options considered

1. **What the mark is.**
   - (a) `file_id` (the original plan).
   - (b) The silver `run_id`: every silver row keeps the run that last inserted or updated it.
   - (c) A `rowversion` column added to every silver table.
   - (d) A timestamp such as `updated_at`.
2. **Which loads use it.** (a) Every gold load. (b) The loads that read the big silver tables (sales and returns).
3. **When the mark moves.** (a) In a separate step after the load. (b) In the same transaction as the load.

## Decision

- **1(b), the silver `run_id`.** `silver.usp_load_table` stamps `run_id` on every row it inserts or updates,
  and the late-return re-check runs under the current run. So "rows with `run_id` > mark" is exactly the set of
  new and changed rows: new lines, corrections (an update restamps the row) and late returns. Run ids only grow,
  and the pipeline lock (ADR 0007) means one run at a time. (a) loses late returns, as above. (c) would work too,
  but means a new column on six tables, and its value means nothing to a reader; a run id can be looked up in
  `audit.etl_run`. (d) depends on clocks and on every writer setting it.
- **2(b), the sales and returns side.** The watermark is used by `usp_load_fact_sales`, `usp_load_fact_returns`
  (returns written since the mark, **and** returns whose sale line was written since then, because a corrected
  sale changes its returns' value) and the placeholder step of `usp_load_dim_customer` (sale lines for late
  customers). The dimensions' own sources (13 stores, 8 categories, 147 products, about 2,600 customers) are
  still compared in full: a few milliseconds. A full compare also repairs itself, and the category's Type 1
  change would need extra logic for a watermark. They still write only the changed rows.
- **3(b), in the same transaction.** `audit.usp_move_watermark` is called just before each load's COMMIT. If a
  load fails, its writes and its mark roll back together, and the next run reads the same rows again. Rows are
  then only ever skipped after they were written.
- Guards:
  - A run older than the mark is refused (50013): its rows were loaded already.
  - `usp_load_fact_returns` refuses to run until `usp_load_fact_sales` has loaded the same run (50113), so a
    corrected sale line is in gold before its returns are recalculated.
- Each load returns `@rows_read`, and `audit.watermark` keeps the run, its landing date and the rows read, so
  the "only new and changed data" claim can be checked after every run.
- Reading a row is not writing it: a line silver writes again with the same values is read, compared by row
  hash, and not written.

## Consequences

- `audit.watermark` changed: `last_file_id` dropped; `last_run_id`, `last_landing_date` and the new `rows_read`
  are required (upgrade block; the table was empty). New indexes on `silver.sales_line (run_id)` and
  `silver.return_line (run_id)`.
- Anything that writes silver must stamp its run, as `usp_load_table` does. A hand-made fix to silver without a
  new `run_id` is invisible to gold. To load a fact again from scratch, delete its watermark row.
- The gold load order per run stays: `dim_date`, `dim_store`, `dim_product`, `dim_customer`, `fact_sales`,
  `fact_returns` (pipeline wiring, Task 67).
- e2e tests that change silver by hand now stamp a newer run, like the real silver load; the teardown deletes
  watermark rows before their runs.
- Real data: after Day 0 each run reads only its own rows. The sales fact reads 282, 243, 148, 188 (184 new + 4
  corrections), 178, 237 and 329 lines of about 166,000, in about 0.09 s instead of 0.2-0.7 s. The returns fact
  reads 70-78 lines a day, the customer placeholder step 127-285. The 3 late returns are loaded on the day
  their sale arrives. Totals are unchanged: 166,865 lines, net sales 4,980,576.86; 3,277 returns, 73,810.68.
