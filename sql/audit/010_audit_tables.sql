-- First draft of the audit trail. See docs/adr/0003-idempotent-file-loading-and-audit.md.

IF OBJECT_ID(N'audit.run') IS NULL
CREATE TABLE audit.run (
    run_id          int IDENTITY(1,1) CONSTRAINT PK_audit_run PRIMARY KEY,
    as_of_date      date          NOT NULL,
    trigger_type    varchar(20)   NOT NULL,          -- MANUAL | AGENT | TEST
    status          varchar(20)   NOT NULL,          -- RUNNING | SUCCEEDED | FAILED
    started_at      datetime2(3)  NOT NULL CONSTRAINT DF_audit_run_started DEFAULT SYSDATETIME(),
    finished_at     datetime2(3)  NULL,
    message         nvarchar(4000) NULL
);
GO

IF OBJECT_ID(N'audit.step') IS NULL
CREATE TABLE audit.step (
    step_id         int IDENTITY(1,1) CONSTRAINT PK_audit_step PRIMARY KEY,
    run_id          int           NOT NULL CONSTRAINT FK_audit_step_run REFERENCES audit.run(run_id),
    step_name       varchar(100)  NOT NULL,
    status          varchar(20)   NOT NULL,          -- RUNNING | SUCCEEDED | FAILED | SKIPPED
    rows_affected   int           NULL,
    started_at      datetime2(3)  NOT NULL CONSTRAINT DF_audit_step_started DEFAULT SYSDATETIME(),
    finished_at     datetime2(3)  NULL,
    error_message   nvarchar(4000) NULL
);
GO

IF OBJECT_ID(N'audit.file_load') IS NULL
CREATE TABLE audit.file_load (
    file_load_id    int IDENTITY(1,1) CONSTRAINT PK_audit_file_load PRIMARY KEY,
    run_id          int           NOT NULL CONSTRAINT FK_audit_file_load_run REFERENCES audit.run(run_id),
    source_name     varchar(50)   NOT NULL,
    file_name       nvarchar(260) NOT NULL,
    relative_path   nvarchar(400) NOT NULL,          -- source\yyyy\mm\dd\file
    landing_date    date          NOT NULL,
    file_hash       char(64)      NOT NULL,          -- SHA-256 of file bytes
    file_size_bytes bigint        NOT NULL,
    status          varchar(20)   NOT NULL,          -- STARTED | LOADED | REJECTED | SKIPPED_DUPLICATE
    rows_read       int           NULL,
    reject_reason   nvarchar(1000) NULL,
    schema_drift    nvarchar(1000) NULL,             -- extra columns seen, if any
    started_at      datetime2(3)  NOT NULL CONSTRAINT DF_audit_file_load_started DEFAULT SYSDATETIME(),
    finished_at     datetime2(3)  NULL
);
GO

-- A hash may be LOADED only once: this is what makes re-sent files detectable.
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UX_audit_file_load_hash_loaded')
CREATE UNIQUE INDEX UX_audit_file_load_hash_loaded
    ON audit.file_load (file_hash) WHERE status = 'LOADED';
GO

IF OBJECT_ID(N'audit.rejected_row') IS NULL
CREATE TABLE audit.rejected_row (
    rejected_row_id bigint IDENTITY(1,1) CONSTRAINT PK_audit_rejected_row PRIMARY KEY,
    file_load_id    int           NOT NULL CONSTRAINT FK_audit_rejected_row_file REFERENCES audit.file_load(file_load_id),
    source_row_num  int           NOT NULL,
    rule_code       varchar(50)   NOT NULL,          -- e.g. SALES_QTY_MISSING, ORPHAN_PRODUCT
    column_name     varchar(128)  NULL,
    bad_value       nvarchar(400) NULL,
    severity        varchar(10)   NOT NULL,          -- REJECT | WARN
    logged_at       datetime2(3)  NOT NULL CONSTRAINT DF_audit_rejected_row_logged DEFAULT SYSDATETIME()
);
GO

-- TODO(you): audit.dq_score (source, run_id, score, rows_checked, ...) and
--            audit.reconciliation (received = rejected + duplicates + inserted + updated).
