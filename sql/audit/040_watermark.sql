-- Watermarks of the incremental gold loads (Task 33, requirement 4.6, ADR 0026).
--
-- A gold load reads only the silver rows written since its last run:
--     DECLARE @mark int = audit.fn_watermark(N'gold.fact_sales');   -- 0 before the first load
--     ... FROM silver.sales_line WHERE run_id > @mark ...
-- and, in the same transaction as its writes, moves the mark to its run:
--     EXEC audit.usp_move_watermark N'gold.fact_sales', @run_id, @rows_read;
-- If the load fails, the transaction rolls back with the mark, so the next run reads those rows again.

-- The last run a process has loaded; 0 when it has never run.
CREATE OR ALTER FUNCTION audit.fn_watermark (@process_name varchar(100))
RETURNS int
AS
BEGIN
    RETURN ISNULL((SELECT last_run_id FROM audit.watermark WHERE process_name = @process_name), 0);
END;
GO

-- Moves a process's mark to @run_id. A run older than the mark is refused: its rows were loaded already, and
-- moving the mark back would make the next run read them again (THROW 50012).
CREATE OR ALTER PROCEDURE audit.usp_move_watermark
    @process_name varchar(100),
    @run_id       int,
    @rows_read    int
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    DECLARE @landing_date date = (SELECT as_of_date FROM audit.etl_run WHERE run_id = @run_id);
    IF @landing_date IS NULL
        THROW 50012, N'audit.usp_move_watermark: @run_id must be a run in audit.etl_run.', 1;
    IF @run_id < audit.fn_watermark(@process_name)
    BEGIN
        DECLARE @message nvarchar(400) = CONCAT(N'audit.usp_move_watermark: run ', @run_id, N' is older than the ',
            N'watermark of ', @process_name, N' (run ', audit.fn_watermark(@process_name), N').');
        THROW 50013, @message, 1;
    END;

    UPDATE audit.watermark
    SET last_run_id = @run_id, last_landing_date = @landing_date, rows_read = @rows_read,
        updated_at = SYSDATETIME()
    WHERE process_name = @process_name;
    IF @@ROWCOUNT = 0
        INSERT audit.watermark (process_name, last_run_id, last_landing_date, rows_read)
        VALUES (@process_name, @run_id, @landing_date, @rows_read);
END;
GO
