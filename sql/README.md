# SQL scripts

Run in file-name order to rebuild `RetailDW` on an empty server:

```powershell
.\scripts\build_database.ps1 -Server localhost -Database RetailDW
.\scripts\build_database.ps1 -Server sql01 -Database RetailDW -User builder    # SQL login: asks for the password
```

The server needs nothing prepared: the script creates the database, with a fixed collation (ADR 0048), and everything in
it. The login needs the right to create a database. The result is an empty warehouse, ready for
`python -m brightmart run-all`. `tests/e2e/test_rebuild.py` proves this on brand-new databases. Running the script again
adds what is missing and keeps the data. The daily job is separate: `scripts/create_agent_job.sql`.

| Folder | What lives here |
| --- | --- |
| `00_setup` | Database and schemas |
| `audit` | `etl_run`, `file_log`, `step_log`, `dq_rule`, `dq_error`, `dq_score`, `watermark`, `silver_load`, `reconciliation`, `gold_reconciliation`, `alert_log`, `expected_file` (the expected-file calendar, copied from the contracts by every run, ADR 0037) (`010`); views `v_run_summary`, `v_run_log`, `v_schema_drift`, `v_dq_error`, `v_dq_score` (`020`); DQ score `usp_score_run` (`030`, ADR 0017); watermarks `fn_watermark`, `usp_move_watermark` (`040`, ADR 0026) |
| `bronze` | One table per source, every column NVARCHAR, exactly as delivered (`100`); view `audit.v_bronze_row_counts` (`110`) |
| `silver` | One table per business entity, primary key = business key, typed, standard codes enforced by CHECK constraints, lineage + `row_hash` on every row (`200`, ADR 0009); cleaning rules: functions `fn_clean_text`/`fn_clean_code`/`fn_clean_amount`, date parser `fn_parse_date`/`fn_parse_timestamp`, table `standard_value`, views `v_clean_<bronze table>` (`205`, ADR 0010, 0011); reject rules `fn_reject_<bronze table>(@file_id)` and their catalogue `audit.dq_rule` (`207`, ADR 0012); warning rules `fn_warn_<bronze table>(@file_id)`, same catalogue, severity WARN (`208`, ADR 0013); `usp_log_row_rules` writes both to `audit.dq_error` (`209`, ADR 0014); load: `usp_load_table` loads one bronze table of one file (duplicates removed, corrections applied, every row counted) and `usp_recheck_late_returns` loads returns whose sale arrived after them (`210`, ADR 0015); reconciliation per source per run: `audit.usp_reconcile_run` (`220`, ADR 0016) |
| `gold` | Star schema: calendar `dim_date`, filled by `usp_load_dim_date` / `usp_fill_dim_date` (`300_dim_date`, ADR 0019); stores `dim_store`, SCD Type 1, loaded by `usp_load_dim_store` (`301_dim_store`, ADR 0020); products `dim_product`, SCD Type 2, loaded by `usp_load_dim_product` (`302_dim_product`, ADR 0021); customers `dim_customer`, SCD Type 2 with inferred members for late-arriving customers and the walk-in member (key -1, ADR 0025), loaded by `usp_load_dim_customer` (`303_dim_customer`, ADR 0022); sales fact `fact_sales`, one row per order line, loaded by `usp_load_fact_sales` after the dimensions (`310_fact_sales`, ADR 0023); returns fact `fact_returns`, one row per return line, loaded by `usp_load_fact_returns` after `fact_sales` (`311_fact_returns`, ADR 0024); gold against silver: `audit.usp_reconcile_gold`, views `audit.v_gold_reconciliation`, `audit.v_sales_reconciliation_by_month` (`330_reconciliation`, ADR 0027); reporting views for Power BI `vw_sales`, `vw_returns`, `vw_date`, `vw_store`, `vw_product`, `vw_customer`, `vw_monthly_sales` and pipeline health `vw_pipeline_run`, `vw_rejected_rows`, `vw_dq_score`, `vw_file_arrival`, `vw_expected_file` (the expected-file calendar from `audit.expected_file`, ADR 0037), `vw_reconciliation`, `vw_gold_check` (`320_reporting_views`, ADR 0030; columns in `Docs/data_dictionary.md`) |

Rules of thumb:

- Every script must be **re-runnable** (`IF OBJECT_ID(...) IS NULL`, `CREATE OR ALTER`).
  `tests/unit/test_sql_scripts.py` checks this in CI, plus that every folder here is in the build.
