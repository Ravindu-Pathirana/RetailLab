# 0023. Sales fact: one row per order line, version keys, amounts stored, upsert by silver row hash

- Status: Accepted
- Date: 2026-12-18

## Context

Requirement 4.1: "Sales (one row per order line) and returns facts, with date, store, product and customer
dimensions; the grain of each fact is documented." Requirement 4.7: "Total net sales in the warehouse equal
the cleaned data to the cent." The metric definitions fix the amounts: net sales per line =
quantity × unit_price × (1 − discount rate), rounded to the cent per line, half away from zero, totals sum the
rounded lines, returns are not deducted; cost of sales = quantity × unit cost of the product version valid on
the order date; gross margin = net sales − cost of sales; "sold below cost" = net sales lower than cost.

Already built: `silver.sales_line` (one row per order line, corrections applied, `net_sales` as a persisted
computed column with the brief's rounding, `row_hash`) and the four dimensions (ADR 0019-0022), whose
versions never start in the past, so a sale's version can be looked up once when the sale is loaded.

Later tasks build on this one: the walk-in member (Task 32), the watermark for incremental loads (Task 33), the
reconciliation query (Task 34) and the 0.5M-row tuning (M5).

## Options considered

1. **Amounts.**
   - (a) Store only quantity, price, discount and keys; compute amounts in views or Power BI.
   - (b) Store the amounts in the fact.
2. **Net sales.** (a) Compute again in gold. (b) Copy `silver.sales_line.net_sales`.
3. **Walk-in sales until Task 32.** (a) Leave them out. (b) `customer_key` NULL with an `is_walk_in` flag.
4. **A sale whose dimension row is missing.** (a) Inner join: the line is silently not loaded. (b) An "unknown"
   key. (c) Stop the load with an error.
5. **Load.** (a) Truncate and reload every run. (b) Upsert: insert new lines, update lines whose silver
   `row_hash` changed.
6. **Physical design.** (a) Clustered primary key on (order_id, line_number). (b) Clustered on `date_key`,
   primary key nonclustered. (c) Clustered columnstore.

## Decision

- **1(b), amounts stored.** The brief wants the same numbers in SQL, Power BI and reconciliation. Stored
  amounts are computed once, by one statement, and Power BI only sums them. CHECK constraints keep them
  consistent (gross − discount = net, cost = quantity × unit cost, margin = net − cost, the below-cost flag).
- **2(b), net sales copied from silver.** The rounding rule lives in one place (`silver.sales_line.net_sales`,
  `ROUND` on a decimal, which rounds half away from zero). Gold cannot drift from it, and the reconciliation
  (Task 34) then checks what can go wrong in gold: lines lost, doubled or stale.
- **3(b).** Walk-in sales are 15% of the lines and must count in every total (4.7). `is_walk_in = 1`,
  `customer_key` NULL for now; Task 32 adds the walk-in member and fills the key. A CHECK forbids a walk-in
  line with a customer.
- **4(c), stop with an error (50102)** that counts the lines without a date, store, product or customer row and
  says which dimensions to load first. Dropping lines would break 4.7 quietly. An "unknown" key would hide a
  wrong load order. Silver already rejects orphan stores and products, and late customers have placeholders
  (ADR 0022), so with the dimensions loaded first this never happens.
- **5(b), upsert.** Reloading 166,865 lines every day would break 4.6 ("each daily run processes only new and
  changed data") and lose the `inserted_run_id` lineage. A corrected line is found by its silver `row_hash` and
  updated in place, keys included (a corrected order date moves to that day's versions): "corrected order
  lines show the new quantity in a single row". For now every silver line is compared (0.2-0.5 s per day on
  the real data); Task 33 adds the watermark so only lines loaded since the last run are read.
- **6(b), clustered on `date_key`** as a starting point: report queries filter and group by period. The
  primary key (order_id, line_number) is nonclustered. M5 measures this against a clustered columnstore at
  0.5M rows.
- `payment_method` stays on the fact (degenerate attribute, four values) instead of a one-column dimension.

## Consequences

- The gold load order per run is fixed: `dim_date`, `dim_store`, `dim_product`, `dim_customer`, then
  `fact_sales` (pipeline wiring, Task 67).
- Facts are never deleted. A line removed from silver (which never happens: silver never deletes) would stay.
- e2e cleanup deletes the fact rows of all test runs before any dimension row: a fact of an older run can point
  at a version made by a newer run.
- Real data: 166,865 lines, net sales 4,980,576.86 = silver to the cent; 24,675 walk-in lines; 4 corrections
  updated in place on 1 Dec; every line uses the product and customer version valid on its order date. Day 0
  loads 165,264 lines in 3-7 s, a daily run in 0.2-0.7 s.

## Later changes

- [ADR 0025](0025-walk-in-member.md): Replaces decision 3(b): a walk-in line points to the walk-in member (key -1),
  and `customer_key` is never empty.
- [ADR 0026](0026-incremental-watermarks.md): The load reads only the sale lines written since its last run.
- [ADR 0040](0040-tuning-at-half-a-million-rows.md): A columnstore index was measured at 0.5 million lines and
  rejected. The table stays clustered on `date_key`.
