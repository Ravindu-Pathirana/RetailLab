-- Reporting views for Power BI (Task 68, requirements 7.1 and 7.4, ADR 0030).
--
-- Power BI imports these views, never the tables: a table can change (a new column, a renamed one, a
-- changed load) without breaking the report, as long as its view still returns the same columns. Every
-- view lists its columns by name (no SELECT *: tests/unit/test_reporting_views.py), and every view has a
-- "### gold.vw_..." section in Docs/data_dictionary.md with the same columns (checked against SQL Server
-- by tests/e2e/test_reporting_views.py).
--
-- The star schema, one view per table, with the names a report needs:
--   gold.vw_sales             one row per order line          (questions 1-4, 6)
--   gold.vw_returns           one row per return line         (question 5)
--   gold.vw_date              one row per calendar day        (YoY, MTD, YTD: 7.3)
--   gold.vw_store             one row per store               (region: also row-level security, 7.5)
--   gold.vw_product           one row per product version
--   gold.vw_customer          one row per customer version    (tier at the time of purchase)
-- A check of the report against SQL (7.2):
--   gold.vw_monthly_sales     net sales, orders, average order value per month and store
-- Pipeline health (question 7, requirement 7.4):
--   gold.vw_pipeline_run      one row per run: last load time, failed runs, rows rejected
--   gold.vw_rejected_rows     rejected / warned rows per run, file and rule
--   gold.vw_dq_score          data-quality score per source per run
--   gold.vw_file_arrival      one row per file: processed when, late or on time, rejected why
--   gold.vw_expected_file     one row per business date and expected source: on time, late, missing
--   gold.vw_reconciliation    received = rejected + duplicates + new + updates, per source per run
--   gold.vw_gold_check        gold against silver, per check per run
--
-- Measures (net sales, order count, average order value, margin %, return rate, walk-in share, loyalty
-- customers) are DAX over these views, with the brief's definitions; the views only carry the stored,
-- rounded amounts, so every total is a sum of rounded lines.
-- Every script must be re-runnable: CREATE OR ALTER only.

-- One row per order line (grain of gold.fact_sales). customer_id is the business id, NULL for walk-in
-- sales, so "distinct loyalty customers" = DISTINCTCOUNT(customer_id) across versions of a customer.
CREATE OR ALTER VIEW gold.vw_sales
AS
SELECT f.order_id,
       f.line_number,
       f.date_key,
       f.store_key,
       f.product_key,
       f.customer_key,
       CASE WHEN f.is_walk_in = 1 THEN NULL ELSE c.customer_id END AS customer_id,
       f.is_walk_in,
       f.payment_method,
       f.quantity,
       f.unit_price,
       f.discount_pct,
       f.gross_sales,
       f.discount_amount,
       f.net_sales,
       f.unit_cost,
       f.cost_of_sales,
       f.gross_margin,
       f.is_below_cost
FROM gold.fact_sales AS f
JOIN gold.dim_customer AS c ON c.customer_key = f.customer_key;
GO

-- One row per return line. date_key = the RETURN date; order_date_key = the date of the returned sale, so
-- the return rate can count sold units "from the first date in the return's history" (brief).
CREATE OR ALTER VIEW gold.vw_returns
AS
SELECT r.return_id,
       r.order_id,
       r.line_number,
       r.date_key,
       s.date_key                       AS order_date_key,
       r.store_key,
       r.product_key,
       r.customer_key,
       r.is_walk_in,
       ISNULL(r.reason, N'Not given')   AS reason,
       r.quantity,
       r.returned_value
FROM gold.fact_returns AS r
JOIN gold.fact_sales AS s ON s.order_id = r.order_id AND s.line_number = r.line_number;
GO

CREATE OR ALTER VIEW gold.vw_date
AS
SELECT date_key, calendar_date, year, quarter, quarter_name, year_quarter, month, month_name, month_short,
       year_month, year_month_name, month_start_date, month_end_date, day_of_month, day_of_year, day_of_week,
       day_name, day_short, is_weekend, iso_week, iso_year, week_start_date, same_weekday_last_year
FROM gold.dim_date;
GO