- A text column in `CREATE TABLE #...` needs `COLLATE DATABASE_DEFAULT`, or the script fails on a server with another
  default collation (ADR 0048, checked in CI).
- Number files so the build order is obvious (`100_`, `110_`, ...).
- Files marked `TODO` are placeholders for you to design.

## Querying the audit trail

Every run, file, step, row count and error is recorded (requirement 5.2). Useful queries:

```sql
-- One row per run: when, how long, what happened to the files, rows loaded, failed steps
SELECT TOP (10) * FROM audit.v_run_summary ORDER BY run_id DESC;

-- Every step of one run, with rows, duration, the file it worked on and the error text
SELECT step_id, step_name, source_name, step_status, rows_affected, step_duration_ms,
       file_name, file_status, error_message
FROM audit.v_run_log WHERE run_id = 42 ORDER BY step_id;

-- Everything that went wrong in the last 7 days: failed or skipped steps with their reason
SELECT as_of_date, step_name, source_name, step_status, file_name, error_message
FROM audit.v_run_log
WHERE step_status IN ('FAILED', 'SKIPPED') AND as_of_date >= DATEADD(DAY, -7, CAST(GETDATE() AS date))
ORDER BY run_id, step_id;

-- When was each source last loaded?
SELECT source_name, MAX(landing_date) AS last_landing_date, MAX(finished_at) AS last_loaded_at
FROM audit.file_log WHERE status = 'LOADED' GROUP BY source_name;

-- Rows logged vs rows in bronze, per file (Task 15)
SELECT * FROM audit.v_bronze_row_counts WHERE is_match = 0;

-- Rejected rows by rule (Task 21): a row that breaks two rules counts under both
SELECT source_name, rule_code, rule_description, COUNT(*) AS rows_rejected
FROM audit.v_dq_error WHERE severity = 'REJECT'
GROUP BY source_name, rule_code, rule_description ORDER BY rows_rejected DESC;

-- Rejected rows in total, each row once
SELECT source_name, COUNT(*) AS rows_rejected
FROM audit.v_dq_error WHERE severity = 'REJECT' AND is_first_rule_of_row = 1 GROUP BY source_name;

-- Why was a row rejected, and what did it look like? (the whole row stays in bronze)
SELECT e.rule_code, e.column_name, e.bad_value, e.file_name, b.*
FROM audit.v_dq_error AS e
JOIN bronze.pos_sales AS b ON b.file_id = e.file_id AND b.source_row_num = e.source_row_num
WHERE e.table_name = 'pos_sales' AND e.landing_date = '2026-11-28';
```

Step statuses: `SUCCEEDED`; `SKIPPED` when the step had nothing to do by design (a re-sent file, a
file rejected by validation; the reason is in `error_message`); `FAILED` with the error. A step left
`RUNNING` by a killed process is closed as `FAILED` ("Abandoned") by the next run.

## Loading silver by hand

Every run calls these for each file still waiting for silver (`brightmart/transform.py`). By hand, for one file:

```sql
-- One bronze table of one LOADED file into silver: logs its rejects and warnings, then loads the rest.
-- Load order per day: store_master, erp_category, erp_product, crm_customer, pos_sales,
-- usp_recheck_late_returns, returns.
DECLARE @received int, @rejected int, @warned int, @duplicate int, @outdated int, @inserted int, @updated int;
EXEC silver.usp_load_table @file_id = 42, @table_name = 'pos_sales', @run_id = 7,
     @rows_received = @received OUTPUT, @rows_rejected = @rejected OUTPUT, @rows_warned = @warned OUTPUT,
     @rows_duplicate = @duplicate OUTPUT, @rows_outdated = @outdated OUTPUT,
     @rows_inserted = @inserted OUTPUT, @rows_updated = @updated OUTPUT;
SELECT @received AS received, @rejected AS rejected, @warned AS warned, @duplicate AS duplicate,
       @outdated AS outdated, @inserted AS inserted, @updated AS updated;

-- Returns rejected as orphans whose sale has arrived since: checked again and loaded
DECLARE @late int;
EXEC silver.usp_recheck_late_returns @run_id = 7, @rows_loaded = @late OUTPUT;

-- Which file last wrote a silver row, and when it was corrected
SELECT order_id, line_number, quantity, landing_date, file_id, run_id, created_at, updated_at
FROM silver.sales_line WHERE updated_at IS NOT NULL;
```

## Reconciliation

