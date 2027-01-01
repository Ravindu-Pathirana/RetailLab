# 0001. Layered architecture: bronze, silver, gold, plus audit

- Status: Accepted
- Date: 2026-12-07

## Context

Five messy source feeds arrive as files. The brief asks that no row disappears silently, that
anything downstream can be rebuilt without asking for files again, and that Power BI reads a
trusted star schema. We also need to show what ran and what failed.

## Options considered

1. **Load straight into a star schema from Python.** Fewest tables. But a bad value can stop
   or silently drop a row, and rebuilding a month means re-reading archived files.
2. **Bronze / silver / gold in SQL Server, with Python only moving files into bronze.**
   More tables and steps, but each layer has one job and can be rebuilt from the one before.
3. **Do the cleaning in pandas, load clean data into SQL.** Familiar, but cleaning logic lives
   outside the database, and rejected rows and reconciliation are harder to query.

## Decision

Option 2, one SQL schema per layer:

- `bronze`: one table per table in a source file, every column `NVARCHAR`, plus `run_id`, `file_id`
  and the source row number. An exact copy of the file, nothing typed or filtered (details in ADR 0005).
- `silver`: typed, standardized, de-duplicated, one row per business key. Rule violations go to
  `audit.dq_error` with the rule, column, bad value and file.
- `gold`: dimensions and facts with surrogate keys, history and pre-computed amounts.
  Power BI reads views over gold.
- `audit`: runs, files, steps, rejected rows, data-quality scores, watermarks, reconciliation
  (`etl_run`, `file_log`, `step_log`, `dq_error`, `dq_score`, `watermark`, `reconciliation`).

Python does file handling (find, validate the contract, read, bulk insert to bronze, move).
SQL stored procedures do silver and gold, so the transformation logic sits next to the data.

## Consequences

- Rebuilding a month or a single file is a SQL operation over bronze, with no file access needed.
- Bronze grows with every file; that is accepted (13 MB now, maybe 40 MB at 0.5M rows).
- Two languages to test: Python unit tests for file handling, SQL checks for silver and gold.
- Open question: should silver be truncated and rebuilt from bronze, or loaded incrementally?
  Incremental is required for daily runs (brief: "processes only new and changed data").

## Later changes

- [ADR 0015](0015-silver-load-duplicates-and-corrections.md): Silver is loaded step by step, not emptied and
  rebuilt. This answers the open question above.
- [ADR 0034](0034-reprocess-file-rebuild-month.md): One file is loaded again from its copy in Archive, so that does
  need the file. A month is rebuilt in gold, from silver.
- [ADR 0047](0047-differences-from-the-reference-architecture.md): `audit` now has twelve tables, not seven. The
  note lists them as a difference from the brief's picture.
