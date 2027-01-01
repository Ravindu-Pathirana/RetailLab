# 0005. Bronze tables: one per file table, all text, lineage and drift on every row

- Status: Accepted
- Date: 2026-12-14

## Context

Bronze is the exact copy of what arrived (ADR 0001). Task 6 asks for raw tables with text columns plus
`run_id`, `file_id` and a row number. The brief also expects:

- **Nothing lost to a bad value.** Silver must be rebuildable from bronze without asking for files
  again.
- **Schema drift.** An extra column loads, and the change is logged (requirement 1.3, Task 9).
- **The CRM file is not a flat table.** It has a header (`extract_type`, `extract_date`,
  `record_count`) and nested objects (`name{first,last}`, `contact{email,phone}`, `address{city,state}`).
- **0.5 million sales lines.** The large history must load in under 10 minutes, on a laptop where
  SQL Server is capped at 3 GB.

The brief's reference diagram calls these tables `stg.raw_*`. The diagram is "a reference, not a
prescription", and it may be changed "if a decision note explains why".

## Options considered

1. **Schema and table names.**
   - (a) `stg.raw_<source>`, as in the diagram.
   - (b) `bronze.<source>`, as the scaffold, ADR 0001, the build script and the folders in `sql/` already do.

   Renaming would touch every layer: the diagram's `stg.clean_*` and `dw` go with it. It would not
   change any behaviour.
2. **Schema drift.**
   - (a) `ALTER TABLE ... ADD` a column when a new one appears. Bronze stays wide and typed by name,
     but a run changes the schema, and two files can disagree.
   - (b) One `extra_columns nvarchar(max)` column per table, holding the unknown columns as a JSON
     object. No DDL at run time, and nothing is lost; silver can read a drift column with
     `JSON_VALUE` once it is agreed.
   - (c) Drop extra columns. Loses data; ruled out.
3. **The CRM file.**
   - (a) One table with the header repeated on every customer row.
   - (b) A header table `bronze.crm_extract` (one row per file) plus `bronze.crm_customer`, with
     nested fields flattened to `<object>_<field>`.
4. **Column widths.** All columns `nvarchar(max)` (never too short, but large memory grants at
   0.5M rows), or bounded `nvarchar(200)`/`(400)`.

## Decision

1. **Names.** Keep the `bronze` schema with one table per table in a contract: `bronze.store_master`,
   `erp_product`, `erp_category`, `crm_extract`, `crm_customer`, `pos_sales`, `returns`. The
   mapping lives in each contract's `bronze_tables` key, so the loader is driven by configuration.
2. **Columns.**
   - Every bronze column is the source column name in snake_case (`brightmart.contracts.bronze_column`:
     `Product Name` → `product_name`; nested `name.first` → `name_first`, listed under `nested_columns`
     in the contract).
   - Values are stored as `NVARCHAR`, exactly as delivered: not trimmed, and an empty string stays empty.
   - Widths are 200/400. The longest real value is 39 characters, so that leaves 5–10 times headroom.
3. **Lineage.**
   - Every row carries `run_id` (FK to `audit.etl_run`), `file_id` (FK to `audit.file_log`) and
     `source_row_num`: the 1-based position of the row in its table or sheet, with the header not
     counted. This is the "row_number" of Task 6. The name `source_row_num` matches
     `audit.dq_error`, and avoids confusion with `ROW_NUMBER()`.
   - The primary key is `(file_id, source_row_num)`.
4. **Drift.** Option 2(b): unknown columns go to `extra_columns` as JSON, keyed by the column name
   as delivered (`{"channel":"web"}`). The list of extra columns is logged in
   `audit.file_log.schema_drift`, also as JSON (`{"sales":["channel"]}`), so `audit.v_schema_drift`
   can list each drift column with the file it first appeared in (Task 9).
5. **CRM.** Option 3(b): a header table plus a flattened customer table.

## Consequences

- **What stays the same, and what to tell the mentor.** The names differ from the diagram, but the
  roles are identical: `bronze` = `stg.raw_*`, `silver` = `stg.clean_*`, `gold` = `dw`. This note is
  the explanation the brief asks for.
- **Contracts and SQL must agree.** `tests/unit/test_bronze_tables.py` checks this in CI: every
  contract table has a bronze table with exactly the lineage columns, its required columns in order,
  then `extra_columns` and `loaded_at`. A new required column therefore means editing the contract
  and the SQL in the same PR.
- **The loader (Task 11)** must:
  - name columns with `bronze_column()`;
  - put any column that is not in the contract into `extra_columns`;
  - fail and roll back the whole file if a value is too long. SQL Server raises error 2628 rather than
    truncating, which is what we want.
- **Silver reads drift values** with `JSON_VALUE(extra_columns, '$.<name>')`. Promoting a drift column
  to a real one is a deliberate change: contract, then bronze, then silver.
- **CRM reconciliation** can compare `crm_extract.record_count` with the number of rows in
  `crm_customer` for the same `file_id`.
- **Changing a table needs a manual step.** The build only creates missing tables, so the old, empty
  table must be dropped by hand first.

## Later changes

- [ADR 0040](0040-tuning-at-half-a-million-rows.md): Rows are inserted as JSON batches. `OPENJSON` could cut a long
  value, so the loader checks the lengths first and fails the file with the column and row.
- [ADR 0047](0047-differences-from-the-reference-architecture.md): All differences from the brief's picture, the
  table names included, are now listed in one note.
