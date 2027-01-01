# Architecture decision records

Short notes on decisions that shape the platform. One decision per file, numbered, never
renumbered. If you change your mind, write a new ADR that supersedes the old one and update
the old one's status. Copy [`0000-template.md`](0000-template.md) to start.

| # | Decision | Status |
| --- | --- | --- |
| 0001 | [Layered architecture: bronze, silver, gold, audit](0001-layered-architecture.md) | Proposed |
| 0002 | [Data root is a setting](0002-data-root-as-setting.md) | Proposed |
| 0003 | [Idempotent file loading and audit trail](0003-idempotent-file-loading-and-audit.md) | Accepted |
| 0004 | [SCD Type 2 for product and customer, Type 1 for store](0004-scd-type-2-for-product-and-customer.md) | Proposed |
| 0005 | [Bronze tables: one per file table, all text, lineage and drift on every row](0005-bronze-table-design.md) | Proposed |
| 0006 | [A file name already in Archive or Rejected: keep both, number the newcomer](0006-file-name-clash-in-archive-and-rejected.md) | Proposed |
| 0007 | [One run at a time: a SQL Server application lock](0007-run-lock-with-sp-getapplock.md) | Accepted |
| 0008 | [A run is one business date; a replay goes oldest first and stops at a failed day](0008-run-per-day-and-replay-order.md) | Accepted |
| 0009 | [Silver tables: current state, business key as primary key, rules as constraints](0009-silver-table-design.md) | Proposed |
| 0010 | [Cleaning rules: inline functions, a standard-value table, and one clean view per bronze table](0010-cleaning-rules.md) | Proposed |
| 0011 | [Dates: exactly three formats, day first, everything else rejected](0011-date-format-rule.md) | Proposed |
| 0012 | [Reject rules: one function per source, a rule catalogue, and orphans checked against silver](0012-reject-rules.md) | Proposed |
| 0013 | [Warning rules: the row loads, flagged; only rows that load are warned](0013-warning-rules.md) | Proposed |
| 0014 | [Logging rejected rows: one procedure per file and table, findings replaced on a re-run](0014-dq-error-logging.md) | Proposed |
| 0015 | [Silver load: one row per key, the latest landing date wins, every row counted once](0015-silver-load-duplicates-and-corrections.md) | Proposed |
| 0016 | [Reconciliation: rows received counted in bronze, explained by the silver load's own counts](0016-reconciliation.md) | Proposed |
| 0017 | [DQ score: the share of rows received that are fit to use, from the reconciliation counts](0017-dq-score.md) | Proposed |
| 0018 | [Testing the SQL rules: behaviour against SQL Server, completeness in CI](0018-testing-sql-rules.md) | Proposed |
| 0019 | [Date dimension: whole years sized from the data, yyyymmdd key, settings-independent values](0019-date-dimension.md) | Proposed |
| 0020 | [Store dimension: SCD Type 1 with a surrogate key, changes found by silver's row hash](0020-store-dimension-scd1.md) | Proposed |
| 0021 | [Product dimension: SCD Type 2 versions from the landing date, first version open to the past](0021-product-dimension-scd2.md) | Proposed |
| 0022 | [Customer dimension: SCD Type 2 for tier and address, inferred members for late-arriving customers](0022-customer-dimension-scd2-inferred-members.md) | Proposed |
| 0023 | [Sales fact: one row per order line, version keys, amounts stored, upsert by silver row hash](0023-sales-fact.md) | Proposed |
| 0024 | [Returns fact: one row per return line, keys of the returned sale line, returned value stored](0024-returns-fact.md) | Proposed |
| 0025 | [Walk-in sales: one fixed walk-in member (customer key -1) in the customer dimension](0025-walk-in-member.md) | Proposed |
| 0026 | [Incremental gold loads: a watermark on the silver run_id, moved with the load](0026-incremental-watermarks.md) | Proposed |
| 0027 | [Gold reconciliation: gold against silver per check per run, totals plus a line-by-line check](0027-gold-reconciliation.md) | Proposed |
| 0028 | [End-to-end test of a whole day: the real CLI, then silver and gold, committed like a real run](0028-end-to-end-day-test.md) | Proposed |
| 0029 | [One run does bronze, silver, gold and the checks; a failed step skips only what needs it](0029-pipeline-wiring.md) | Proposed |
| 0030 | [Power BI reads thin gold.vw_* views, one per table, plus pipeline-health views](0030-reporting-views.md) | Proposed |
| 0031 | [A SQL Server Agent job at 06:15 runs yesterday and catches up missed days](0031-agent-job.md) | Proposed |
| 0032 | [The pipeline sends its own e-mail alerts after each run, one per kind of problem](0032-email-alerts.md) | Proposed |
| 0033 | [A failure stops only what depends on it; the work left waits for the next run](0033-failure-containment.md) | Proposed |
| 0034 | [Reprocess a file from its archived copy; rebuild a month of gold from silver](0034-reprocess-file-rebuild-month.md) | Proposed |
| 0035 | [After a crash, the next run finds the unfinished dates and runs them again in order](0035-crash-recovery.md) | Proposed |
| 0036 | [A file whose name date is not its folder date is rejected](0036-file-date-is-folder-date.md) | Proposed |
| 0037 | [The expected-file calendar lives in the contracts and is copied to the database by every run](0037-expected-file-calendar.md) | Proposed |
| 0038 | [The large-data generator builds a clean model, then adds the measured problems](0038-large-data-generator.md) | Proposed |
| 0039 | [The benchmark replays the large dataset on a fresh database, three times, and judges the worst run](0039-benchmark-method.md) | Proposed |
| 0040 | [Tuning at 0.5M rows: parallel rule check, set-based bronze insert, less client memory; no columnstore](0040-tuning-at-half-a-million-rows.md) | Proposed |
| 0041 | [The Power BI model is a text project (PBIP/TMDL) over six views, with the brief's metrics as measures](0041-power-bi-model-as-text.md) | Proposed |
| 0042 | [One report page per business question, and last year compared like for like](0042-report-pages.md) | Proposed |
| 0043 | [Month to date and year to date end on the last chosen day with sales](0043-any-period.md) | Proposed |
| 0044 | [A pipeline-health page for operations, next to the data-trust page](0044-pipeline-health-page.md) | Proposed |
| 0045 | [One fixed role per region, filtered on the store](0045-region-roles.md) | Proposed |
| 0046 | [The report imports its data](0046-import-storage-mode.md) | Proposed |
| 0047 | [The architecture follows the brief's picture, with these differences, and is drawn as text](0047-differences-from-the-reference-architecture.md) | Proposed |

Decisions the brief will push you to make next (candidates for 0007+):

- Late-arriving customers: inferred member vs. re-pointing facts later
- Indexing for the 0.5M-row monthly query (columnstore vs. rowstore)
