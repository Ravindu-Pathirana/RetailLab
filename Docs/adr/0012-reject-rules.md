# 0012. Reject rules: one function per source, a rule catalogue, and orphans checked against silver

- Status: Proposed
- Date: 2026-12-17

## Context

The brief's data-quality table (requirement 3.1) says which rows must not reach the warehouse, "without
failing the whole load":

- rows without quantity or price;
- impossible values such as `-1` quantity;
- dates outside the three formats (Task 18);
- a sale for a store or product that doesn't exist;
- a product with an unknown category;
- a return for an order that never existed, or for more than was sold.

It also says what must be kept:

- walk-in sales (no customer);
- sales of customers the CRM hasn't sent yet (late-arriving customers);
- orders that land days after their order date (late-arriving orders);
- rows with a missing city, which are only a warning.

The cleaning (ADR 0010) and the date parser (ADR 0011) already turn every value they can't read into NULL.
The silver tables (ADR 0009) refuse non-standard values with CHECK constraints, so every such NULL must be
caught *before* the insert, with a reason, for `audit.dq_error` (Task 21) and for the reconciliation
"received = rejected + duplicates + new + updates" (Task 23).

## Options considered

1. **Where the rules live.**
   - (a) Inside each load procedure, as `WHERE` conditions.
   - (b) One inline table-valued function per bronze table, `silver.fn_reject_<table>(@file_id)`, returning
     one row per rule a row breaks.
2. **Naming the rules.** (a) Codes in the code only; (b) a catalogue table `audit.dq_rule` with source,
   column, severity and a description.
3. **One reason per row or every reason.** (a) The first rule broken; (b) every rule broken.
4. **Orphans.** (a) Foreign keys (refused in ADR 0009); (b) a lookup in the silver table as it is when
   the rule runs.
5. **"More than was sold".** (a) Each return on its own against the sold quantity; (b) all returns of
   the sale line together.

## Decision

1. **One function per bronze table** (1b), filtered on one file. The load procedure (Task 22) reads it
   twice: to write `audit.dq_error`, and to load only the rows with no reject. Any query can use it to
   show why a row was rejected. Each rule is one line of a `VALUES` table (code, column, raw value,
   broken?), so the rules read like a list, and adding a rule is one line.
2. **`audit.dq_rule` catalogue** (2b): 68 reject rules (69 until ADR 0013 made `STORE_CITY_MISSING` a
   warning), each with its source, the bronze column it looks at, a severity and a plain-English description, for the Power BI pipeline page ("rejects by rule", 7.4).
   A unit test keeps the catalogue and the functions in step.
3. **Every rule a row breaks is reported** (3b), each with the raw value as delivered. The row is
   rejected if it breaks at least one REJECT rule.
4. **Rule families, the same for every column:**
   - `_MISSING`: nothing was sent;
   - `_INVALID` / `_UNKNOWN`: something was sent but can't be read, is out of range, or isn't a known
     code;
   - `_NOT_POSITIVE` (quantity ≤ 0);
   - `_ORPHAN`;
   - `_EXCEEDS_SOLD`.

   Lengths are checked against the silver column widths (for example a code over 20 characters), so an
   unexpected value is a reject rather than a failed insert.
5. **Orphans are looked up in silver** (4b), as it is when the function runs. So within one business
   date, silver must load **stores → categories → products → customers → sales → returns**; for example,
   STR013 arrives in the store file of 30 Nov, the same day as its first sales. Keys are compared as
   `varchar(20)` so the lookup can use the silver primary key.
6. **What is kept, by design:**
   - an empty `customer_id` (walk-in);
   - a `customer_id` the CRM hasn't sent (no customer orphan rule; gold links it later);
   - a missing city, of a customer or a store (a warning, ADR 0013);
   - a missing return reason (a warning, ADR 0013).
7. **Returns are checked together** (5b): returns already in silver for the same sale line (other
   return ids) plus this file's **accepted** returns of that line up to this row may not exceed the
   quantity sold (corrected on 2026-12-17, see the last consequence). A
   correction of a return (same `return_id`) replaces the old quantity instead of adding to it. In the
   data, 63 sale lines are returned twice, once in the history and again in a daily file, often 1 unit
   each of a 1-unit line. Checked one by one, these would show more units returned than sold.
