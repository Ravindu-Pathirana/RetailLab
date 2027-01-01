# 0028. End-to-end test of a whole day: the real CLI, then silver and gold, committed like a real run

- Status: Accepted
- Date: 2026-12-24

## Context

Brief 8.3: "at least one test runs a full day end to end against a test database. It may run locally;
running it in CI is a Stretch goal." `tests/e2e/test_one_day.py` already ran Day 0 and Day 1 through
`python -m brightmart run` against `RetailDW_Test`, but the CLI stops at bronze: silver, gold and the checks
are separate procedures, and wiring them into `pipeline.run` is Task 67. The other e2e tests check one
procedure each, inside a transaction that is rolled back, or replay the real dataset (171,000 rows, 40 s to
several minutes) where a single wrong row is hard to see.

Constraints: the test database is shared by every e2e test, so whatever the test writes must be gone
afterwards; CI has no SQL Server (it only collects the e2e tests).

## Options considered

1. Wait for Task 67 and test the wired pipeline only: the brief's row stays unmet until then, and Task 67
   would have no test to show it changed nothing.
2. A new test on the real dataset: realistic, but slow, and the expected numbers (thousands of rows) do not
   say which messy value went where.
3. Extend `test_one_day.py`: after each CLI run, a helper `_silver_and_gold` calls the procedures in the
   pipeline's order (silver per source, recheck late returns, calendar, stores, products, customers, sales,
   returns, silver reconciliation, DQ score, gold reconciliation), commits like a real run, and the test
   checks every layer on the small hand-made files, row by row.

## Decision

Option 3. The test works on the fixture files (every source, 28 rows, each messy value placed on purpose),
so every expected value can be worked out by hand and is written in the test with the reason beside it.
The helper calls the same procedures and the same conftest helpers as the other e2e tests; Task 67 deletes
it and the CLI alone must give the same results.

Each run is committed (as the pipeline will), not rolled back: the next CLI run is a separate connection
and must see the previous day. The shared `test_db` fixture therefore now also deletes silver rows by run
and file, and a `calendar_kept` fixture removes the calendar days the gold load added (dim_date has no run
column).

## Consequences

- One test, about 2 s, shows a whole day from Landing to gold: files archived or rejected, bronze = files,
  rejects and warnings with their raw value, every source balanced, the correction updated in place, the
  tier change kept as a second customer version, walk-in sales on key -1, gold = silver on all 9 checks,
  and a rerun or re-sent file changing nothing in any layer (watermarks read 0 rows).
- The fixture CRM `updated_at` values were date-only (`2026-11-01`), unlike the real data
  (`2024-05-26T14:33:41`), and silver would have rejected every customer; they now use the real format.
  The Day 1 return reason is now ` wrong item` (messy spelling of a standard reason) so a daily return
  reaches gold; RT002 still covers the rejected return.
- Any later e2e test that commits can rely on `test_db` to clean silver as well.
- Still local only: running it in CI needs a SQL Server service container (Stretch goal, not done).

## Later changes

- [ADR 0029](0029-pipeline-wiring.md): The run itself now does silver, gold and the checks. The helper
  `_silver_and_gold` is gone, and the test runs only the command line, with the same expected results.
