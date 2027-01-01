# 0009. Silver tables: current state, business key as primary key, rules as constraints

- Status: Accepted
- Date: 2026-12-16

## Context

Silver is "where data becomes trustworthy: types, standard codes, business rules, de-duplication"
(brief, reference architecture). Task 16 asks for typed tables with one row per business key. The
brief also expects:

- **Exact duplicates → one row per business key** (3.1), and **corrections update the existing row;
  the latest landing date wins** (3.1, 4.6).
- **Walk-in sales kept**, **missing city is only a warning**, while missing quantity/price,
  negative quantity and orphan keys are rejected to `audit.dq_error`, and must never fail the load.
- **Late-arriving customers**: the sale is kept and linked once the CRM sends the customer.
- **Net sales equal to the cent** in silver, gold and Power BI, rounded per line half away from zero (4.7).
- **History** for products and customers (SCD Type 2, ADR 0004), and incremental gold loads that pick
  up corrections (`audit.watermark` on `file_id`).

The reference diagram names these tables `stg.clean_*`.

## Options considered

1. **Names.** (a) `stg.clean_<source>` as in the diagram; (b) `silver.<entity>`, in line with
   `bronze.*` (ADR 0005) and the `sql/silver` folder.
2. **What silver keeps.** (a) Current state only, one row per key, updated in place; (b) every
   version of every row (history in silver as well as in gold).
3. **Where the rules live.** (a) Only in the load procedures; (b) the procedures apply them *and*
   the table has `CHECK` constraints for every standard value, so a procedure bug cannot store a
   non-standard value.
4. **Orphans.** (a) Foreign keys between silver tables (sales → store, product → category);
   (b) no foreign keys, orphans are a row-level rule in the procedure.
5. **Change detection and net sales.** (a) Each procedure computes a row hash and net sales;
   (b) persisted computed columns on the table.

## Decision

1. **`silver` schema, one table per business entity:** `silver.store`, `category`, `product`,
   `customer`, `sales_line`, `return_line`. The CRM header has no business key and stays in bronze
   (it is used for reconciliation only).
2. **Current state only.** The primary key is the contract's `business_key` (named as in bronze),
   so a key cannot be stored twice. A correction or a CRM update overwrites the row. History is
   gold's job (ADR 0004).
3. **Types and standard codes, enforced by `CHECK` constraints:**
   - codes are `varchar`, non-empty, trimmed and upper case (`STR001`, `SKU-10001`);
   - states are two upper-case letters;
   - `payment_method` ∈ Card, Cash, Mobile Wallet, Gift Card; `loyalty_tier` ∈ Bronze, Silver, Gold,
     Platinum; `region` ∈ North, South, East, West; `reason` ∈ Damaged, Expired, Wrong item,
     Changed mind, Not as described (the most common spelling in the data);
   - `quantity > 0`, prices and costs `>= 0`, `0 <= discount_pct <= 1`.

   The comparison uses a binary collation, because the database collation ignores case (`'CARD' = 'Card'`).
   Allowed `NULL`s are the brief's exceptions only: `sales_line.customer_id` (walk-in or not yet known),
   `customer.city` (warning), plus contact fields and `return_line.reason` (7 nulls in the data;
   Task 17 decides whether that is a warning).
4. **No foreign keys between silver tables.** Orphans are rejected row by row to `audit.dq_error`
   (Task 19). A foreign key would turn one bad row into a failed load, and would force an order on
   sources that arrive on the same day (STR013 appears in the store file of 30 Nov, the same day its
   first sales arrive).
5. **Persisted computed columns:**
   - `sales_line.net_sales = CAST(ROUND(quantity * unit_price * (1 - discount_pct), 2) AS decimal(12,2))`.
     On a decimal, `ROUND` rounds half away from zero (0.125 → 0.13), so the brief's rule is written
     once, in the table.
   - `row_hash` = SHA-256 of the business columns (not the key or the lineage), with `NULL` written as
     `~` so a missing value cannot collide with a shifted one. The procedures update a row only when
     its hash changes, so a re-sent row with no real change is not counted as an update
     (reconciliation: received = rejected + duplicates + new + updates).
6. **Lineage on every row:** `landing_date`, `file_id` + `source_row_num` (the bronze row it came from),
   `run_id`, `created_at`, `updated_at`. `customer.updated_at_source` keeps the CRM's own timestamp.
   Indexes on `file_id` for the two large tables serve the gold watermark ("rows with file_id > mark").

## Consequences

- Gold and Power BI can rely on the types and codes without cleaning again; a value that slips through
  a procedure fails loudly instead of creating a ninth payment method in a report.
- Every cleaning rule needs a matching reject or mapping in the load procedure, done *before* the insert,
  or the constraint fails the statement. Adding a new standard value means changing a constraint
  (a guarded `ALTER` in `200_silver_tables.sql`, as for `audit.file_log`).
- Silver cannot answer "what did this row look like last week": use gold (SCD2) or replay bronze.
- e2e tests that delete their runs must delete silver rows before `audit.file_log` / `audit.etl_run`
  (foreign keys on `file_id` and `run_id`).
- The table names differ from the brief's `stg.clean_*`; this note is the explanation the brief asks for.

## Later changes

- [ADR 0013](0013-warning-rules.md): A missing return reason is a warning, and so is a missing store city:
  `store.city` may be NULL.
- [ADR 0015](0015-silver-load-duplicates-and-corrections.md): The load compares the columns that `row_hash` covers,
  not the hash itself.
- [ADR 0026](0026-incremental-watermarks.md): Gold's watermark is on `run_id`, not on `file_id`: a return that is
  loaded late keeps its old `file_id` and would be missed.
