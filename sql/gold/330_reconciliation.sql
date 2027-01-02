-- Gold against silver (Task 34, requirement 4.7, ADR 0027): "Total net sales in the warehouse equal the cleaned
-- data to the cent."
--
--   EXEC audit.usp_reconcile_gold @run_id, @checks_failed OUTPUT;
--
-- Compares the whole warehouse (gold) with the whole cleaned data (silver), not just the run's rows: a total
-- can only be "equal to the cent" over everything. It writes one audit.gold_reconciliation row per check,
-- replacing the run's rows if it is called again:
--
--   check_name                  silver value                         gold value
--   sales_lines                 lines in silver.sales_line           lines in gold.fact_sales
--   sales_quantity              units sold                           units sold
--   sales_net_sales             net sales (rounded per line)         net sales
--   sales_walk_in_net_sales     net sales of lines without customer  net sales of is_walk_in lines
--   sales_lines_not_matching    0                                    lines missing on either side, or with a
--                                                                    different quantity, net sales, walk-in flag
--                                                                    or row hash (a correction not copied)
--   returns_lines               lines in silver.return_line          lines in gold.fact_returns
--   returns_quantity            units returned                       units returned
--   returns_returned_value      recomputed from silver: ROUND(        returned value
--                               returned qty x net / sold qty, 2)
--   returns_lines_not_matching  0                                    return lines missing on either side, or
--                                                                    with a different quantity, value or hash
--
-- The totals show THAT something differs; the *_not_matching checks catch differences that cancel out in a
-- sum (a cent too much on one line and too little on another). audit.v_sales_reconciliation_by_month shows
-- WHERE. Call it at the end of a run, after the gold loads (pipeline wiring and alert: Task 67).
-- Lives with the gold scripts because it reads gold (audit builds first).
CREATE OR ALTER PROCEDURE audit.usp_reconcile_gold
    @run_id        int,
    @checks_failed int = NULL OUTPUT               -- checks where gold and silver differ (0 = all equal)
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    IF NOT EXISTS (SELECT 1 FROM audit.etl_run WHERE run_id = @run_id)
    BEGIN
        DECLARE @message nvarchar(200) = CONCAT(N'usp_reconcile_gold: run ', @run_id, N' does not exist.');
        THROW 50121, @message, 1;
    END;

    CREATE TABLE #checks (
        check_name   varchar(50) COLLATE DATABASE_DEFAULT NOT NULL PRIMARY KEY,   -- not the server's (ADR 0048)
        silver_value decimal(18,2) NOT NULL,
        gold_value   decimal(18,2) NOT NULL
    );

    -- sales: totals
    INSERT #checks (check_name, silver_value, gold_value)
    SELECT v.check_name, v.silver_value, v.gold_value
    FROM (SELECT COUNT(*) AS lines, ISNULL(SUM(quantity), 0) AS quantity, ISNULL(SUM(net_sales), 0) AS net,
                 ISNULL(SUM(CASE WHEN customer_id IS NULL THEN net_sales END), 0) AS walk_in
          FROM silver.sales_line) AS s
    CROSS JOIN
         (SELECT COUNT(*) AS lines, ISNULL(SUM(quantity), 0) AS quantity, ISNULL(SUM(net_sales), 0) AS net,
                 ISNULL(SUM(CASE WHEN is_walk_in = 1 THEN net_sales END), 0) AS walk_in
          FROM gold.fact_sales) AS g
    CROSS APPLY (VALUES ('sales_lines',             s.lines,    g.lines),
                        ('sales_quantity',          s.quantity, g.quantity),
                        ('sales_net_sales',         s.net,      g.net),
                        ('sales_walk_in_net_sales', s.walk_in,  g.walk_in)) AS v (check_name, silver_value, gold_value);

    -- sales: line by line
    INSERT #checks (check_name, silver_value, gold_value)
    SELECT 'sales_lines_not_matching', 0, COUNT(*)
    FROM silver.sales_line AS s
    FULL JOIN gold.fact_sales AS f ON f.order_id = s.order_id AND f.line_number = s.line_number
    WHERE s.order_id IS NULL OR f.order_id IS NULL
       OR f.quantity <> s.quantity OR f.net_sales <> s.net_sales OR f.source_row_hash <> s.row_hash
       OR f.is_walk_in <> CASE WHEN s.customer_id IS NULL THEN 1 ELSE 0 END;

    -- returns: the cleaned returned value, by the brief's definition, from silver alone
    SELECT r.return_id, r.quantity, r.row_hash,
           ROUND(r.quantity * s.net_sales / s.quantity, 2) AS returned_value
    INTO #silver_returns
    FROM silver.return_line AS r
    LEFT JOIN silver.sales_line AS s ON s.order_id = r.order_id AND s.line_number = r.line_number;

    INSERT #checks (check_name, silver_value, gold_value)
    SELECT v.check_name, v.silver_value, v.gold_value
    FROM (SELECT COUNT(*) AS lines, ISNULL(SUM(quantity), 0) AS quantity, ISNULL(SUM(returned_value), 0) AS value
          FROM #silver_returns) AS s
    CROSS JOIN
         (SELECT COUNT(*) AS lines, ISNULL(SUM(quantity), 0) AS quantity, ISNULL(SUM(returned_value), 0) AS value
          FROM gold.fact_returns) AS g
    CROSS APPLY (VALUES ('returns_lines',          s.lines,    g.lines),
                        ('returns_quantity',       s.quantity, g.quantity),
                        ('returns_returned_value', s.value,    g.value)) AS v (check_name, silver_value, gold_value);

    INSERT #checks (check_name, silver_value, gold_value)
    SELECT 'returns_lines_not_matching', 0, COUNT(*)
    FROM #silver_returns AS s
    FULL JOIN gold.fact_returns AS f ON f.return_id = s.return_id
    WHERE s.return_id IS NULL OR f.return_id IS NULL
       OR f.quantity <> s.quantity OR f.source_row_hash <> s.row_hash
       OR f.returned_value <> s.returned_value OR s.returned_value IS NULL;

    BEGIN TRANSACTION;
    DELETE audit.gold_reconciliation WHERE run_id = @run_id;
    INSERT audit.gold_reconciliation (run_id, check_name, silver_value, gold_value)
    SELECT @run_id, check_name, silver_value, gold_value FROM #checks;
    COMMIT;

    SELECT @checks_failed = COUNT(*) FROM #checks WHERE gold_value <> silver_value;
END;
GO

-- The checks of every run, with its date and status: the latest run first.
CREATE OR ALTER VIEW audit.v_gold_reconciliation
AS
SELECT g.run_id, e.as_of_date, e.status AS run_status, g.check_name, g.silver_value, g.gold_value, g.difference,
       g.is_balanced, g.checked_at
FROM audit.gold_reconciliation AS g
JOIN audit.etl_run AS e ON e.run_id = g.run_id;
GO

-- Where a difference is: sale lines and net sales per order month, in silver and in gold, now.
CREATE OR ALTER VIEW audit.v_sales_reconciliation_by_month
AS
WITH s AS (
    SELECT YEAR(order_date) * 100 + MONTH(order_date) AS year_month, COUNT(*) AS lines, SUM(net_sales) AS net_sales
    FROM silver.sales_line
    GROUP BY YEAR(order_date) * 100 + MONTH(order_date)
), g AS (
    SELECT d.year_month, COUNT(*) AS lines, SUM(f.net_sales) AS net_sales
    FROM gold.fact_sales AS f
    JOIN gold.dim_date AS d ON d.date_key = f.date_key
    GROUP BY d.year_month
)
SELECT COALESCE(s.year_month, g.year_month) AS year_month,
       ISNULL(s.lines, 0) AS silver_lines, ISNULL(g.lines, 0) AS gold_lines,
       ISNULL(s.net_sales, 0) AS silver_net_sales, ISNULL(g.net_sales, 0) AS gold_net_sales,
       ISNULL(g.net_sales, 0) - ISNULL(s.net_sales, 0) AS difference,
       CONVERT(bit, CASE WHEN ISNULL(s.lines, 0) = ISNULL(g.lines, 0)
                          AND ISNULL(s.net_sales, 0) = ISNULL(g.net_sales, 0) THEN 1 ELSE 0 END) AS is_balanced
FROM s
FULL JOIN g ON g.year_month = s.year_month;
GO
