-- Views over bronze. Re-runnable: CREATE OR ALTER. Built after the bronze tables (a view needs
-- the tables it reads to exist), so it lives here and not in sql/audit/.

-- Row counts (Task 15, requirement 1.1): for every LOADED file, the rows the loader logged
-- (file_log.rows_read) against the rows really in bronze for that file_id, all tables together.
-- is_match = 0 means bronze lost or gained rows after the load. The count straight from the file
-- itself is compared by `python -m brightmart check-counts` (it needs the archived file).
CREATE OR ALTER VIEW audit.v_bronze_row_counts
AS
WITH bronze AS (
    SELECT file_id, COUNT_BIG(*) AS n FROM bronze.store_master GROUP BY file_id
    UNION ALL SELECT file_id, COUNT_BIG(*) FROM bronze.erp_product  GROUP BY file_id
    UNION ALL SELECT file_id, COUNT_BIG(*) FROM bronze.erp_category GROUP BY file_id
    UNION ALL SELECT file_id, COUNT_BIG(*) FROM bronze.crm_extract  GROUP BY file_id
    UNION ALL SELECT file_id, COUNT_BIG(*) FROM bronze.crm_customer GROUP BY file_id
    UNION ALL SELECT file_id, COUNT_BIG(*) FROM bronze.pos_sales    GROUP BY file_id
    UNION ALL SELECT file_id, COUNT_BIG(*) FROM bronze.returns      GROUP BY file_id
)
SELECT f.file_id,
       f.run_id,
       f.source_name,
       f.file_name,
       f.landing_date,
       f.rows_read,
       ISNULL(b.bronze_rows, 0)                                        AS bronze_rows,
       CASE WHEN f.rows_read = ISNULL(b.bronze_rows, 0) THEN 1 ELSE 0 END AS is_match
FROM audit.file_log AS f
LEFT JOIN (SELECT file_id, SUM(n) AS bronze_rows FROM bronze GROUP BY file_id) AS b
       ON b.file_id = f.file_id
WHERE f.status = 'LOADED';
GO