Per source per run (requirement 3.3, ADR 0016): rows received = rejected + duplicates removed + new +
updates. Received is counted in bronze; the other numbers are the silver load's own counts
(`audit.silver_load`). Every run calls it after its gold loads (`brightmart/transform.py`); by hand:

```sql
DECLARE @unbalanced int;
EXEC audit.usp_reconcile_run @run_id = 7, @sources_unbalanced = @unbalanced OUTPUT;   -- 0 = all balanced

-- The run, per source
SELECT r.source_name, r.files_loaded, r.files_rejected, r.files_skipped, r.rows_received, r.rows_rejected,
       r.duplicates_removed, r.rows_inserted AS new_rows, r.rows_updated AS updates, r.rows_warned,
       r.rows_late_loaded, r.rows_waiting, r.rows_unexplained, r.is_balanced
FROM audit.reconciliation AS r
WHERE r.run_id = 7;

-- Every source that did not add up, with its date
SELECT e.as_of_date, r.*
FROM audit.reconciliation AS r
JOIN audit.etl_run AS e ON e.run_id = r.run_id
WHERE r.is_balanced = 0;

-- The detail behind a source: per file and bronze table
SELECT f.file_name, f.landing_date, l.*
FROM audit.silver_load AS l
JOIN audit.file_log AS f ON f.file_id = l.file_id
WHERE l.run_id = 7
ORDER BY f.source_name, l.table_name;
```

## Gold against silver (gold.fact_sales = silver to the cent)

"Total net sales in the warehouse equal the cleaned data to the cent" (requirement 4.7, ADR 0027). Call it at
the end of a run, after the gold loads. It compares the whole warehouse with the whole cleaned data: lines,
units, net sales, walk-in net sales and returned value as totals, plus a line-by-line check (missing lines, a
different amount, a correction not copied) that also catches differences cancelling out in a total.

```sql
DECLARE @failed int;
EXEC audit.usp_reconcile_gold @run_id = 7, @checks_failed = @failed OUTPUT;   -- 0 = gold equals silver

-- The checks of the latest run
SELECT check_name, silver_value, gold_value, difference, is_balanced
FROM audit.v_gold_reconciliation
WHERE run_id = (SELECT MAX(run_id) FROM audit.gold_reconciliation)
ORDER BY check_name;

-- Where a difference is: per order month
SELECT * FROM audit.v_sales_reconciliation_by_month WHERE is_balanced = 0 ORDER BY year_month;
```

## Data-quality score

Per source per run (requirement 3.4, ADR 0017): `(rows_checked - rows_rejected - 0.5 * rows_warned) /
rows_checked`, from the run's reconciliation; 0 when every file of the source was rejected whole. Call it
after `audit.usp_reconcile_run`, with the threshold from `DQ_SCORE_ALERT_THRESHOLD`:

```sql
DECLARE @below int;
EXEC audit.usp_score_run @run_id = 7, @threshold = 0.95, @sources_below = @below OUTPUT;  -- sources to alert

-- Scores per day and source (the report page)
SELECT as_of_date, source_name, rows_checked, rows_rejected, rows_warned, files_rejected, score, threshold,
       is_below_threshold
FROM audit.v_dq_score
ORDER BY as_of_date, source_name;

-- Low scores, with the rules behind them
SELECT s.as_of_date, s.source_name, s.score, e.rule_code, COUNT(*) AS findings
FROM audit.v_dq_score AS s
JOIN audit.v_dq_error AS e ON e.run_id = s.run_id AND e.source_name = s.source_name
WHERE s.is_below_threshold = 1
GROUP BY s.as_of_date, s.source_name, s.score, e.rule_code
ORDER BY s.as_of_date, s.source_name, findings DESC;
```

## Calendar (gold.dim_date)

One row per day, key `date_key` = yyyymmdd, whole calendar years with no gap (requirement 4.1, ADR 0019,
columns in `Docs/data_dictionary.md`). The build fills it; each run's gold load calls the load again before
the facts, so it covers every sale and return in silver up to the end of next year. Rows are never removed.

```sql
DECLARE @added int;
EXEC gold.usp_load_dim_date @as_of_date = '2026-12-04', @rows_added = @added OUTPUT;  -- sized from silver
EXEC gold.usp_fill_dim_date @date_from = '2020-01-01', @date_to = '2020-12-31';     -- or an explicit range

-- What it covers, and any sale without its day (must be 0)
SELECT MIN(calendar_date) AS first_day, MAX(calendar_date) AS last_day, COUNT(*) AS days FROM gold.dim_date;
SELECT COUNT(*) AS undated FROM silver.sales_line AS s
WHERE NOT EXISTS (SELECT 1 FROM gold.dim_date AS d WHERE d.calendar_date = s.order_date);
```

