-- Views over the audit tables. Re-runnable: CREATE OR ALTER.

-- Schema drift (Task 9, requirement 1.3): every column a source sent that its contract does not
-- know, with the file it first appeared in. Read from audit.file_log.schema_drift, the JSON
-- {"table":["column",...]} the loader writes for each file (validate.FileValidation.drift_json).
-- Only LOADED files count: their extra columns are in bronze extra_columns, so nothing was lost.
CREATE OR ALTER VIEW audit.v_schema_drift
AS
WITH drift AS (
    SELECT f.source_name,
           t.[key]        AS table_name,
           c.[value]      AS column_name,
           f.file_id,
           f.file_name,
           f.landing_date
    FROM audit.file_log AS f
    CROSS APPLY OPENJSON(f.schema_drift) AS t
    CROSS APPLY OPENJSON(t.[value]) AS c
    WHERE f.status = 'LOADED'
      AND f.schema_drift IS NOT NULL
)
SELECT d.source_name,
       d.table_name,
       d.column_name,
       MIN(d.landing_date)        AS first_seen_date,
       MAX(d.landing_date)        AS last_seen_date,
       COUNT(*)                   AS files_with_column,
       first_file.file_name       AS first_seen_file,
       first_file.file_id         AS first_seen_file_id
FROM drift AS d
CROSS APPLY (
    SELECT TOP (1) x.file_name, x.file_id
    FROM drift AS x
    WHERE x.source_name = d.source_name AND x.table_name = d.table_name AND x.column_name = d.column_name
    ORDER BY x.landing_date, x.file_id
) AS first_file
GROUP BY d.source_name, d.table_name, d.column_name, first_file.file_name, first_file.file_id;
GO
