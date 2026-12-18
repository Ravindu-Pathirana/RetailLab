-- Load one bronze table of one file into silver (Task 22, requirement 3.1, ADR 0015).
--
--   EXEC silver.usp_load_table @file_id, @table_name, @run_id, @log_rules = 1,
--        @rows_received OUTPUT, @rows_rejected OUTPUT, @rows_warned OUTPUT, @rows_duplicate OUTPUT,
--        @rows_outdated OUTPUT, @rows_inserted OUTPUT, @rows_updated OUTPUT;
--
-- "Exact duplicate rows -> one row per business key" and "corrections: the existing row updated, not
-- duplicated; the version from the latest landing date wins" (brief, data-quality problems). In one
-- transaction:
--   1. log the row rules of the file to audit.dq_error (209), unless @log_rules = 0;
--   2. take the file's rows from the clean view (205) that have no REJECT there;
--   3. per business key keep the LAST row of the file (highest source_row_num); an earlier copy of the
--      same key is an exact duplicate (same values) or an earlier version of it;
--   4. compare that row with silver:
--        INSERTED   the key is new;
--        DUPLICATE  silver already holds exactly these values (a re-sent row, a reprocessed file);
--        OUTDATED   the values differ, but silver's row comes from a LATER landing date, so it stays
--                   (a file replayed after a newer one: the latest landing date wins, whatever the order
--                   the files are processed in);
--        UPDATED    otherwise: the row is a correction, silver's row is overwritten in place;
--   5. write the INSERTED and UPDATED rows, and check that every row received is counted exactly once:
--        received = rejected + duplicate + outdated + inserted + updated.
--      For reconciliation (Task 23) "duplicates removed" = duplicate + outdated. Warned rows are loaded,
--      so they are inside inserted / updated / duplicate as well. The counts are kept in audit.silver_load
--      (one row per run, file and table), in the same transaction.
--
-- "Changed" means a column that silver's row_hash covers differs (read from the catalog, so it can never
-- drift from the hash): customer.updated_at_source is not one of them, so a customer re-sent with only a
-- new timestamp is a DUPLICATE. Text is compared with a binary collation, because the database collation
-- ignores case ('Smith' = 'SMITH').
--
-- One procedure for the six silver tables, driven by the catalog: the key is silver's primary key, the
-- columns are silver's non-computed business columns, and the clean view supplies them under the same
-- names. The table name is checked against a fixed list before it is used in dynamic SQL.
--
-- Silver load order within one landing date (ADR 0012), because the rules read silver:
--   store_master, erp_category, erp_product, crm_customer, pos_sales,
--   EXEC silver.usp_recheck_late_returns, returns.
CREATE OR ALTER PROCEDURE silver.usp_load_table
    @file_id        int,
    @table_name     varchar(128),                    -- bronze table, e.g. pos_sales, erp_product
    @run_id         int,
    @log_rules      bit = 1,                         -- 0: dq_error is already up to date (late returns)
    @rows_received  int = NULL OUTPUT,
    @rows_rejected  int = NULL OUTPUT,
    @rows_warned    int = NULL OUTPUT,
    @rows_duplicate int = NULL OUTPUT,
    @rows_outdated  int = NULL OUTPUT,
    @rows_inserted  int = NULL OUTPUT,
    @rows_updated   int = NULL OUTPUT
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;                               -- any error rolls the whole file of this table back

    DECLARE @silver sysname = CASE @table_name
        WHEN 'store_master' THEN N'store'
        WHEN 'erp_category' THEN N'category'
        WHEN 'erp_product'  THEN N'product'
        WHEN 'crm_customer' THEN N'customer'
        WHEN 'pos_sales'    THEN N'sales_line'
        WHEN 'returns'      THEN N'return_line'
    END;
    IF @silver IS NULL
        THROW 50031, N'usp_load_table: @table_name must be a bronze table with data rows.', 1;
    IF NOT EXISTS (SELECT 1 FROM audit.file_log WHERE file_id = @file_id AND status = 'LOADED')
        THROW 50032, N'usp_load_table: @file_id must be a LOADED file.', 1;

    -- Silver's business columns: not computed, not lineage. is_compared = covered by row_hash.
    DECLARE @target int = OBJECT_ID(N'silver.' + @silver);
    DECLARE @columns TABLE (column_id int PRIMARY KEY, name sysname, is_key bit, is_compared bit, is_text bit);
    INSERT @columns (column_id, name, is_key, is_compared, is_text)
    SELECT c.column_id, c.name,
           IIF(EXISTS (SELECT 1 FROM sys.indexes AS i
                       JOIN sys.index_columns AS ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
                       WHERE i.object_id = @target AND i.is_primary_key = 1 AND ic.column_id = c.column_id), 1, 0),
           IIF(EXISTS (SELECT 1 FROM sys.sql_expression_dependencies AS d
                       WHERE d.referencing_id = @target
                         AND d.referencing_minor_id = COLUMNPROPERTY(@target, 'row_hash', 'ColumnId')
                         AND d.referenced_id = @target AND d.referenced_minor_id = c.column_id), 1, 0),
           IIF(TYPE_NAME(c.system_type_id) IN ('char', 'varchar', 'nchar', 'nvarchar'), 1, 0)
    FROM sys.columns AS c
    WHERE c.object_id = @target AND c.is_computed = 0
      AND c.name NOT IN ('landing_date', 'file_id', 'source_row_num', 'run_id', 'created_at', 'updated_at');

    -- Pieces of the statements; {a} and {b} are replaced by table aliases.
    DECLARE @list nvarchar(max), @keys nvarchar(max), @key_on nvarchar(max), @set nvarchar(max),
            @compared nvarchar(max), @first_key sysname;
    SELECT @list     = STRING_AGG(CAST(QUOTENAME(name) AS nvarchar(max)), N', ') WITHIN GROUP (ORDER BY column_id),
           @keys     = STRING_AGG(IIF(is_key = 1, CAST(N'v.' + QUOTENAME(name) AS nvarchar(max)), NULL), N', ')
                           WITHIN GROUP (ORDER BY column_id),
           @key_on   = STRING_AGG(IIF(is_key = 1, CAST(N'{a}.' + QUOTENAME(name) + N' = {b}.' + QUOTENAME(name)
                           AS nvarchar(max)), NULL), N' AND ') WITHIN GROUP (ORDER BY column_id),
           @set      = STRING_AGG(IIF(is_key = 0, CAST(QUOTENAME(name) + N' = w.' + QUOTENAME(name)
                           AS nvarchar(max)), NULL), N', ') WITHIN GROUP (ORDER BY column_id),
           @compared = STRING_AGG(IIF(is_compared = 1, CAST(N'{a}.' + QUOTENAME(name)
                           + IIF(is_text = 1, N' COLLATE Latin1_General_100_BIN2', N'') AS nvarchar(max)), NULL), N', ')
                           WITHIN GROUP (ORDER BY column_id),
           @first_key = MIN(IIF(is_key = 1, QUOTENAME(name), NULL))
    FROM @columns;

    DECLARE @sql nvarchar(max) = N'
    SELECT @received = COUNT(*) FROM bronze.' + QUOTENAME(@table_name) + N' WHERE file_id = @file_id;

    -- the file''s rows with no REJECT, typed like silver (SELECT TOP (0) ... INTO copies silver''s types)
    SELECT TOP (0) ' + @list + N', landing_date, file_id, source_row_num,
           CAST(0 AS bigint) AS rn, CAST(NULL AS varchar(10)) AS outcome
    INTO #v FROM silver.' + QUOTENAME(@silver) + N';

    INSERT #v (' + @list + N', landing_date, file_id, source_row_num, rn)
    SELECT ' + REPLACE(@list, N'[', N'v.[') + N', v.landing_date, v.file_id, v.source_row_num,
           ROW_NUMBER() OVER (PARTITION BY ' + @keys + N' ORDER BY v.source_row_num DESC)
    FROM silver.' + QUOTENAME(N'v_clean_' + @table_name) + N' AS v
    WHERE v.file_id = @file_id
      AND NOT EXISTS (SELECT 1 FROM audit.dq_error AS e
                      WHERE e.file_id = @file_id AND e.table_name = @table_name
                        AND e.source_row_num = v.source_row_num AND e.severity = ''REJECT'');

    -- an earlier copy of a key in the same file: the same values as the last copy, or an earlier version
    UPDATE d SET outcome = IIF(EXISTS (SELECT ' + REPLACE(@compared, N'{a}', N'd') + N'
                                       EXCEPT
                                       SELECT ' + REPLACE(@compared, N'{a}', N'w') + N'), ''UPDATED'', ''DUPLICATE'')
    FROM #v AS d
    JOIN #v AS w ON ' + REPLACE(REPLACE(@key_on, N'{a}', N'd'), N'{b}', N'w') + N' AND w.rn = 1
    WHERE d.rn > 1;

    -- the last copy of a key, against silver
    UPDATE w SET outcome = CASE
            WHEN t.' + @first_key + N' IS NULL THEN ''INSERTED''
            WHEN NOT EXISTS (SELECT ' + REPLACE(@compared, N'{a}', N'w') + N'
                             EXCEPT
                             SELECT ' + REPLACE(@compared, N'{a}', N't') + N') THEN ''DUPLICATE''
            WHEN w.landing_date < t.landing_date THEN ''OUTDATED''
            ELSE ''UPDATED'' END
    FROM #v AS w
    LEFT JOIN silver.' + QUOTENAME(@silver) + N' AS t ON ' + REPLACE(REPLACE(@key_on, N'{a}', N't'), N'{b}', N'w') + N'
    WHERE w.rn = 1;

    UPDATE t SET ' + @set + N', landing_date = w.landing_date, file_id = w.file_id,
                 source_row_num = w.source_row_num, run_id = @run_id, updated_at = SYSDATETIME()
    FROM silver.' + QUOTENAME(@silver) + N' AS t
    JOIN #v AS w ON ' + REPLACE(REPLACE(@key_on, N'{a}', N't'), N'{b}', N'w') + N'
    WHERE w.rn = 1 AND w.outcome = ''UPDATED'';

    INSERT silver.' + QUOTENAME(@silver) + N' (' + @list + N', landing_date, file_id, source_row_num, run_id)
    SELECT ' + @list + N', landing_date, file_id, source_row_num, @run_id
    FROM #v
    WHERE rn = 1 AND outcome = ''INSERTED'';

    SELECT @duplicate = ISNULL(SUM(IIF(outcome = ''DUPLICATE'', 1, 0)), 0),
           @outdated  = ISNULL(SUM(IIF(outcome = ''OUTDATED'', 1, 0)), 0),
           @inserted  = ISNULL(SUM(IIF(outcome = ''INSERTED'', 1, 0)), 0),
           @updated   = ISNULL(SUM(IIF(outcome = ''UPDATED'', 1, 0)), 0)
    FROM #v;';

    BEGIN TRANSACTION;

    IF @log_rules = 1
        EXEC silver.usp_log_row_rules @file_id, @table_name, @run_id;

    -- rows, not rules: a row that breaks two rules is one rejected row (warned rows are never rejected, 208)
    SELECT @rows_rejected = ISNULL(SUM(has_reject), 0),
           @rows_warned   = ISNULL(SUM(has_warning), 0)
    FROM (
        SELECT MAX(IIF(severity = 'REJECT', 1, 0)) AS has_reject,
               MAX(IIF(severity = 'WARN', 1, 0))   AS has_warning
        FROM audit.dq_error
        WHERE file_id = @file_id AND table_name = @table_name
        GROUP BY source_row_num
    ) AS per_row;

    EXEC sys.sp_executesql @sql,
        N'@file_id int, @table_name varchar(128), @run_id int, @received int OUTPUT, @duplicate int OUTPUT,
          @outdated int OUTPUT, @inserted int OUTPUT, @updated int OUTPUT',
        @file_id, @table_name, @run_id, @rows_received OUTPUT, @rows_duplicate OUTPUT, @rows_outdated OUTPUT,
        @rows_inserted OUTPUT, @rows_updated OUTPUT;

    -- "no row disappears silently" (brief 3.1): every row received is counted exactly once
    IF @rows_received <> @rows_rejected + @rows_duplicate + @rows_outdated + @rows_inserted + @rows_updated
    BEGIN
        DECLARE @message nvarchar(400) = CONCAT(N'usp_load_table: file ', @file_id, N' ', @table_name,
            N' received ', @rows_received, N' rows but counted ', @rows_rejected, N' rejected + ',
            @rows_duplicate, N' duplicate + ', @rows_outdated, N' outdated + ', @rows_inserted, N' inserted + ',
            @rows_updated, N' updated.');
        THROW 50033, @message, 1;                    -- XACT_ABORT: nothing of this file is kept
    END;

    -- The counts for reconciliation (Task 23, ADR 0016), committed with the rows they describe. A call with
    -- @log_rules = 0 is the late-return re-check: those rows were counted when their file was loaded, and
    -- the re-check records the ones it loads itself (rows_late_loaded).
    IF @log_rules = 1
    BEGIN
        UPDATE audit.silver_load
        SET rows_received = @rows_received, rows_rejected = @rows_rejected, rows_warned = @rows_warned,
            rows_duplicate = @rows_duplicate, rows_outdated = @rows_outdated, rows_inserted = @rows_inserted,
            rows_updated = @rows_updated, loaded_at = SYSDATETIME()
        WHERE run_id = @run_id AND file_id = @file_id AND table_name = @table_name;
        IF @@ROWCOUNT = 0
            INSERT audit.silver_load (run_id, file_id, table_name, rows_received, rows_rejected, rows_warned,
                                      rows_duplicate, rows_outdated, rows_inserted, rows_updated)
            VALUES (@run_id, @file_id, @table_name, @rows_received, @rows_rejected, @rows_warned,
                    @rows_duplicate, @rows_outdated, @rows_inserted, @rows_updated);
    END;

    COMMIT TRANSACTION;
END;
GO

-- Late-arriving orders (brief: "loaded correctly whenever they arrive", ADR 0012 decision 8).
--
--   EXEC silver.usp_recheck_late_returns @run_id, @rows_loaded OUTPUT;
--
-- A return that lands before its sale is rejected as RETURN_ORDER_ORPHAN. Once the sale line is in silver,
-- this procedure checks those returns again and loads the ones that now pass. Call it every run, after the
-- sales of the day and before the day's returns file, so returns load in landing order.
--
-- Only the waiting rows are checked again, never their whole file: a return already loaded from that file
-- would otherwise be counted against the returns that came after it. Their old findings are replaced by
-- the new ones (run_id = this run), then usp_load_table loads the file with @log_rules = 0: the rows
-- already in silver come out as DUPLICATE (or OUTDATED), so only the late returns are written.
-- A return whose sale never comes (SO99999999) stays rejected and is looked at again on every run: a
-- cheap lookup, as only returns rejected as orphans whose sale line is now in silver are taken.
CREATE OR ALTER PROCEDURE silver.usp_recheck_late_returns
    @run_id      int,
    @rows_loaded int = NULL OUTPUT                   -- late returns that passed and are now in silver
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    SET @rows_loaded = 0;

    SELECT DISTINCT e.file_id, e.source_row_num
    INTO #late
    FROM audit.dq_error AS e
    JOIN silver.v_clean_returns AS v ON v.file_id = e.file_id AND v.source_row_num = e.source_row_num
    CROSS APPLY (SELECT CAST(IIF(LEN(v.order_id) <= 20, v.order_id, NULL) AS varchar(20)) AS order_id) AS k
    WHERE e.table_name = 'returns' AND e.rule_code = 'RETURN_ORDER_ORPHAN'
      AND EXISTS (SELECT 1 FROM silver.sales_line AS s
                  WHERE s.order_id = k.order_id AND s.line_number = v.line_number);

    DECLARE @file_id int, @inserted int;
    DECLARE files CURSOR LOCAL FAST_FORWARD FOR
        SELECT l.file_id
        FROM #late AS l
        JOIN audit.file_log AS f ON f.file_id = l.file_id
        GROUP BY l.file_id, f.landing_date
        ORDER BY f.landing_date, l.file_id;          -- oldest first: returns count in landing order
    OPEN files;
    FETCH NEXT FROM files INTO @file_id;
    WHILE @@FETCH_STATUS = 0
    BEGIN
        BEGIN TRANSACTION;

        DELETE e
        FROM audit.dq_error AS e
        JOIN #late AS l ON l.file_id = e.file_id AND l.source_row_num = e.source_row_num
        WHERE e.file_id = @file_id AND e.table_name = 'returns';

        INSERT audit.dq_error (run_id, file_id, table_name, source_row_num, rule_code, column_name, bad_value,
                               severity)
        SELECT @run_id, @file_id, 'returns', f.source_row_num, f.rule_code, f.column_name,
               LEFT(f.bad_value, 400), r.severity
        FROM (SELECT source_row_num, rule_code, column_name, bad_value FROM silver.fn_reject_returns(@file_id)
              UNION ALL
              SELECT source_row_num, rule_code, column_name, bad_value FROM silver.fn_warn_returns(@file_id)) AS f
        JOIN #late AS l ON l.file_id = @file_id AND l.source_row_num = f.source_row_num
        JOIN audit.dq_rule AS r ON r.rule_code = f.rule_code;

        EXEC silver.usp_load_table @file_id, 'returns', @run_id, @log_rules = 0, @rows_inserted = @inserted OUTPUT;
        SET @rows_loaded += @inserted;

        -- for reconciliation (ADR 0016): loaded by this run, but received (and counted rejected) by an earlier one
        IF @inserted > 0
        BEGIN
            UPDATE audit.silver_load SET rows_late_loaded += @inserted
            WHERE run_id = @run_id AND file_id = @file_id AND table_name = 'returns';
            IF @@ROWCOUNT = 0
                INSERT audit.silver_load (run_id, file_id, table_name, rows_received, rows_rejected, rows_warned,
                                          rows_duplicate, rows_outdated, rows_inserted, rows_updated,
                                          rows_late_loaded)
                VALUES (@run_id, @file_id, 'returns', 0, 0, 0, 0, 0, 0, 0, @inserted);
        END;

        COMMIT TRANSACTION;
        FETCH NEXT FROM files INTO @file_id;
    END;
    CLOSE files;
    DEALLOCATE files;
END;
GO
