# 0020. Store dimension: SCD Type 1 with a surrogate key, changes found by silver's row hash

- Status: Proposed
- Date: 2026-12-18

## Context

Requirement 4.3, "Overwrite store changes": "A store rename shows the new name everywhere." ADR 0004 already
chose Type 1 for stores and Type 2 for products and customers. This ADR records how the Type 1 dimension is
built and loaded.

Other needs that touch the store dimension:

- 4.6, "Each daily run processes only new and changed data."
- 7.5, "A regional manager sees only their own region": `region` is the column the report filters on.
- Business questions 1 (by region and store) and 6 ("How has the new Denver store performed since its
  opening day?"): `open_date` must be there.

The data: the store master is a full snapshot (12 stores on 27 Nov, 13 on 30 Nov). On 30 Nov STR005 is
renamed ("BrightMart Atlanta" to "BrightMart Atlanta Midtown") and STR013 Denver is new. 11 stores come again
unchanged. Silver already keeps one current row per store, with a persisted `row_hash` over name, city, state,
region and open date (ADR 0009).

## Options considered

1. **Key.**
   - (a) The business key `store_code` as the key.
   - (b) A surrogate `store_key` (IDENTITY) plus a unique `store_code`.
2. **Finding changes.**
   - (a) Overwrite every store on every run.
   - (b) Compare each column with silver.
   - (c) Compare silver's `row_hash` with the hash copied into the dimension last time.
   - (d) A watermark on silver's `updated_at`.
3. **A store missing from a later store master.** (a) Delete it. (b) Keep it.
4. **An "unknown store" member** for sales whose store is not known yet.
5. **Statement.** (a) `MERGE`. (b) `UPDATE` then `INSERT` in one transaction.

## Decision

- **Key: 1(b), a surrogate key.** All dimensions work the same way, and the product and customer
  dimensions need one anyway (Type 2: one business key, many rows). Facts store a small int. A change of
  store code in the source would not reach the facts.
- **Changes: 2(c), the row hash.** `gold.usp_load_dim_store @run_id` updates a store only when
  `silver.store.row_hash` differs from `gold.dim_store.source_row_hash`, and inserts store codes it does not
  have yet. The hash is binary, so a change of case counts too. Overwriting everything (2a) would mark all
  stores as changed every day and break 4.6. A column-by-column compare (2b) needs NULL handling and could
  drift from the columns silver hashes. A watermark (2d) adds state for 13 rows; watermarks are for the facts
  (incremental load task).
- **Missing stores: 3(b), never deleted.** Silver keeps them, and old sales still need their store.
- **No unknown member (4).** Silver rejects a sale whose store is not in `silver.store`
  (`SALES_STORE_ORPHAN`, ADR 0012), and each day's stores load before its sales. So the gold load always
  finds the store. The facts will reference `dim_store` with a foreign key.
- **Statement: 5(b).** `UPDATE` then `INSERT`, in one transaction, with `@@ROWCOUNT` for the counts. It is
  easier to read than `MERGE` and avoids its known problems.
- Every row records the run that added it (`inserted_run_id`) and the run that last changed it
  (`updated_run_id`), with times.

## Consequences

- A store that moves region takes all its sales with it, old ones too. That is what Type 1 means here,
  and it is what the brief asks for stores. If the business ever needs sales by the region at the time of
  sale, the store becomes Type 2.
- `gold.usp_load_dim_store` must run in every run after the silver load and before the facts (pipeline
  wiring, Task 67). It returns the stores inserted and updated, for the step log.
- e2e cleanup (`test_db`) deletes the dimension rows of a test run before the run itself.
- Real data: 12 stores inserted on 27 Nov; on 30 Nov 1 inserted (Denver) and 1 updated (STR005, same
  key); 0 changes on the other 6 days.
