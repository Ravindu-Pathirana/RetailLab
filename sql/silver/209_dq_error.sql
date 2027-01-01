-- Write the row-level findings of one file to audit.dq_error (Task 21, requirement 3.2, ADR 0014).
--
--   EXEC silver.usp_log_row_rules @file_id, @table_name, @run_id,
--        @rows_rejected OUTPUT, @rows_warned OUTPUT;
--
-- Every reject (207) and every warning (208) that the rows of one bronze table of one file raise, one row per
-- rule broken, with the rule, the column, the raw value and the file. "No row disappears silently": a row
-- that does not reach silver has at least one REJECT row here.
--
-- Re-runnable: the earlier findings of the same file and table are replaced, in one transaction, so a
-- reprocessed file is never logged twice. run_id says which run checked the rows last.
--
-- WHEN to call it: per table, in the silver load order (ADR 0012), right BEFORE that table's rows of the file
-- are written to silver. The rules read silver as it is when they run (orphans, returns counted together),
-- so they must see silver without this file. The load (Task 22) then reads the REJECT rows of
-- dq_error to leave those rows out, instead of computing the rules a second time.
--
-- Outputs, for reconciliation (Task 23) and the DQ score (Task 24): rows (not rules) of the table in this
-- file that have at least one REJECT, and rows that have a WARN (warned rows are never rejected rows, 208).

CREATE OR ALTER PROCEDURE silver.usp_log_row_rules
    @file_id       int,
    @table_name    varchar(128),                     -- bronze table, e.g. pos_sales, erp_product
    @run_id        int,
    @rows_rejected int = NULL OUTPUT,
    @rows_warned   int = NULL OUTPUT
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;                               -- any error rolls the whole log of this file back

    IF @table_name NOT IN ('store_master', 'erp_category', 'erp_product', 'crm_customer', 'pos_sales', 'returns')
        THROW 50021, N'usp_log_row_rules: @table_name must be a bronze table with data rows.', 1;
    IF NOT EXISTS (SELECT 1 FROM audit.file_log WHERE file_id = @file_id AND status = 'LOADED')
        THROW 50022, N'usp_log_row_rules: @file_id must be a LOADED file.', 1;

    -- The findings go through #found, one IF branch per bronze table, so each statement names its functions
    -- directly: no dynamic SQL, and the plans are compiled once and reused (a single UNION ALL of all nine
    -- functions filtered on @table_name, with OPTION (RECOMPILE), made the real-data replay 4x slower).
    -- WITH (TABLOCK) lets SQL Server insert into #found in parallel, so the whole check gets a parallel plan
    -- (Task 44, ADR 0040): without it the 0.5M history file was checked on one thread, 26 s instead of 5 s.
    -- COLLATE DATABASE_DEFAULT: a temporary table takes its collation from the server, and the join to
    -- audit.dq_rule below fails (error 468) on a server whose default is not the database's (ADR 0048).
    CREATE TABLE #found (
        source_row_num int                                    NOT NULL,
        rule_code      varchar(50)   COLLATE DATABASE_DEFAULT NOT NULL,
        column_name    varchar(128)  COLLATE DATABASE_DEFAULT NOT NULL,
        bad_value      nvarchar(400) COLLATE DATABASE_DEFAULT NULL
    );

    IF @table_name = 'store_master'
        INSERT #found WITH (TABLOCK) SELECT source_row_num, rule_code, column_name, LEFT(bad_value, 400)
                                     FROM silver.fn_reject_store_master(@file_id)
                                     UNION ALL
                                     SELECT source_row_num, rule_code, column_name, LEFT(bad_value, 400)
                                     FROM silver.fn_warn_store_master(@file_id);
    ELSE IF @table_name = 'erp_category'
        INSERT #found WITH (TABLOCK) SELECT source_row_num, rule_code, column_name, LEFT(bad_value, 400)
                                     FROM silver.fn_reject_erp_category(@file_id);
    ELSE IF @table_name = 'erp_product'
        INSERT #found WITH (TABLOCK) SELECT source_row_num, rule_code, column_name, LEFT(bad_value, 400)
                                     FROM silver.fn_reject_erp_product(@file_id);
    ELSE IF @table_name = 'crm_customer'
        INSERT #found WITH (TABLOCK) SELECT source_row_num, rule_code, column_name, LEFT(bad_value, 400)
                                     FROM silver.fn_reject_crm_customer(@file_id)
                                     UNION ALL
                                     SELECT source_row_num, rule_code, column_name, LEFT(bad_value, 400)
                                     FROM silver.fn_warn_crm_customer(@file_id);
    ELSE IF @table_name = 'pos_sales'
        INSERT #found WITH (TABLOCK) SELECT source_row_num, rule_code, column_name, LEFT(bad_value, 400)
                                     FROM silver.fn_reject_pos_sales(@file_id);
    ELSE IF @table_name = 'returns'
        INSERT #found WITH (TABLOCK) SELECT source_row_num, rule_code, column_name, LEFT(bad_value, 400)
                                     FROM silver.fn_reject_returns(@file_id)
                                     UNION ALL
                                     SELECT source_row_num, rule_code, column_name, LEFT(bad_value, 400)
                                     FROM silver.fn_warn_returns(@file_id);

    BEGIN TRANSACTION;

    DELETE audit.dq_error WHERE file_id = @file_id AND table_name = @table_name;

    INSERT audit.dq_error (run_id, file_id, table_name, source_row_num, rule_code, column_name, bad_value,
                           severity)
    SELECT @run_id, @file_id, @table_name, f.source_row_num, f.rule_code, f.column_name, f.bad_value, r.severity
    FROM #found AS f
    JOIN audit.dq_rule AS r ON r.rule_code = f.rule_code;

    SELECT @rows_rejected = ISNULL(SUM(has_reject), 0),
           @rows_warned   = ISNULL(SUM(has_warning), 0)
    FROM (
        SELECT MAX(IIF(severity = 'REJECT', 1, 0)) AS has_reject,
               MAX(IIF(severity = 'WARN', 1, 0))   AS has_warning
        FROM audit.dq_error
        WHERE file_id = @file_id AND table_name = @table_name
        GROUP BY source_row_num
    ) AS per_row;

    COMMIT TRANSACTION;
END;
GO