## Stores (gold.dim_store)

One row per store, Type 1: a change in the store master overwrites the row and the `store_key` stays, so a
rename shows on every sale (requirement 4.3, ADR 0020). Only new and changed stores are written.

```sql
DECLARE @inserted int, @updated int;
EXEC gold.usp_load_dim_store @run_id = 7, @rows_inserted = @inserted OUTPUT, @rows_updated = @updated OUTPUT;

-- Stores and the runs that added / last changed them
SELECT store_key, store_code, store_name, city, state, region, open_date, inserted_run_id, updated_run_id
FROM gold.dim_store
ORDER BY store_code;
```

## Products (gold.dim_product)

One row per version of a product, Type 2 (requirement 4.2, ADR 0021). A change closes the current version
the day before its landing date and opens a new one on it; the first version is valid from 1900-01-01.
A sale finds its version by order date.

```sql
DECLARE @inserted int, @versions int, @updated int;
EXEC gold.usp_load_dim_product @run_id = 7, @rows_inserted = @inserted OUTPUT,
     @rows_new_versions = @versions OUTPUT, @rows_updated = @updated OUTPUT;

-- The history of one product
SELECT version_number, category_code, unit_cost, list_price, is_active, valid_from, valid_to, is_current
FROM gold.dim_product WHERE sku = 'SKU-10038' ORDER BY version_number;

-- The version of each sale (the fact load's lookup): every sale finds exactly one
SELECT s.order_id, s.line_number, s.order_date, d.product_key, d.unit_cost
FROM silver.sales_line AS s
JOIN gold.dim_product AS d ON d.sku = s.product_sku AND s.order_date BETWEEN d.valid_from AND d.valid_to;
```

## Customers (gold.dim_customer)

One row per version of a customer, Type 2 for tier, city and state; names Type 1 (requirements 4.2, 4.4,
ADR 0022). A sale of a customer the CRM has not sent yet gets a placeholder (`is_inferred = 1`), filled in
place, same key, when the customer arrives.

```sql
DECLARE @i int, @v int, @u int, @f int, @c int;
EXEC gold.usp_load_dim_customer @run_id = 7, @rows_inserted = @i OUTPUT, @rows_new_versions = @v OUTPUT,
     @rows_updated = @u OUTPUT, @rows_inferred = @f OUTPUT, @rows_completed = @c OUTPUT;

-- Customers still waiting for the CRM (should be 0 once all days are loaded)
SELECT customer_key, customer_id, inserted_run_id FROM gold.dim_customer WHERE is_inferred = 1;

-- Sales by the tier at the time of purchase
SELECT d.loyalty_tier, SUM(s.quantity * s.unit_price) AS gross_sales
FROM silver.sales_line AS s
JOIN gold.dim_customer AS d ON d.customer_id = s.customer_id
 AND s.order_date BETWEEN d.valid_from AND d.valid_to
GROUP BY d.loyalty_tier;
```

## Watermarks (incremental gold loads)

`gold.usp_load_fact_sales`, `gold.usp_load_fact_returns` and the placeholder step of
`gold.usp_load_dim_customer` read only the silver rows written by runs after their watermark (silver `run_id`
> `audit.watermark.last_run_id`) and move the mark in the same transaction (requirement 4.6, ADR 0026).

```sql
-- Where each incremental load stands, and how many silver rows it read last time
SELECT process_name, last_run_id, last_landing_date, rows_read, updated_at FROM audit.watermark;

-- What the next sales fact load will read
SELECT COUNT(*) AS lines_to_read FROM silver.sales_line WHERE run_id > audit.fn_watermark(N'gold.fact_sales');

-- Every load also returns the count: @rows_read
DECLARE @inserted int, @updated int, @read int;
EXEC gold.usp_load_fact_sales @run_id = 7, @rows_inserted = @inserted OUTPUT, @rows_updated = @updated OUTPUT,
     @rows_read = @read OUTPUT;
```

To load a whole fact again (for example after a fix), delete its watermark row: the next load reads every silver
row and writes only what differs.

## Sales fact (gold.fact_sales)

One row per order line, with the date, store and the product and customer versions valid on the order date,
and the brief's amounts (requirements 4.1, 4.7, ADR 0023). Load the dimensions first.