CREATE OR ALTER VIEW gold.vw_store
AS
SELECT store_key, store_code, store_name, city, state, region, open_date
FROM gold.dim_store;
GO

CREATE OR ALTER VIEW gold.vw_product
AS
SELECT product_key, sku, version_number, product_name, category_code, category_name, department, unit_cost,
       list_price, is_active, valid_from, valid_to, is_current
FROM gold.dim_product;
GO

-- No e-mail or phone in gold (privacy, ADR 0022). is_walk_in marks the one walk-in member (key -1).
CREATE OR ALTER VIEW gold.vw_customer
AS
SELECT customer_key,
       customer_id,
       version_number,
       first_name,
       last_name,
       city,
       state,
       loyalty_tier,
       is_inferred,
       CAST(IIF(customer_key = -1, 1, 0) AS bit) AS is_walk_in,
       valid_from,
       valid_to,
       is_current
FROM gold.dim_customer;
GO

-- The monthly sales query (brief 6.1 and 7.2): net sales, order count and average order value by month,
-- region and store. The report's figures for the same filter must equal these. order_count = distinct
-- orders in that month and store: a corrected order date can put an order's lines in two months, so add
-- order counts over months with care (the report's DISTINCTCOUNT over the period is the reference).
CREATE OR ALTER VIEW gold.vw_monthly_sales
AS
SELECT d.year_month,
       d.month_start_date,
       s.region,
       s.store_code,
       s.store_name,
       COUNT(*)                                                              AS order_lines,
       COUNT(DISTINCT f.order_id)                                            AS order_count,
       SUM(f.quantity)                                                       AS quantity,
       SUM(f.net_sales)                                                      AS net_sales,
       CAST(SUM(f.net_sales) / COUNT(DISTINCT f.order_id) AS decimal(18, 2)) AS average_order_value
FROM gold.fact_sales AS f
JOIN gold.dim_date AS d ON d.date_key = f.date_key
JOIN gold.dim_store AS s ON s.store_key = f.store_key
GROUP BY d.year_month, d.month_start_date, s.region, s.store_code, s.store_name;
GO

-- One row per run. Last load time = MAX(finished_at) of is_last_success; failed runs = status 'FAILED'.
-- rows_rejected / rows_warned count rows (a row that breaks two rules counts once).
CREATE OR ALTER VIEW gold.vw_pipeline_run
AS
SELECT r.run_id,
       r.as_of_date,
       r.trigger_type,
       r.run_type,
       r.status,
       r.started_at,
       r.finished_at,
       r.duration_s,
       due.due_at,
       CAST(IIF(r.run_type = 'DAILY' AND r.status = 'SUCCEEDED' AND r.finished_at <= due.due_at, 1, 0) AS bit)
                                                                             AS is_on_time,
       r.files_received,
       r.files_loaded,
       r.files_skipped_duplicate,
       r.files_rejected,
       r.files_failed,
       r.rows_loaded,
       ISNULL(e.rows_rejected, 0)                                            AS rows_rejected,
       ISNULL(e.rows_warned, 0)                                              AS rows_warned,
       r.steps,
       r.steps_failed,
       CAST(IIF(r.run_id = (SELECT MAX(run_id) FROM audit.etl_run
                            WHERE status = 'SUCCEEDED' AND run_type = 'DAILY'), 1, 0) AS bit)
                                                                             AS is_last_success,
       r.message
FROM audit.v_run_summary AS r
LEFT JOIN (
    SELECT run_id,
           COUNT(DISTINCT IIF(severity = 'REJECT', CONCAT(file_id, '|', table_name, '|', source_row_num), NULL))
                                                                             AS rows_rejected,
           COUNT(DISTINCT IIF(severity = 'WARN', CONCAT(file_id, '|', table_name, '|', source_row_num), NULL))
                                                                             AS rows_warned
    FROM audit.dq_error
    GROUP BY run_id
) AS e ON e.run_id = r.run_id
CROSS APPLY (SELECT DATEADD(HOUR, 31, CAST(r.as_of_date AS datetime2(3))) AS due_at) AS due; -- D + 1, 07:00
GO

-- Rejected and warned rows per run, file and rule ("which files or rows were rejected", question 7). The rows
-- themselves, with the bad value, are in audit.v_dq_error.
CREATE OR ALTER VIEW gold.vw_rejected_rows
AS
SELECT run_id,
       landing_date,
       source_name,
       file_name,
       table_name,
       severity,
       rule_code,
       rule_description,
       column_name,
       COUNT(*)        AS rows_found,
       MIN(bad_value)  AS example_bad_value
FROM audit.v_dq_error
GROUP BY run_id, landing_date, source_name, file_name, table_name, severity, rule_code, rule_description,
         column_name;
GO

-- Data-quality score per source per run (requirement 3.4); is_latest = the source's most recent score.
CREATE OR ALTER VIEW gold.vw_dq_score
AS
SELECT run_id,
       as_of_date,
       run_status,
       source_name,
       rows_checked,
       rows_rejected,
       rows_warned,
       files_rejected,
       score,
       threshold,
       is_below_threshold,
       CAST(IIF(run_id = MAX(run_id) OVER (PARTITION BY source_name), 1, 0) AS bit) AS is_latest
FROM audit.v_dq_score;
GO

-- One row per file that arrived. A file of landing date D is due at the time its source's calendar says
-- (audit.expected_file.due_minutes, from the contract's `due`, Task 69; 'D+1 07:00' for every source today:
-- the job runs at 06:15 on D + 1 and the tables are loaded by 07:00, brief 5.1). A file processed after that
-- (it arrived late, or the scheduled run failed and it was picked up later) is late. A replay of old days
-- shows every file late: that is when they were processed. Files that never arrived are not here: see
-- gold.vw_expected_file.
CREATE OR ALTER VIEW gold.vw_file_arrival
AS
SELECT f.file_id,
       f.run_id,
       f.source_name,
       f.file_name,
       f.landing_date,
       f.status,
       f.rows_read,
       f.reject_reason,
       f.duplicate_of_file_id,
       CAST(IIF(f.schema_drift IS NULL, 0, 1) AS bit)                          AS has_schema_drift,
       due.due_at,
       ISNULL(f.finished_at, f.started_at)                                    AS processed_at,
       CAST(IIF(ISNULL(f.finished_at, f.started_at) > due.due_at, 1, 0) AS bit) AS is_late,
       IIF(ISNULL(f.finished_at, f.started_at) > due.due_at,
           DATEDIFF(MINUTE, due.due_at, ISNULL(f.finished_at, f.started_at)) / 60.0, 0) AS hours_late
FROM audit.file_log AS f
LEFT JOIN audit.expected_file AS e ON e.source_name = f.source_name
CROSS APPLY (SELECT DATEADD(MINUTE, e.due_minutes, CAST(f.landing_date AS datetime2(3))) AS due_at) AS due;
GO

-- The expected-file calendar against what arrived (Task 69, requirements 5.3 and 7.4, ADR 0037): one row per
-- business date and source whose file was expected that day, or that sent a file anyway. Expected =
-- audit.expected_file (copied from config/contracts by every run): daily sources every date, weekly ones on
-- their weekdays, on_change ones (stores, products) only until their first file is LOADED. The dates run
-- from the first landing date to the newest daily run's as-of date.
--   status  ON_TIME     a file was LOADED by its due time
--           LATE        a file was LOADED, but after its due time (hours_late)
--           NOT_LOADED  file(s) arrived, but none loaded: rejected, failed, or only a re-sent copy
--           MISSING     no file, and the due time has passed (hours_late = hours since due, so far)
--           NOT_DUE     no file yet, and it is not due yet
-- A day with MISSING here is the day the FILE_MISSING alert was raised for (same calendar). A file that
-- arrives late is loaded by a later run: the row then turns LATE.
CREATE OR ALTER VIEW gold.vw_expected_file
AS
WITH span AS (
    SELECT (SELECT MIN(landing_date) FROM audit.file_log) AS first_date,
           (SELECT MAX(as_of_date) FROM audit.etl_run WHERE run_type = 'DAILY') AS last_date
),
arrived AS (
    SELECT source_name,
           landing_date,
           COUNT(*)                                                           AS files_arrived,
           SUM(IIF(status = 'LOADED', 1, 0))                                  AS files_loaded,
           MIN(IIF(status = 'LOADED', ISNULL(finished_at, started_at), NULL)) AS loaded_at
    FROM audit.file_log
    GROUP BY source_name, landing_date
),
first_loaded AS (
    SELECT source_name, MIN(landing_date) AS first_loaded_date
    FROM audit.file_log
    WHERE status = 'LOADED'
    GROUP BY source_name
),
grid AS (
    SELECT d.date_key,
           d.calendar_date,
           e.source_name,
           e.arrival,
           e.weekdays,
           DATEADD(MINUTE, e.due_minutes, CAST(d.calendar_date AS datetime2(3))) AS due_at,
           CASE
               WHEN e.arrival = 'daily' THEN 1
               WHEN e.arrival = 'weekly' AND CHARINDEX(CAST(d.day_of_week AS char(1)), e.weekdays) > 0 THEN 1
               WHEN e.arrival = 'on_change'
                    AND (fl.first_loaded_date IS NULL OR fl.first_loaded_date >= d.calendar_date) THEN 1
               ELSE 0
           END AS is_scheduled
    FROM span
    JOIN gold.dim_date AS d ON d.calendar_date BETWEEN span.first_date AND span.last_date
    CROSS JOIN audit.expected_file AS e
    LEFT JOIN first_loaded AS fl ON fl.source_name = e.source_name
)
SELECT g.date_key,
       g.calendar_date                                                AS business_date,
       g.source_name,
       g.arrival,
       g.weekdays,
       CAST(g.is_scheduled AS bit)                                    AS is_scheduled,
       g.due_at,
       ISNULL(a.files_arrived, 0)                                     AS files_arrived,
       ISNULL(a.files_loaded, 0)                                      AS files_loaded,
       a.loaded_at,
       s.status,
       CAST(IIF(s.status = 'MISSING', 1, 0) AS bit)                   AS is_missing,
       CAST(IIF(s.status = 'LATE', 1, 0) AS bit)                      AS is_late,
       CASE s.status
           WHEN 'LATE' THEN DATEDIFF(MINUTE, g.due_at, a.loaded_at) / 60.0
           WHEN 'MISSING' THEN DATEDIFF(MINUTE, g.due_at, SYSDATETIME()) / 60.0
           ELSE 0
       END                                                            AS hours_late
FROM grid AS g
LEFT JOIN arrived AS a ON a.source_name = g.source_name AND a.landing_date = g.calendar_date
CROSS APPLY (
    SELECT CASE
               WHEN a.files_arrived IS NULL THEN IIF(SYSDATETIME() < g.due_at, 'NOT_DUE', 'MISSING')
               WHEN a.files_loaded > 0 THEN IIF(a.loaded_at <= g.due_at, 'ON_TIME', 'LATE')
               ELSE 'NOT_LOADED'
           END AS status
) AS s
WHERE g.is_scheduled = 1 OR a.files_arrived IS NOT NULL;
GO

-- Reconciliation per source per run (requirement 3.3): received = rejected + duplicates removed + new +
-- updates + waiting (rows whose silver load was skipped or failed: the next run loads them, Task 38);
-- rows_late_loaded (returns whose sale arrived later) are outside the balance.
CREATE OR ALTER VIEW gold.vw_reconciliation
AS
SELECT c.run_id,
       e.as_of_date,
       c.source_name,
       c.rows_received,
       c.rows_rejected,
       c.duplicates_removed,
       c.rows_inserted,
       c.rows_updated,
       c.rows_warned,
       c.rows_late_loaded,
       c.rows_waiting,
       c.rows_unexplained,
       c.is_balanced
FROM audit.reconciliation AS c
JOIN audit.etl_run AS e ON e.run_id = c.run_id;
GO

-- Gold against silver per check per run (requirement 4.7): net sales in the warehouse equal the cleaned
-- data to the cent. Reads the table, not audit.v_gold_reconciliation: that view is built after this script.
CREATE OR ALTER VIEW gold.vw_gold_check
AS
SELECT g.run_id, e.as_of_date, g.check_name, g.silver_value, g.gold_value, g.difference, g.is_balanced
FROM audit.gold_reconciliation AS g
JOIN audit.etl_run AS e ON e.run_id = g.run_id;
GO
