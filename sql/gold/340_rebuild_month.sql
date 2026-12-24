-- Rebuild one month of the gold facts from silver (Task 39, requirement 2.5, ADR 0034).
--
--   EXEC gold.usp_rebuild_month @run_id, @month_key = 202611, @sales_deleted OUTPUT, @sales_inserted OUTPUT,
--                               @returns_deleted OUTPUT, @returns_inserted OUTPUT;
--
-- "A single file can be reloaded and a single month rebuilt, with totals unchanged." (brief 2.5)
--
-- The month is a month of ORDER dates for gold.fact_sales (its date_key) and of RETURN dates for
-- gold.fact_returns (its date_key). A return points at its sale line (FK), so the returns of the month's sale
-- lines are rebuilt too, whatever their return date. In ONE transaction:
--   1. delete those returns, then the month's sale lines;
--   2. load them again from silver with the daily loads themselves (gold.usp_load_fact_sales and
--      gold.usp_load_fact_returns with @month_key): one definition of every amount and dimension key;
--   3. the watermarks stay where they are (the next daily load goes on from there).
-- Anything that fails (a dimension row missing: THROW 50102) rolls back the whole rebuild: the month is
-- never left half empty. The dimensions are not touched; the facts look their versions up again by date.
--
-- With silver and the dimensions unchanged the month comes back exactly as it was: same rows, keys and
-- amounts, so totals are unchanged (brief 2.5). If gold had drifted from silver (a row deleted or changed by
-- hand), the month comes back equal to silver again: that is what audit.usp_reconcile_gold checks after it.
-- The caller (brightmart.recovery.rebuild_month) records the month's totals before and after.
CREATE OR ALTER PROCEDURE gold.usp_rebuild_month
    @run_id           int,
    @month_key        int,                       -- yyyymm, e.g. 202611
    @sales_deleted    int = NULL OUTPUT,
    @sales_inserted   int = NULL OUTPUT,
    @returns_deleted  int = NULL OUTPUT,
    @returns_inserted int = NULL OUTPUT
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    DECLARE @message nvarchar(400);
    IF NOT EXISTS (SELECT 1 FROM audit.etl_run WHERE run_id = @run_id)
    BEGIN
        SET @message = CONCAT(N'gold.usp_rebuild_month: run ', @run_id, N' does not exist.');
        THROW 50131, @message, 1;
    END;
    IF @month_key IS NULL OR @month_key / 100 NOT BETWEEN 1900 AND 9998 OR @month_key % 100 NOT BETWEEN 1 AND 12
    BEGIN
        SET @message = CONCAT(N'gold.usp_rebuild_month: the month must be yyyymm, not ', @month_key, N'.');
        THROW 50132, @message, 1;
    END;

    DECLARE @first date = DATEFROMPARTS(@month_key / 100, @month_key % 100, 1);
    DECLARE @first_key int = @month_key * 100 + 1;
    DECLARE @next_key int = YEAR(DATEADD(MONTH, 1, @first)) * 10000 + MONTH(DATEADD(MONTH, 1, @first)) * 100 + 1;
    DECLARE @updated int, @read int;

    BEGIN TRANSACTION;

    -- 1. the month's returns and the returns of the month's sale lines, then the month's sale lines
    DELETE r
    FROM gold.fact_returns AS r
    WHERE (r.date_key >= @first_key AND r.date_key < @next_key)
       OR EXISTS (SELECT 1 FROM gold.fact_sales AS s
                  WHERE s.order_id = r.order_id AND s.line_number = r.line_number
                    AND s.date_key >= @first_key AND s.date_key < @next_key);
    SET @returns_deleted = @@ROWCOUNT;

    DELETE gold.fact_sales WHERE date_key >= @first_key AND date_key < @next_key;
    SET @sales_deleted = @@ROWCOUNT;

    -- 2. back from silver, by the daily loads (their own transactions nest in this one)
    EXEC gold.usp_load_fact_sales @run_id = @run_id, @rows_inserted = @sales_inserted OUTPUT,
         @rows_updated = @updated OUTPUT, @rows_read = @read OUTPUT, @month_key = @month_key;
    SET @sales_inserted += @updated;  -- a line still in gold under another month is moved here (updated)

    EXEC gold.usp_load_fact_returns @run_id = @run_id, @rows_inserted = @returns_inserted OUTPUT,
         @rows_updated = @updated OUTPUT, @rows_read = @read OUTPUT, @month_key = @month_key;
    SET @returns_inserted += @updated;

    COMMIT;
END;
GO
