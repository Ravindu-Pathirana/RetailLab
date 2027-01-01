# 0044. A pipeline-health page for operations, next to the data-trust page

- Status: Accepted
- Date: 2026-12-28

## Context

Brief 7.4: "A page shows last load time, failed runs, rejected rows by rule, late files and data-quality scores."
Page 7 ([ADR 0042](0042-report-pages.md)) answers a manager's question, "can we trust today's numbers". It shows no
failed runs, no file that is late or never came, and no history of the scores.

## Options considered

1. **Add it all to page 7.** One page, but too full, and it mixes two readers.
2. **A page of its own for the person who runs the pipeline.**

For late files:

1. **`is_late` of the files that arrived.** A file that never came would not be on the page.
2. **The expected-file calendar** (`gold.vw_expected_file`, [ADR 0037](0037-expected-file-calendar.md)): one row per
   day and source, so a missing file has a row too.

## Decision

Option 2 for both. Page 9 reads the four health tables and one new table, `Expected files`. Like the others it is not
joined to the star.

- **`Failed runs`** counts every failed run, also one that a later run repaired: the history stays visible.
- **`Dates still failed`** counts the dates with a failed daily run and no successful one. 0 means nothing to do.
- **`Files late` and `Files missing`** are separate: a late file is in the report, a missing one is not.
- **`Rows rejected by rule`** leaves the warnings out: those rows were loaded.
- **`Score by date`** takes the newest run of each source on a date. The other score measures show the latest score only.

## Consequences

- The page is as new as the last refresh. A run that fails after it is reported by the alert e-mail, not by the page.
- `Hours late` of a missing file counts until the last refresh.
- A replay of old days shows every file as late, because it was loaded long after its due time. In daily use the
  06:15 job loads them before 07:00, and they are on time.
- A row that breaks two rules is counted under both, so the rules do not add up to the rejected rows.
- Tests: on the fixture days one failure that was repaired, one that was not, and six missing files; on the real data
  all figures equal SQL.
