-- Reconciliation per source per run (Task 23, requirement 3.3, ADR 0016).
--
--   EXEC audit.usp_reconcile_run @run_id, @sources_unbalanced OUTPUT;
--
-- "For every source: rows received = rows rejected + duplicates removed + new rows loaded + updates
-- applied. An update is a row whose business key is already loaded, such as a corrected order line. Rows
-- loaded with a warning count as loaded." (brief 3.3)
--
-- Call it once a run has loaded its files into silver (after the late-return re-check and the returns).
-- It writes one audit.reconciliation row per source that had a file in the run, replacing the run's rows
-- if it is called again:
--   rows_received   counted in bronze: the rows of the files this run loaded into bronze, or loaded into
--                   silver again (a reprocessed file). Not taken from the silver load;
--   rows_waiting    the part of rows_received with no silver load at all yet: the step was skipped (it
--                   waits for a step that failed) or failed itself, and the next run loads it (failure
--                   containment, Task 38, ADR 0033). The same test as transform.waiting_for_silver;
--   the rest        summed from audit.silver_load (the silver load's own counts, sql/silver/210) for this
--                   run: rejected, duplicate + outdated (= duplicates removed), inserted (new), updated,
--                   warned (inside the others), late loaded (returns of earlier runs, outside the balance);
--   files_*         this run's files by status: a whole file rejected or skipped as re-sent never reaches
--                   bronze, so it adds no rows.
-- The CRM header (bronze.crm_extract) is one row about the file, not a customer, so it is not counted.
-- Lives with the silver scripts because it reads bronze and silver (audit builds first).
CREATE OR ALTER PROCEDURE audit.usp_reconcile_run
    @run_id             int,
    @sources_unbalanced int = NULL OUTPUT            -- sources whose rows do not add up (0 = all balanced)
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    IF NOT EXISTS (SELECT 1 FROM audit.etl_run WHERE run_id = @run_id)
    BEGIN
        DECLARE @message nvarchar(200) = CONCAT(N'usp_reconcile_run: run ', @run_id, N' does not exist.');
        THROW 50041, @message, 1;
    END;

    -- the files whose rows this run received
    SELECT file_id INTO #scope FROM audit.file_log WHERE run_id = @run_id AND status = 'LOADED'
    UNION
    SELECT file_id FROM audit.silver_load WHERE run_id = @run_id AND rows_received > 0;

    -- their rows, counted in bronze, per file and bronze table with data rows
    SELECT file_id, table_name, rows_received
    INTO #received
    FROM (
        SELECT file_id, 'store_master' AS table_name, COUNT(*) AS rows_received
        FROM bronze.store_master WHERE file_id IN (SELECT file_id FROM #scope) GROUP BY file_id
        UNION ALL
        SELECT file_id, 'erp_category', COUNT(*)
        FROM bronze.erp_category WHERE file_id IN (SELECT file_id FROM #scope) GROUP BY file_id
        UNION ALL
        SELECT file_id, 'erp_product', COUNT(*)
        FROM bronze.erp_product WHERE file_id IN (SELECT file_id FROM #scope) GROUP BY file_id
        UNION ALL
        SELECT file_id, 'crm_customer', COUNT(*)
        FROM bronze.crm_customer WHERE file_id IN (SELECT file_id FROM #scope) GROUP BY file_id
        UNION ALL
        SELECT file_id, 'pos_sales', COUNT(*)
        FROM bronze.pos_sales WHERE file_id IN (SELECT file_id FROM #scope) GROUP BY file_id
        UNION ALL
        SELECT file_id, 'returns', COUNT(*)
        FROM bronze.[returns] WHERE file_id IN (SELECT file_id FROM #scope) GROUP BY file_id
    ) AS b;

    -- per source: bronze rows beside the silver load's counts. A full join: a file in bronze with no
    -- silver load, and a late-return re-check of an earlier run's file (no rows received here), both count.
    SELECT f.source_name,
           SUM(ISNULL(r.rows_received, 0))   AS rows_received,
           SUM(ISNULL(l.rows_rejected, 0))   AS rows_rejected,
           SUM(ISNULL(l.rows_duplicate, 0))  AS rows_duplicate,
           SUM(ISNULL(l.rows_outdated, 0))   AS rows_outdated,
           SUM(ISNULL(l.rows_inserted, 0))   AS rows_inserted,
           SUM(ISNULL(l.rows_updated, 0))    AS rows_updated,
           SUM(ISNULL(l.rows_warned, 0))     AS rows_warned,
           SUM(ISNULL(l.rows_late_loaded, 0)) AS rows_late_loaded,
           SUM(IIF(r.rows_received IS NOT NULL AND w.file_id IS NULL, r.rows_received, 0)) AS rows_waiting
    INTO #rows
    FROM #received AS r
    FULL JOIN (SELECT * FROM audit.silver_load WHERE run_id = @run_id) AS l
        ON l.file_id = r.file_id AND l.table_name = r.table_name
    LEFT JOIN (SELECT DISTINCT file_id, table_name FROM audit.silver_load    -- loaded into silver by any run
               WHERE file_id IN (SELECT file_id FROM #scope)) AS w
        ON w.file_id = r.file_id AND w.table_name = r.table_name
    JOIN audit.file_log AS f ON f.file_id = COALESCE(r.file_id, l.file_id)
    GROUP BY f.source_name;

    SELECT source_name,
           SUM(IIF(status = 'LOADED', 1, 0))            AS files_loaded,
           SUM(IIF(status = 'REJECTED', 1, 0))          AS files_rejected,
           SUM(IIF(status = 'SKIPPED_DUPLICATE', 1, 0)) AS files_skipped
    INTO #files
    FROM audit.file_log
    WHERE run_id = @run_id
    GROUP BY source_name;

    BEGIN TRANSACTION;

    DELETE audit.reconciliation WHERE run_id = @run_id;

    INSERT audit.reconciliation (run_id, source_name, files_loaded, files_rejected, files_skipped,
                                 rows_received, rows_rejected, rows_duplicate, rows_outdated, rows_inserted,
                                 rows_updated, rows_warned, rows_late_loaded, rows_waiting)
    SELECT @run_id, s.source_name,
           ISNULL(f.files_loaded, 0), ISNULL(f.files_rejected, 0), ISNULL(f.files_skipped, 0),
           ISNULL(r.rows_received, 0), ISNULL(r.rows_rejected, 0), ISNULL(r.rows_duplicate, 0),
           ISNULL(r.rows_outdated, 0), ISNULL(r.rows_inserted, 0), ISNULL(r.rows_updated, 0),
           ISNULL(r.rows_warned, 0), ISNULL(r.rows_late_loaded, 0), ISNULL(r.rows_waiting, 0)
    FROM (SELECT source_name FROM #files UNION SELECT source_name FROM #rows) AS s
    LEFT JOIN #files AS f ON f.source_name = s.source_name
    LEFT JOIN #rows AS r ON r.source_name = s.source_name;

    SELECT @sources_unbalanced = COUNT(*)
    FROM audit.reconciliation
    WHERE run_id = @run_id AND is_balanced = 0;

    COMMIT TRANSACTION;
END;
GO
