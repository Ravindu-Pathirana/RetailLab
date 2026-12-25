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

-- Audit trail, one row per step (Task 65, requirement 5.2): "every run, file, step, row count and
-- error is recorded and can be queried". The run, each of its steps (discover, one bronze step per
-- file; later silver, gold, dq, alerts) with rows and error text, and the file a step worked on.
-- A run with no step rows (e.g. one that died at once) still shows, with NULL step columns.
CREATE OR ALTER VIEW audit.v_run_log
AS
SELECT r.run_id,
       r.as_of_date,
       r.trigger_type,
       r.status                                         AS run_status,
       r.host_name,
       s.step_id,
       s.step_name,
       s.source_name,
       s.status                                         AS step_status,
       s.rows_affected,
       s.started_at                                     AS step_started_at,
       s.finished_at                                    AS step_finished_at,
       DATEDIFF(MILLISECOND, s.started_at, s.finished_at) AS step_duration_ms,
       s.error_message,
       f.file_id,
       f.file_name,
       f.status                                         AS file_status,
       f.rows_read,
       f.duplicate_of_file_id
FROM audit.etl_run AS r
LEFT JOIN audit.step_log AS s ON s.run_id = r.run_id
LEFT JOIN audit.file_log AS f ON f.file_id = s.file_id;
GO

-- One row per run: when it ran, how long it took, what happened to the files, rows loaded, failed
-- steps. Answers "when was data last loaded, and was anything rejected?" (brief, question 7).
CREATE OR ALTER VIEW audit.v_run_summary
AS
SELECT r.run_id,
       r.as_of_date,
       r.trigger_type,
       r.run_type,
       r.status,
       r.started_at,
       r.finished_at,
       DATEDIFF(SECOND, r.started_at, r.finished_at)                        AS duration_s,
       ISNULL(f.files_received, 0)                                          AS files_received,
       ISNULL(f.files_loaded, 0)                                            AS files_loaded,
       ISNULL(f.files_skipped_duplicate, 0)                                 AS files_skipped_duplicate,
       ISNULL(f.files_rejected, 0)                                          AS files_rejected,
       ISNULL(f.files_failed, 0)                                            AS files_failed,
       ISNULL(f.rows_loaded, 0)                                             AS rows_loaded,
       ISNULL(s.steps, 0)                                                   AS steps,
       ISNULL(s.steps_failed, 0)                                            AS steps_failed,
       r.message
FROM audit.etl_run AS r
LEFT JOIN (
    SELECT run_id,
           COUNT(*)                                                         AS files_received,
           SUM(CASE WHEN status = 'LOADED' THEN 1 ELSE 0 END)               AS files_loaded,
           SUM(CASE WHEN status = 'SKIPPED_DUPLICATE' THEN 1 ELSE 0 END)    AS files_skipped_duplicate,
           SUM(CASE WHEN status = 'REJECTED' THEN 1 ELSE 0 END)             AS files_rejected,
           SUM(CASE WHEN status = 'FAILED' THEN 1 ELSE 0 END)               AS files_failed,
           SUM(CASE WHEN status = 'LOADED' THEN CAST(rows_read AS bigint) ELSE 0 END) AS rows_loaded
    FROM audit.file_log
    GROUP BY run_id
) AS f ON f.run_id = r.run_id
LEFT JOIN (
    SELECT run_id,
           COUNT(*)                                                         AS steps,
           SUM(CASE WHEN status = 'FAILED' THEN 1 ELSE 0 END)               AS steps_failed
    FROM audit.step_log
    GROUP BY run_id
) AS s ON s.run_id = r.run_id;
GO

-- Row-level data-quality findings in readable form (Task 21, requirement 3.2): one row per rule a bronze row
-- broke, with the rule's description and the source file. Power BI's pipeline page counts rejected rows by
-- rule from it (7.4). A row that breaks two rules is listed twice: count rows with
-- COUNT(DISTINCT CONCAT(file_id, '|', table_name, '|', source_row_num)), or use is_first_rule_of_row = 1.
CREATE OR ALTER VIEW audit.v_dq_error
AS
SELECT e.dq_error_id,
       e.run_id,
       f.source_name,
       f.landing_date,
       e.file_id,
       f.file_name,
       f.relative_path,                                  -- under Archive\ once the file is loaded
       e.table_name,                                     -- bronze.<table_name> holds the whole row
       e.source_row_num,
       e.severity,
       e.rule_code,
       r.description                                     AS rule_description,
       e.column_name,
       e.bad_value,
       CONVERT(bit, CASE WHEN ROW_NUMBER() OVER (PARTITION BY e.file_id, e.table_name, e.source_row_num,
                                                              e.severity
                                                 ORDER BY e.dq_error_id) = 1
                         THEN 1 ELSE 0 END)              AS is_first_rule_of_row,
       e.logged_at
FROM audit.dq_error AS e
JOIN audit.file_log AS f ON f.file_id = e.file_id
JOIN audit.dq_rule AS r ON r.rule_code = e.rule_code;
GO

-- Data-quality score per source per run (Task 24, requirement 3.4, ADR 0017), with the run's date, for the
-- report's pipeline-health page ("what is each source's data-quality score?") and the low-score alert.
CREATE OR ALTER VIEW audit.v_dq_score
AS
SELECT s.run_id,
       e.as_of_date,
       e.status           AS run_status,
       s.source_name,
       s.rows_checked,
       s.rows_rejected,
       s.rows_warned,
       s.files_rejected,
       s.score,
       s.threshold,
       s.is_below_threshold,
       s.computed_at
FROM audit.dq_score AS s
JOIN audit.etl_run AS e ON e.run_id = s.run_id;
GO
