# 0025. Walk-in sales: one fixed walk-in member (customer key -1) in the customer dimension

- Status: Proposed
- Date: 2026-12-23

## Context

Requirement 4.5: "Sales without a customer are kept and reported as walk-in." The brief's metric:
walk-in share = net sales of lines with no customer_id ÷ total net sales. The business questions ask what share
of sales is walk-in, and what loyalty customers buy (sales by loyalty tier).

Until now (ADR 0023, decision 3) a walk-in line had `is_walk_in = 1` and an empty `customer_key`. That kept the
sales in every total, but:

- a report joining sales to customers drops or blanks 15% of the lines (an inner join loses them; Power BI
  shows "(Blank)");
- "sales by loyalty tier" has no walk-in row;
- 4.4 asks that "no sale points to an unknown customer", and an empty key is hard to tell apart from a missing
  one.

## Options considered

1. **How a walk-in sale is shown.**
   - (a) Keep `customer_key` empty; Power BI labels the blank.
   - (b) One walk-in member row in `gold.dim_customer`; every walk-in line points at it.
   - (c) A separate "customer type" dimension.
2. **Its key.** (a) Whatever IDENTITY gives it. (b) A fixed key, -1.
3. **Who creates it.** (a) The build script. (b) The customer load, on its first run.
4. **Its business key.** (a) A normal id (`WALK-IN`), protected by a CHECK. (b) An id silver can never
   contain.

## Decision

- **1(b), one walk-in member.** A walk-in sale is a sale to "a customer we don't know", which is exactly what a
  dimension member says. Every fact row then has a customer key (both facts' `customer_key` is NOT NULL now),
  joins never lose walk-in sales, and its tier `Walk-in` makes "sales by loyalty tier" show walk-in sales as
  their own row without any report logic. The `is_walk_in` flag stays on the facts for the walk-in share. (c)
  would add a dimension for one yes/no value.
- **2(b), key -1.** The usual convention for a special member: the same in every database and every rebuild,
  easy to recognise in a query, never a real IDENTITY value (`SET IDENTITY_INSERT` does not move the seed).
  The facts' CHECK ties both ways: `is_walk_in = 1` ⇔ `customer_key = -1`.
- **3(b), the load adds it.** Every gold row records the run that wrote it (`inserted_run_id`, NOT NULL, FK
  to `audit.etl_run`), and the build has no run. `gold.usp_load_dim_customer` adds it in step 0 when it is
  missing. It is not counted in the load's outputs (they count CRM customers). A fact load that finds no
  walk-in member stops with error 50102 ("load dim_customer first"), like any missing dimension row.
- **4(a), `WALK-IN`, reserved by a CHECK.** The fact load finds the member like any customer
  (`ISNULL(customer_id, 'WALK-IN')`, valid on every date). The member's values are fixed by
  `CK_gold_dim_customer_walk_in`, and no other row may use its id or the tier `Walk-in`. So if the CRM ever
  sends a customer `WALK-IN`, or a sale uses that id, the load stops with a constraint error instead of mixing a
  real customer into walk-in sales. Real CRM ids are `C` + 6 digits, so this never happens with the data.
  (b) would need an odd id (a leading space) that shows in every report.
- Upgrade blocks change `customer_key` to NOT NULL and replace the walk-in CHECK in databases built before this
  task; they refuse to run while a fact row still has an empty key (both databases' facts were empty).

## Consequences

- `gold.dim_customer` has one extra row; counts of "customers" exclude `customer_key = -1`.
- ADR 0023's decision 3 (empty key until Task 32) is replaced by this one; `fact_returns` copies the key from
  the sale line, so walk-in returns point at the member too.
- Real data: the member is made by the first run; all 24,675 walk-in lines and 479 walk-in returns point at
  it; walk-in net sales 724,108.79 = silver, walk-in share 14.54%; sales by tier: Bronze 2,311,692.05, Silver
  1,215,022.71, Gold 549,433.69, Platinum 180,319.62, Walk-in 724,108.79; 0 lines point at an unknown customer
  once all days are loaded.
