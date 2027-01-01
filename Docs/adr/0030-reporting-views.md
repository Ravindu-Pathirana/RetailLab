# 0030. Power BI reads thin gold.vw_* views, one per table, plus pipeline-health views

- Status: Accepted
- Date: 2026-12-24

## Context

Brief 7.1: "Each question is answered in the report". Brief 7.2: "Monthly sales, order count, and average
order value match SQL queries". Brief 7.4: "A page shows last load time, failed runs, rejected rows by rule,
late files and data-quality scores". Brief 7.5 (later): a regional manager sees only their own region.

The report is built in M6. It needs a stable contract to point at: the gold tables carry load columns
(`source_row_hash`, run ids, timestamps) that the report does not need, and they will keep changing (M5
tuning, a columnstore, new columns).

## Options considered

1. **Power BI on the tables.** No extra objects. But every table change can break the report, and the
   load columns clutter the model.
2. **Wide, pre-joined views** (sales with store, product and customer names in one view). Easy to read.
   But this is a flat table, not a star. The model gets bigger. DAX time intelligence and row-level
   security work less well. Tier at the time of purchase depends on joining the right customer version.
3. **Thin views, one per fact and dimension**, keeping the star (keys only in the facts). Plus a few
   views for checks and pipeline health.

## Decision

Option 3, in `sql/gold/320_reporting_views.sql`.

**The star.** `vw_sales`, `vw_returns`, `vw_date`, `vw_store`, `vw_product`, `vw_customer`.
- Load columns are left out.
- `vw_sales.customer_id` is NULL for walk-ins (loyalty customers = distinct customer_id).
- `vw_returns.order_date_key` is there for the return rate (sold units from the first return date).
- `vw_customer.is_walk_in` marks key -1.
- A missing return reason shows as `Not given`.

**A check of the report.** `vw_monthly_sales`: net sales, order count and average order value per month,
region and store. It is also the monthly query timed in M5.

**Pipeline health.**
- `vw_pipeline_run`: last load, failed runs, rows rejected/warned counted once per row.
- `vw_rejected_rows`: per run, file and rule.
- `vw_dq_score`: with `is_latest`.
- `vw_file_arrival`: late files. Due = landing date + 1 day 07:00, when the 06:15 job must have loaded it.
- `vw_reconciliation` and `vw_gold_check`: so the trust page can show the balances.

**Rules.**
- Every view lists its columns: no `SELECT *` (unit test).
- Every view has a `### gold.vw_x` section in `Docs/data_dictionary.md` with exactly its columns (e2e
  test against SQL Server).
- Measures are DAX, with the brief's definitions, over the stored rounded amounts.

## Consequences

- A table can change without breaking the report, as long as its view returns the same columns. The
  tests catch a view that drifts from its documentation.
- **Real data:** the views answer the seven questions with the numbers proved layer by layer: net
  4,980,576.86 over 38 months; tiers; walk-in share 0.1454; return rate 4,411 / 108,643 units; Denver
  STR013 since 2026-11-30; 0 failed runs. `vw_monthly_sales` runs in 0.83 s warm at 166,865 lines. M5
  times it at 0.5 million.
- **Late files are judged against a fixed 07:00 next-day deadline in the view.** A replay of old days
  shows every file late, because that is when they were processed.
- **Missing files are not shown yet.** They need the expected-file calendar (Task 69), which can add a
  view of expected versus arrived.
- **Row-level security (M6) filters `vw_store.region`.** It flows to both facts through `store_key`.
- Health views read the audit schema from `gold`, so the report needs only one schema.

## Later changes

- [ADR 0037](0037-expected-file-calendar.md): The due time comes from the contracts, not from a fixed 07:00.
  `gold.vw_expected_file` also shows files that never came.
- [ADR 0045](0045-region-roles.md): The regional managers' roles are built, on the region of the store.
