# 0027. Gold reconciliation: gold against silver per check per run, totals plus a line-by-line check

- Status: Accepted
- Date: 2026-12-23

## Context

Requirement 4.7: "Total net sales in the warehouse equal the cleaned data to the cent." The brief also lists
"data-quality and reconciliation queries" as a deliverable, and the alerts (5.x) need something to check after
each run.

The warehouse is `gold.fact_sales` / `gold.fact_returns`; the cleaned data is `silver.sales_line` /
`silver.return_line`. `audit.reconciliation` (ADR 0016) already balances each source from bronze to silver.
Nothing yet checks the step from silver to gold.

Gold copies net sales from silver (ADR 0023), so a difference can only come from gold losing, doubling or not
updating lines: a load that stopped half-way, a wrong load order, a hand fix, or a bug in a later change.

## Options considered

1. **Shape.**
   - (a) A query in the docs only.
   - (b) A view that compares live.
   - (c) A procedure that stores the result per run in an audit table, plus views.
2. **What is compared.** (a) Total net sales only. (b) Several totals (lines, units, net sales, walk-in net
   sales, returned value). (c) Totals plus a line-by-line check.
3. **Scope.** (a) Only the run's rows. (b) The whole warehouse against the whole cleaned data.

## Decision

- **1(c), `audit.usp_reconcile_gold @run_id, @checks_failed OUT` writes `audit.gold_reconciliation`**: one
  row per check per run, with the silver value, the gold value, the difference and `is_balanced`. Like
  `usp_reconcile_run`, it replaces the run's rows if called again. Stored results are an audit trail ("was gold
  right after the run of 2 Dec?"), and `@checks_failed` is what the run's alert needs (Task 67). The views make
  it easy to read: `audit.v_gold_reconciliation` (checks with the run's date and status) and
  `audit.v_sales_reconciliation_by_month` (lines and net sales per order month, live, to find where a
  difference is).
- **2(c), totals plus line by line.** The totals are what the brief asks for and what a reader understands.
  But two lines wrong by +0.01 and −0.01 give equal totals, so `sales_lines_not_matching` and
  `returns_lines_not_matching` count lines missing on either side or with a different quantity, amount,
  walk-in flag or row hash. The row hash also catches a correction that changes no amount (such as the payment
  method). The returned value in silver is recomputed from silver alone with the brief's definition, so gold's
  own arithmetic is checked too. The walk-in check covers 4.5.
- **3(b), the whole warehouse.** "Total net sales … equal … to the cent" is a statement about everything,
  and a run-only check would miss damage to older rows. It takes about 0.13 s on the real data (166,865 lines);
  at 0.5M lines it will be measured in M5.
- Counts and amounts share one `decimal(18,2)` value column, so one table holds every check, and a new check
  is a new row, not a new column.

## Consequences

- The procedure lives in `sql/gold/330_reconciliation.sql` (it reads gold, and audit builds first); the table
  is in `sql/audit/010_audit_tables.sql`.
- Run order at the end of a run: gold loads, then `audit.usp_reconcile_gold`, then the alert if
  `@checks_failed > 0` (Task 67).
- e2e cleanup deletes `audit.gold_reconciliation` by run.
- Real data: reconciled after each of the 8 days, 0 checks failed every time. After the last day: 166,865 lines,
  286,295 units, net sales 4,980,576.86, walk-in net sales 724,108.79, 3,277 returns, 4,411 units returned,
  returned value 73,810.68, in both silver and gold; 38 order months (Nov 2023 – Dec 2026), all balanced.

## Later changes

- [ADR 0029](0029-pipeline-wiring.md): The pipeline runs this check after every gold load. A difference makes the
  run FAILED.
- [ADR 0039](0039-benchmark-method.md): Measured at 0.5 million lines: all three checks together take 0.7 to 1.2 s
  after the history load.