8. **A return whose sale is not there yet is rejected for now and re-checked later.** Three returns in
   the data (for `SO00074844` and `SO00074942`) land on 30 Nov and 1 Dec, but their sales are
   late-arriving orders that land on 2 and 3 Dec. Because the function looks at silver as it is when it
   runs, running it again on the earlier file accepts them. The silver load (Task 22) must therefore
   re-check rows rejected only as `RETURN_ORDER_ORPHAN` on later runs,
   so "late-arriving orders are loaded correctly whenever they arrive". Done by
   `silver.usp_recheck_late_returns` (ADR 0015): every run, only those rows, and only once their sale line
   is in silver.

## Consequences

Real data (all 28 files, loaded day by day in the order above):

| Rule | Rows | What they are |
| --- | --- | --- |
| `SALES_DATE_INVALID` | 545 | `12-03-26` ×140, `2026-02-30` ×139, `N/A` ×134, `31/31/2026` ×132 |
| `SALES_DATE_MISSING` | 133 | empty |
| `SALES_QTY_MISSING` | 579 | 576 in the history file, 3 in the daily files |
| `SALES_QTY_NOT_POSITIVE` | 318 | quantity `-1` |
| `SALES_PRICE_MISSING` | 354 | 351 + 3 |
| `SALES_STORE_ORPHAN` | 2 | `STR099` |
| `SALES_PRODUCT_ORPHAN` | 4 | `SKU-99999`, `SKU-12345`, `SKU-00000` |
| `PRODUCT_CATEGORY_ORPHAN` | 1 | `XXX` |
| `RETURN_DATE_INVALID` | 7 | `yesterday` |
| `RETURN_ORDER_ORPHAN` | 36 | 7 × `SO99999999`, 29 for sale lines that were themselves rejected (39 until the 3 late-arriving orders of decision 8 were re-checked, Task 22) |
| `RETURN_QTY_EXCEEDS_SOLD` | 61 | 7 more than sold on their own, 54 together with earlier accepted returns (66 before the fix of 2026-12-17; 60 before Task 22 loaded a late return, ADR 0015) |

The counts were confirmed by an independent Python count over the raw files.

- A return for a sale line that was itself rejected is rejected too. That's correct: the warehouse
  doesn't know that sale. Reprocessing a corrected sales file (M4) lets the return pass when it's
  re-checked.
- **Corrected on 2026-12-17.** At first, every positive quantity of the file counted in the running total
  of a sale line, including returns that were themselves rejected, and this ADR said "there is no such case
  in the data". There is: each `yesterday` return (`RTyyyymmdd9003`) follows a return of the same line
  that is too big (`…9002`, 6–7 units), so 7 returns got `RETURN_QTY_EXCEEDS_SOLD` as a second reason
  (found while logging rejects in Task 21, ADR 0014). Now only accepted returns count. Whether a return is
  accepted depends on the returns before it, so `fn_reject_returns` builds the total row by row (a
  recursive CTE). It is the one multi-statement function of the rule set: the checks go into an indexed
  table variable once, because as an inline function the recursion recomputed them at every step (6
  minutes instead of 27 s for the real data). `RETURN_QTY_EXCEEDS_SOLD` went from 66 to 60 rows; the rows
  rejected are the same, since the 6 returns that changed are rejected for their date anyway.
  Three properties of the running total, each with an e2e test:
  - **It starts from earlier days**, not from zero: from the returns silver already holds for the sale
    line (returns accepted from earlier files). Rejected returns never reach silver, so they count for
    nothing there either.
  - **File order is `source_row_num`**, the row number saved at load. It is part of the bronze primary key
    (`file_id, source_row_num`), so there are no ties and the result is the same on every run.
  - **No limit of 100 returns.** SQL Server stops a recursive CTE after 100 levels by default. The
    recursion here is one level per return of the same sale line in the same file (it starts again at
    every line), and the statement has `OPTION (MAXRECURSION 0)`. That hint is refused inside an inline
    function or a view, but allowed in a multi-statement function. 150 returns of one line are tested.
- Rule lookups cost little: the 168,831-line history file is checked in 2.4 s. The whole dataset,
  checked and loaded day by day, takes about 13 s.
- A new rule means one line in the function plus one row in the catalogue. The unit test fails if
  either is missing.
