# 0004. SCD Type 2 for product and customer, Type 1 for store

- Status: Accepted
- Date: 2026-12-07

## Context

The brief asks that sales before and after a product's price or category change point to
different product versions (margin by category for products that moved), that sales by loyalty
tier show the tier at the time of purchase, and that a store rename shows the new name everywhere.
History starts at Day 0 (2026-11-27): sales dated earlier link to the Day 0 version, and we must
not invent earlier history.

## Options considered

1. **Type 1 everywhere** (overwrite). Simple, but loses the price/category/tier at time of sale.
2. **Type 2 for product and customer, Type 1 for store.** Matches the brief's wording directly.
3. **Snapshot the attributes onto the fact** (e.g. store tier and unit cost on each sale line).
   Works for a few attributes but bloats the fact and duplicates logic.

## Decision

Option 2.

- `gold.dim_product` and `gold.dim_customer` get a surrogate key, the business key, tracked
  attributes, `valid_from`, `valid_to` (`9999-12-31` when current), `is_current` and a `row_hash`
  over the tracked attributes to detect changes.
- The Day 0 extract is the first known version of each product and customer. The brief is
  explicit: "sales dated before Day 0 link to that version. Do not invent earlier history."
  So the first version's `valid_from` is a low sentinel such as `1900-01-01` (or the first day
  in `dim_date`), not 2026-11-27, and three years of history sales find the Day 0 version.
  No earlier versions are created.
- Fact rows look up the version where `order_date` is between `valid_from` and `valid_to`.
- Cost of sales uses the `Unit Cost` of that product version (brief, metric definitions).
- `gold.dim_store` is Type 1: a rename overwrites the name in place.

Tracked attributes, first guess:
- product: product name, category, unit cost, list price, is active
- customer: loyalty tier, city, state (email/phone changes probably Type 1; decide after profiling)

## Consequences

- Late-arriving customers (sale before CRM record) need a separate decision: an inferred member
  that gets filled in later, or an "unknown" key that is re-pointed. See a future ADR.
- A change arriving with an `updated_at` earlier than the current version (out of order) needs a
  rule. Not handled yet.
- Every query must join on the surrogate key, never on SKU/customer_id alone.

## Later changes

- [ADR 0015](0015-silver-load-duplicates-and-corrections.md): Data that arrives out of order: the latest landing
  date wins, and an older row changes nothing.
- [ADR 0021](0021-product-dimension-scd2.md): Products: every attribute makes a new version. A change is found with
  silver's row hash.
- [ADR 0022](0022-customer-dimension-scd2-inferred-members.md): Customers: tier, city and state make a new version,
  and names are overwritten. E-mail and phone are not in gold. The columns are compared directly, without a hash. A
  customer who arrives late gets a placeholder that is filled in later.
