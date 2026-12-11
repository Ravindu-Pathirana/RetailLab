-- Data-quality scores, reconciliation and load watermarks (brief 3.3, 3.4, 4.4, 5.2).
-- Runs after 010_audit_tables.sql. Every script must be re-runnable: guarded CREATEs only.

-- One row per source per run: rows received = rejected + duplicates removed + new + updates.
-- Rows loaded with a warning count as loaded (new or updated), not as rejected.
IF OBJECT_ID(N'audit.reconciliation') IS NULL
CREATE TABLE audit.reconciliation (
    run_id             int          NOT NULL
        CONSTRAINT FK_audit_reconciliation_run REFERENCES audit.run (run_id),
    source_name        varchar(50)  NOT NULL,
    rows_received      int          NOT NULL,        -- rows in bronze for this run's files
    rows_rejected      int          NOT NULL,        -- rows with at least one REJECT rule
    duplicates_removed int          NOT NULL,        -- same business key twice in the batch
    rows_inserted      int          NOT NULL,        -- new business keys
    rows_updated       int          NOT NULL,        -- business key already loaded (corrections)
    rows_unexplained   AS (rows_received - rows_rejected - duplicates_removed - rows_inserted - rows_updated)
        PERSISTED,
    is_balanced        AS (CONVERT(bit, CASE WHEN rows_received = rows_rejected + duplicates_removed
                                                                + rows_inserted + rows_updated
                                             THEN 1 ELSE 0 END)) PERSISTED,
    computed_at        datetime2(3) NOT NULL CONSTRAINT DF_audit_reconciliation_computed DEFAULT SYSDATETIME(),
    CONSTRAINT PK_audit_reconciliation PRIMARY KEY (run_id, source_name),
    CONSTRAINT CK_audit_reconciliation_counts CHECK (
        rows_received >= 0 AND rows_rejected >= 0 AND duplicates_removed >= 0
        AND rows_inserted >= 0 AND rows_updated >= 0)
);
GO

-- One row per source per run, shown in the report; a score below DQ_SCORE_ALERT_THRESHOLD
-- sends an alert. How the score is computed from the counts is decided in the DQ-score task;
-- the counts are stored so the score can always be explained.
IF OBJECT_ID(N'audit.dq_score') IS NULL
CREATE TABLE audit.dq_score (
    run_id          int          NOT NULL CONSTRAINT FK_audit_dq_score_run REFERENCES audit.run (run_id),
    source_name     varchar(50)  NOT NULL,
    rows_checked    int          NOT NULL,
    rows_rejected   int          NOT NULL,
    rows_warned     int          NOT NULL,           -- loaded, but broke a WARN rule
    score           decimal(5,4) NOT NULL,           -- 0.0000 to 1.0000
    threshold       decimal(5,4) NOT NULL,           -- the alert threshold in force for this run
    is_below_threshold AS (CONVERT(bit, CASE WHEN score < threshold THEN 1 ELSE 0 END)) PERSISTED,
    computed_at     datetime2(3) NOT NULL CONSTRAINT DF_audit_dq_score_computed DEFAULT SYSDATETIME(),
    CONSTRAINT PK_audit_dq_score PRIMARY KEY (run_id, source_name),
    CONSTRAINT CK_audit_dq_score_range CHECK (score BETWEEN 0 AND 1 AND threshold BETWEEN 0 AND 1),
    CONSTRAINT CK_audit_dq_score_counts CHECK (
        rows_checked >= 0 AND rows_rejected BETWEEN 0 AND rows_checked
        AND rows_warned BETWEEN 0 AND rows_checked)
);
GO

-- High-water mark per incremental process (e.g. 'gold.fact_sales'): the highest file_load_id
-- already processed. file_load_id only grows and every silver row keeps the file_load_id that
-- last wrote it, so "silver rows with file_load_id > mark" also picks up corrections.
-- Move the mark in the same transaction as the load it describes.
IF OBJECT_ID(N'audit.watermark') IS NULL
CREATE TABLE audit.watermark (
    process_name      varchar(100) NOT NULL CONSTRAINT PK_audit_watermark PRIMARY KEY,
    last_file_load_id int          NOT NULL CONSTRAINT DF_audit_watermark_last DEFAULT 0,
    last_landing_date date         NULL,             -- landing date of that file, for freshness
    last_run_id       int          NULL CONSTRAINT FK_audit_watermark_run REFERENCES audit.run (run_id),
    updated_at        datetime2(3) NOT NULL CONSTRAINT DF_audit_watermark_updated DEFAULT SYSDATETIME()
);
GO