```sql
DECLARE @inserted int, @updated int;
EXEC gold.usp_load_fact_sales @run_id = 7, @rows_inserted = @inserted OUTPUT, @rows_updated = @updated OUTPUT;

-- Gold against silver: the same lines and the same net sales, to the cent
SELECT (SELECT COUNT(*) FROM gold.fact_sales) AS gold_lines, (SELECT COUNT(*) FROM silver.sales_line) AS silver_lines,
       (SELECT SUM(net_sales) FROM gold.fact_sales) AS gold_net, (SELECT SUM(net_sales) FROM silver.sales_line) AS silver_net;

-- Monthly net sales by region and store
SELECT d.year_month, s.region, s.store_name, SUM(f.net_sales) AS net_sales, COUNT(DISTINCT f.order_id) AS orders
FROM gold.fact_sales AS f
JOIN gold.dim_date AS d ON d.date_key = f.date_key
JOIN gold.dim_store AS s ON s.store_key = f.store_key
GROUP BY d.year_month, s.region, s.store_name
ORDER BY d.year_month, s.region, s.store_name;
```

## Walk-in sales

A sale without a customer points at the walk-in member, `customer_key` -1, tier `Walk-in` (requirement 4.5,
ADR 0025).

```sql
-- Walk-in share (brief): net sales of lines with no customer_id / total net sales
SELECT SUM(IIF(is_walk_in = 1, net_sales, 0)) / SUM(net_sales) AS walk_in_share FROM gold.fact_sales;

-- Net sales by loyalty tier at the time of purchase; walk-in sales are the tier 'Walk-in'
SELECT c.loyalty_tier, SUM(f.net_sales) AS net_sales
FROM gold.fact_sales AS f
JOIN gold.dim_customer AS c ON c.customer_key = f.customer_key
GROUP BY c.loyalty_tier;
```

## Returns fact (gold.fact_returns)

One row per return line. The date is the return date; store, product and customer come from the returned sale
line (the versions valid on the order date). Returned value = returned quantity × the sale line's net sales per
unit, rounded to the cent (requirement 4.1, ADR 0024). Load `gold.fact_sales` first.

```sql
DECLARE @inserted int, @updated int;
EXEC gold.usp_load_fact_returns @run_id = 7, @rows_inserted = @inserted OUTPUT, @rows_updated = @updated OUTPUT;

-- Returns by reason and category
SELECT r.reason, p.category_name, COUNT(*) AS return_lines, SUM(r.quantity) AS units, SUM(r.returned_value) AS returned_value
FROM gold.fact_returns AS r
JOIN gold.dim_product AS p ON p.product_key = r.product_key
GROUP BY r.reason, p.category_name
ORDER BY returned_value DESC;

-- Return rate (brief): returned quantity / sold quantity, sales counted only from the first return date,
-- because the returns history covers one year and the sales history three
DECLARE @first int = (SELECT MIN(date_key) FROM gold.fact_returns);
SELECT CAST((SELECT SUM(quantity) FROM gold.fact_returns) AS decimal(12,4))
       / (SELECT SUM(quantity) FROM gold.fact_sales WHERE date_key >= @first) AS return_rate;
```

## Reporting views (Power BI)

Power BI imports only the `gold.vw_*` views (`320_reporting_views.sql`, ADR 0030); their columns are in
`Docs/data_dictionary.md`. The monthly sales query the report must match (7.2) and that the performance
report times (6.1):

```sql
SELECT year_month, region, store_code, store_name, order_count, net_sales, average_order_value
FROM gold.vw_monthly_sales
ORDER BY year_month, region, store_code;
```

Pipeline health (question 7): last load, failed runs, rejected rows by rule, late files, latest scores.

```sql
SELECT MAX(finished_at) AS last_load FROM gold.vw_pipeline_run WHERE is_last_success = 1;
SELECT as_of_date, status, rows_rejected, steps_failed FROM gold.vw_pipeline_run WHERE status = 'FAILED';
SELECT rule_code, SUM(rows_found) AS rows FROM gold.vw_rejected_rows WHERE severity = 'REJECT' GROUP BY rule_code;
SELECT source_name, file_name, landing_date, hours_late FROM gold.vw_file_arrival WHERE is_late = 1;
SELECT business_date, source_name, status, hours_late FROM gold.vw_expected_file WHERE status IN ('MISSING', 'LATE');
SELECT source_name, score, is_below_threshold FROM gold.vw_dq_score WHERE is_latest = 1;
```

