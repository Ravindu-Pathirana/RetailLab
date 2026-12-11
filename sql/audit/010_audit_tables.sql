-- Audit trail: what ran, which files, how many rows, what failed (brief 5.2).
-- See Docs/adr/0003-idempotent-file-loading-and-audit.md.
--
-- Names used here vs. the brief's reference diagram:
--   audit.run          = etl_run      one row per pipeline run (one --as-of date)
--   audit.step         = step_log     one row per step of a run (bronze, silver, gold, dq, alerts)
--   audit.file_load    = file_log     one row per file seen in Landing, with its outcome
--   audit.rejected_row = dq_error     one row per rule broken by a row (silver), REJECT or WARN
-- Quality, reconciliation and watermarks are in 020_quality_and_watermarks.sql.
-- Every script must be re-runnable: guarded CREATEs only.

IF OBJECT_ID(N'audit.run') IS NULL
CREATE TABLE audit.run (
    run_id          int IDENTITY(1,1) CONSTRAINT PK_audit_run PRIMARY KEY,
    as_of_date      date           NOT NULL,         -- business (landing) date processed
    trigger_type    varchar(20)    NOT NULL
        CONSTRAINT CK_audit_run_trigger CHECK (trigger_type IN ('MANUAL', 'AGENT', 'TEST')),
    status          varchar(20)    NOT NULL
        CONSTRAINT CK_audit_run_status CHECK (status IN ('RUNNING', 'SUCCEEDED', 'FAILED')),
    started_at      datetime2(3)   NOT NULL CONSTRAINT DF_audit_run_started DEFAULT SYSDATETIME(),
    finished_at     datetime2(3)   NULL,
    host_name       nvarchar(128)  NOT NULL CONSTRAINT DF_audit_run_host DEFAULT HOST_NAME(),
    message         nvarchar(4000) NULL               -- failure summary, if any
);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_audit_run_as_of')
CREATE INDEX IX_audit_run_as_of ON audit.run (as_of_date, status);
GO

IF OBJECT_ID(N'audit.file_load') IS NULL
CREATE TABLE audit.file_load (
    file_load_id    int IDENTITY(1,1) CONSTRAINT PK_audit_file_load PRIMARY KEY,
    run_id          int            NOT NULL CONSTRAINT FK_audit_file_load_run REFERENCES audit.run (run_id),
    source_name     varchar(50)    NOT NULL,         -- contract / Landing folder name
    file_name       nvarchar(260)  NOT NULL,
    relative_path   nvarchar(400)  NOT NULL,         -- source\yyyy\mm\dd\file
    landing_date    date           NOT NULL,         -- from the folder, not the file name
    file_hash       char(64)       NOT NULL,         -- SHA-256 of the file bytes, lower-case hex
    file_size_bytes bigint         NOT NULL,
    status          varchar(20)    NOT NULL
        CONSTRAINT CK_audit_file_load_status
        CHECK (status IN ('STARTED', 'LOADED', 'REJECTED', 'SKIPPED_DUPLICATE', 'FAILED')),
    rows_read       int            NULL,             -- data rows in the file (all tables/sheets)
    reject_reason   nvarchar(1000) NULL,             -- REJECTED / FAILED only
    schema_drift    nvarchar(1000) NULL,             -- extra columns seen, if any
    started_at      datetime2(3)   NOT NULL CONSTRAINT DF_audit_file_load_started DEFAULT SYSDATETIME(),
    finished_at     datetime2(3)   NULL,
    CONSTRAINT CK_audit_file_load_reason
        CHECK (status NOT IN ('REJECTED', 'FAILED') OR reject_reason IS NOT NULL)
);
GO

-- A hash may be LOADED only once: this is what makes re-sent files detectable (ADR 0003).
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UX_audit_file_load_hash_loaded')
CREATE UNIQUE INDEX UX_audit_file_load_hash_loaded
    ON audit.file_load (file_hash) WHERE status = 'LOADED';
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_audit_file_load_run')
CREATE INDEX IX_audit_file_load_run ON audit.file_load (run_id);
GO

-- Freshness and late / missing files: latest landing date per source.
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_audit_file_load_source_date')
CREATE INDEX IX_audit_file_load_source_date
    ON audit.file_load (source_name, landing_date) INCLUDE (status);
GO

IF OBJECT_ID(N'audit.step') IS NULL
CREATE TABLE audit.step (
    step_id         int IDENTITY(1,1) CONSTRAINT PK_audit_step PRIMARY KEY,
    run_id          int            NOT NULL CONSTRAINT FK_audit_step_run REFERENCES audit.run (run_id),
    step_name       varchar(100)   NOT NULL,         -- e.g. bronze, silver.usp_load_pos_sales
    source_name     varchar(50)    NULL,             -- NULL for run-wide steps (gold, alerts)
    file_load_id    int            NULL
        CONSTRAINT FK_audit_step_file_load REFERENCES audit.file_load (file_load_id),
    status          varchar(20)    NOT NULL
        CONSTRAINT CK_audit_step_status CHECK (status IN ('RUNNING', 'SUCCEEDED', 'FAILED', 'SKIPPED')),
    rows_affected   int            NULL,
    started_at      datetime2(3)   NOT NULL CONSTRAINT DF_audit_step_started DEFAULT SYSDATETIME(),
    finished_at     datetime2(3)   NULL,
    error_message   nvarchar(4000) NULL
);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_audit_step_run')
CREATE INDEX IX_audit_step_run ON audit.step (run_id);
GO

IF OBJECT_ID(N'audit.rejected_row') IS NULL
CREATE TABLE audit.rejected_row (
    rejected_row_id bigint IDENTITY(1,1) CONSTRAINT PK_audit_rejected_row PRIMARY KEY,
    file_load_id    int            NOT NULL
        CONSTRAINT FK_audit_rejected_row_file REFERENCES audit.file_load (file_load_id),
    source_row_num  int            NOT NULL,         -- row in the source file (bronze.source_row_num)
    rule_code       varchar(50)    NOT NULL,         -- e.g. SALES_QTY_MISSING, ORPHAN_PRODUCT
    column_name     varchar(128)   NULL,
    bad_value       nvarchar(400)  NULL,
    severity        varchar(10)    NOT NULL
        CONSTRAINT CK_audit_rejected_row_severity CHECK (severity IN ('REJECT', 'WARN')),
    logged_at       datetime2(3)   NOT NULL CONSTRAINT DF_audit_rejected_row_logged DEFAULT SYSDATETIME()
);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_audit_rejected_row_file')
CREATE INDEX IX_audit_rejected_row_file ON audit.rejected_row (file_load_id, rule_code);
GO
