# 0024. Returns fact: one row per return line, keys of the returned sale line, returned value stored

- Status: Accepted
- Date: 2026-12-18

## Context

Requirement 4.1: "Sales (one row per order line) and returns facts, with date, store, product and customer
dimensions; the grain of each fact is documented." The brief's metric definitions:

- Returned value = returned quantity × the original line's net sales per unit, rounded to the cent.
- Return rate = returned quantity ÷ sold quantity, measured only from the first date in the return's history,
  because returns cover one year and sales cover three.

Business question 5 asks which reasons, categories and stores drive returns. The current reporting problem says
"Returns are never joined to the sales they belong to."

Already built: `silver.return_line` (one row per `return_id`, the returned sale line as `order_id` +
`line_number`, only returns of known sale lines and never more than was sold, late returns loaded once their sale
arrives, ADR 0012/0015) and `gold.fact_sales` (ADR 0023). A return file has no store, product or customer of
its own.

## Options considered

1. **Store, product and customer of a return.**
   - (a) Copy the keys of the returned sale line from `gold.fact_sales` (the versions valid on the order date).
   - (b) Look up the versions valid on the return date.
   - (c) No keys: reach them only through the sale line.
2. **Link to the sale.** (a) `order_id` + `line_number` with a foreign key to `gold.fact_sales`. (b) No
   foreign key.
3. **Returned value.**
   - (a) Compute in Power BI.
   - (b) Store it: `ROUND(quantity × sale net_sales / sale quantity, 2)`, multiplying before dividing.
   - (c) Store it, but round the per-unit value first: `quantity × ROUND(net_sales / sold quantity, 2)`.
4. **A corrected sale line.** (a) Leave its returns as they were. (b) Update them too.
5. **A return whose sale line is not in gold.** (a) Skip it. (b) Stop with an error.

## Decision

- **1(a), keys copied from the sale line.** A return undoes part of a sale, so it belongs to the same store,
  the same product version (category, cost) and the same customer version (tier) as that sale. Returns by
  category or tier then group like the sales they undo, and the return rate per category compares like with
  like. The return date is still the `date_key`: returns are reported by the day they happen.
- **2(a), foreign key to `gold.fact_sales`.** Returns are joined to their sale in the warehouse; a return of a
  sale line gold does not have cannot be stored.
- **3(b), stored, multiply before dividing.** One rounding, at the end, as the brief says. Returning the whole
  line gives back exactly its net sales (2,485 whole-line returns in the data, all equal). Rounding the unit
  value first (c) would drift: 3 of 4 units of a line with net sales 8.50 is 6.375 → 6.38, not 3 × 2.13 =
  6.39. `ROUND` on a decimal rounds half away from zero, like net sales. Stored, so SQL and Power BI agree.
- **4(b), update them.** The row keeps `sale_row_hash`, the sale line's `source_row_hash` when copied. When the
  sale is corrected, the hash differs and the return is recalculated with the new net sales per unit and the
  new versions. The data has no return of a corrected sale line, so this is covered by an e2e test only.
- **5(b), stop with error 50112**, which counts returns without their sale line or return date and says to load
  `gold.dim_date` and `gold.fact_sales` first. Silver already holds only returns of known sale lines, so this
  only happens with a wrong load order. Skipping would lose returns quietly.
- Load like `fact_sales` (ADR 0023): insert new return lines, update changed ones in place (silver `row_hash`
  or sale line changed), one transaction, never delete. Task 33 adds the watermark.
- `reason` stays on the fact (five values, empty if not given) instead of a one-column dimension. Clustered on
  `date_key`, like `fact_sales`.
- The return rate stays a report measure (query in `sql/README.md`), not a stored column: it is a ratio of
  sums over a period.

## Consequences

- Gold load order per run: `dim_date`, `dim_store`, `dim_product`, `dim_customer`, `fact_sales`,
  `fact_returns` (pipeline wiring, Task 67).
- A return can be dated before a change of its product or customer: it still shows the version of the sale.
- e2e cleanup deletes the returns of all test runs before any sale line (a return of a newer run points at a
  sale line of an older one).
- Real data: 3,277 return lines, 4,411 units, returned value 73,810.68 = recomputed from silver; 479 returns of
  walk-in sales; 3 late returns loaded on the day their sale line arrived; return rate 4.06% since the first
  return (29 Nov 2025). Day 0 loads 2,761 lines in about 5 s, a daily run in 0.05-0.2 s.

## Later changes

- [ADR 0026](0026-incremental-watermarks.md): The load reads only new and changed returns, and returns whose sale
  line changed.
