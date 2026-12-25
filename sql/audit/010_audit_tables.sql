-- Audit trail: what ran, which files, how many rows, what failed (brief 3.2-3.4, 4.4, 5.2).
-- See Docs/adr/0003-idempotent-file-loading-and-audit.md.
--
--   audit.etl_run         one row per pipeline run (one --as-of date, one reprocessed file, one rebuilt month)
--   audit.file_log        one row per file seen in Landing: path, content hash, status, reason
--   audit.step_log        one row per step of a run (bronze, silver, gold, dq, alerts)
--   audit.dq_error        one row per rule broken by a row (silver), REJECT or WARN
--   audit.dq_rule         the catalogue of row-level rules: code, source, column, severity, meaning
--   audit.dq_score        data-quality score per source per run
--   audit.watermark       the last point loaded, per incremental process
--   audit.silver_load     the silver load's counts per run, file and bronze table
--   audit.reconciliation  received = rejected + duplicates + new + updates, per source per run
--   audit.gold_reconciliation  gold against silver per check per run: net sales equal to the cent
--   audit.alert_log       one row per alert e-mail a run raised
--   audit.expected_file   the expected-file calendar per source, copied from config/contracts by every run
-- Every script must be re-runnable: guarded CREATEs only.

IF OBJECT_ID(N'audit.etl_run') IS NULL
CREATE TABLE audit.etl_run (
    run_id          int IDENTITY(1,1) CONSTRAINT PK_audit_etl_run PRIMARY KEY,
    as_of_date      date           NOT NULL,         -- business (landing) date processed
    trigger_type    varchar(20)    NOT NULL
        CONSTRAINT CK_audit_etl_run_trigger CHECK (trigger_type IN ('MANUAL', 'AGENT', 'TEST')),
    status          varchar(20)    NOT NULL
        CONSTRAINT CK_audit_etl_run_status CHECK (status IN ('RUNNING', 'SUCCEEDED', 'FAILED')),
    started_at      datetime2(3)   NOT NULL CONSTRAINT DF_audit_etl_run_started DEFAULT SYSDATETIME(),
    finished_at     datetime2(3)   NULL,
    host_name       nvarchar(128)  NOT NULL CONSTRAINT DF_audit_etl_run_host DEFAULT HOST_NAME(),
    message         nvarchar(4000) NULL,              -- failure summary, if any
    -- DAILY: a business date from Landing (run, run-all); REPROCESS: one archived file loaded again
    -- (reprocess-file); REBUILD: one month of the gold facts built again from silver (rebuild-month)
    run_type        varchar(20)    NOT NULL
        CONSTRAINT DF_audit_etl_run_type DEFAULT 'DAILY'
        CONSTRAINT CK_audit_etl_run_type CHECK (run_type IN ('DAILY', 'REPROCESS', 'REBUILD'))
);
GO

-- Upgrade for databases built before Task 39 (reprocess a file, rebuild a month, ADR 0034): every earlier run
-- was a daily run.
IF COL_LENGTH(N'audit.etl_run', N'run_type') IS NULL
    ALTER TABLE audit.etl_run ADD run_type varchar(20) NOT NULL
        CONSTRAINT DF_audit_etl_run_type DEFAULT 'DAILY'
        CONSTRAINT CK_audit_etl_run_type CHECK (run_type IN ('DAILY', 'REPROCESS', 'REBUILD'));
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_audit_etl_run_as_of')
CREATE INDEX IX_audit_etl_run_as_of ON audit.etl_run (as_of_date, status);
GO

IF OBJECT_ID(N'audit.file_log') IS NULL
CREATE TABLE audit.file_log (
    file_id         int IDENTITY(1,1) CONSTRAINT PK_audit_file_log PRIMARY KEY,
    run_id          int            NOT NULL
        CONSTRAINT FK_audit_file_log_run REFERENCES audit.etl_run (run_id),
    source_name     varchar(50)    NOT NULL,         -- contract / Landing folder name
    file_name       nvarchar(260)  NOT NULL,
    relative_path   nvarchar(400)  NOT NULL,         -- source\yyyy\mm\dd\file
    landing_date    date           NOT NULL,         -- from the folder, not the file name
    file_hash       char(64)       NOT NULL,         -- SHA-256 of the file bytes, lower-case hex
    file_size_bytes bigint         NOT NULL,
    status          varchar(20)    NOT NULL
        CONSTRAINT CK_audit_file_log_status
        CHECK (status IN ('STARTED', 'LOADED', 'REJECTED', 'SKIPPED_DUPLICATE', 'FAILED')),
    rows_read       int            NULL,             -- data rows in the file (all tables/sheets)
    reject_reason   nvarchar(1000) NULL,             -- REJECTED / FAILED only
    schema_drift    nvarchar(4000) NULL,             -- extra columns, JSON: {"sales":["channel"]} (Task 9)
    duplicate_of_file_id int       NULL              -- SKIPPED_DUPLICATE: the LOADED file with this hash (Task 12)
        CONSTRAINT FK_audit_file_log_duplicate_of REFERENCES audit.file_log (file_id),
    started_at      datetime2(3)   NOT NULL CONSTRAINT DF_audit_file_log_started DEFAULT SYSDATETIME(),
    finished_at     datetime2(3)   NULL,
    CONSTRAINT CK_audit_file_log_reason
        CHECK (status NOT IN ('REJECTED', 'FAILED') OR reject_reason IS NOT NULL),
    CONSTRAINT CK_audit_file_log_drift_json CHECK (schema_drift IS NULL OR ISJSON(schema_drift) = 1),
    CONSTRAINT CK_audit_file_log_duplicate_of
        CHECK ((status = 'SKIPPED_DUPLICATE' AND duplicate_of_file_id IS NOT NULL)
            OR (status <> 'SKIPPED_DUPLICATE' AND duplicate_of_file_id IS NULL))
);
GO

-- Upgrade for databases built before Task 9 (schema_drift was free text, nvarchar(1000)).
-- COL_LENGTH is in bytes: nvarchar(1000) = 2000. Both steps are skipped once applied.
IF COL_LENGTH(N'audit.file_log', N'schema_drift') = 2000
    ALTER TABLE audit.file_log ALTER COLUMN schema_drift nvarchar(4000) NULL;
GO
IF OBJECT_ID(N'audit.CK_audit_file_log_drift_json') IS NULL
    ALTER TABLE audit.file_log ADD CONSTRAINT CK_audit_file_log_drift_json
        CHECK (schema_drift IS NULL OR ISJSON(schema_drift) = 1);
GO

-- Upgrade for databases built before Task 12: a skipped re-sent file points at the file it repeats.
IF COL_LENGTH(N'audit.file_log', N'duplicate_of_file_id') IS NULL
    ALTER TABLE audit.file_log ADD duplicate_of_file_id int NULL
        CONSTRAINT FK_audit_file_log_duplicate_of REFERENCES audit.file_log (file_id);
GO
IF OBJECT_ID(N'audit.CK_audit_file_log_duplicate_of') IS NULL
    ALTER TABLE audit.file_log ADD CONSTRAINT CK_audit_file_log_duplicate_of
        CHECK ((status = 'SKIPPED_DUPLICATE' AND duplicate_of_file_id IS NOT NULL)
            OR (status <> 'SKIPPED_DUPLICATE' AND duplicate_of_file_id IS NULL));
GO

-- A hash may be LOADED only once: this is what makes re-sent files detectable (ADR 0003).
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UX_audit_file_log_hash_loaded')
CREATE UNIQUE INDEX UX_audit_file_log_hash_loaded
    ON audit.file_log (file_hash) WHERE status = 'LOADED';
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_audit_file_log_run')
CREATE INDEX IX_audit_file_log_run ON audit.file_log (run_id);
GO

-- Freshness and late / missing files: latest landing date per source.
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_audit_file_log_source_date')
CREATE INDEX IX_audit_file_log_source_date
    ON audit.file_log (source_name, landing_date) INCLUDE (status);
GO

IF OBJECT_ID(N'audit.step_log') IS NULL
CREATE TABLE audit.step_log (
    step_id         int IDENTITY(1,1) CONSTRAINT PK_audit_step_log PRIMARY KEY,
    run_id          int            NOT NULL
        CONSTRAINT FK_audit_step_log_run REFERENCES audit.etl_run (run_id),
    step_name       varchar(100)   NOT NULL,         -- e.g. bronze, silver.usp_load_pos_sales
    source_name     varchar(50)    NULL,             -- NULL for run-wide steps (gold, alerts)
    file_id         int            NULL
        CONSTRAINT FK_audit_step_log_file_log REFERENCES audit.file_log (file_id),
    status          varchar(20)    NOT NULL
        CONSTRAINT CK_audit_step_log_status CHECK (status IN ('RUNNING', 'SUCCEEDED', 'FAILED', 'SKIPPED')),
    rows_affected   int            NULL,
    started_at      datetime2(3)   NOT NULL CONSTRAINT DF_audit_step_log_started DEFAULT SYSDATETIME(),
    finished_at     datetime2(3)   NULL,
    error_message   nvarchar(4000) NULL
);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_audit_step_log_run')
CREATE INDEX IX_audit_step_log_run ON audit.step_log (run_id);
GO

-- The catalogue of row-level data-quality rules (Task 19). Filled by sql/silver/207_reject_rules.sql, next to
-- the functions that apply the rules, so a rule and its description change together. Power BI's pipeline
-- page reads it to show rejects by rule with a readable description.
IF OBJECT_ID(N'audit.dq_rule') IS NULL
CREATE TABLE audit.dq_rule (
    rule_code       varchar(50)    NOT NULL CONSTRAINT PK_audit_dq_rule PRIMARY KEY,
    source_name     varchar(50)    NOT NULL,         -- contract / Landing folder name
    column_name     varchar(128)   NOT NULL,         -- bronze column the rule looks at
    severity        varchar(10)    NOT NULL
        CONSTRAINT CK_audit_dq_rule_severity CHECK (severity IN ('REJECT', 'WARN')),
    description     nvarchar(400)  NOT NULL
);
GO

-- One row per rule a bronze row breaks (Task 21, requirement 3.2: "each rejected row is stored with the rule it
-- broke, the column, the bad value, and its source file"). Written by silver.usp_log_row_rules
-- (sql/silver/209) from the reject and warning functions. The whole row stays in bronze.<table_name> at
-- (file_id, source_row_num): bronze is an exact copy and is never deleted. Readable form: audit.v_dq_error.
IF OBJECT_ID(N'audit.dq_error') IS NULL
CREATE TABLE audit.dq_error (
    dq_error_id     bigint IDENTITY(1,1) CONSTRAINT PK_audit_dq_error PRIMARY KEY,
    run_id          int            NOT NULL          -- the run that checked the row
        CONSTRAINT FK_audit_dq_error_run REFERENCES audit.etl_run (run_id),
    file_id         int            NOT NULL          -- the source file
        CONSTRAINT FK_audit_dq_error_file REFERENCES audit.file_log (file_id),
    table_name      varchar(128)   NOT NULL,         -- bronze table: one ERP file has two (product, category)
    source_row_num  int            NOT NULL,         -- row in that table of the file (bronze.source_row_num)
    rule_code       varchar(50)    NOT NULL          -- e.g. SALES_QTY_MISSING, described in audit.dq_rule
        CONSTRAINT FK_audit_dq_error_rule REFERENCES audit.dq_rule (rule_code),
    column_name     varchar(128)   NOT NULL,         -- bronze column the rule looks at
    bad_value       nvarchar(400)  NULL,             -- the raw value as delivered (NULL: nothing was sent)
    severity        varchar(10)    NOT NULL          -- REJECT: row not loaded; WARN: loaded, flagged
        CONSTRAINT CK_audit_dq_error_severity CHECK (severity IN ('REJECT', 'WARN')),
    logged_at       datetime2(3)   NOT NULL CONSTRAINT DF_audit_dq_error_logged DEFAULT SYSDATETIME()
);
GO

-- Upgrade for databases built before Task 21: nothing wrote dq_error yet, so the table is empty and NOT NULL
-- columns can be added without a default. column_name was NULL-able.
IF COL_LENGTH(N'audit.dq_error', N'run_id') IS NULL
    ALTER TABLE audit.dq_error ADD run_id int NOT NULL
        CONSTRAINT FK_audit_dq_error_run REFERENCES audit.etl_run (run_id);
GO
IF COL_LENGTH(N'audit.dq_error', N'table_name') IS NULL
    ALTER TABLE audit.dq_error ADD table_name varchar(128) NOT NULL;
GO
IF COLUMNPROPERTY(OBJECT_ID(N'audit.dq_error'), N'column_name', 'AllowsNull') = 1
    ALTER TABLE audit.dq_error ALTER COLUMN column_name varchar(128) NOT NULL;
GO
IF OBJECT_ID(N'audit.FK_audit_dq_error_rule') IS NULL
    ALTER TABLE audit.dq_error ADD CONSTRAINT FK_audit_dq_error_rule
        FOREIGN KEY (rule_code) REFERENCES audit.dq_rule (rule_code);
GO
IF EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_audit_dq_error_file')
    DROP INDEX IX_audit_dq_error_file ON audit.dq_error;
GO

-- "Which rows of this file's table were rejected?": the silver load (Task 22) reads it to skip them.
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_audit_dq_error_row')
CREATE INDEX IX_audit_dq_error_row ON audit.dq_error (file_id, table_name, source_row_num) INCLUDE (severity);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_audit_dq_error_run')
CREATE INDEX IX_audit_dq_error_run ON audit.dq_error (run_id);
GO
-- The silver load's counts (Task 23, ADR 0016), one row per run, file and bronze table, written by
-- silver.usp_load_table in the same transaction as the rows it describes (sql/silver/210). Silver only
-- keeps the current state, so how a row was counted when it arrived can only be known at that moment.
-- rows_late_loaded: returns of this (older) file loaded by this run's late-return re-check; they were
-- counted as rejected when the file was loaded, so they are outside the balance.
IF OBJECT_ID(N'audit.silver_load') IS NULL
CREATE TABLE audit.silver_load (
    run_id           int           NOT NULL
        CONSTRAINT FK_audit_silver_load_run REFERENCES audit.etl_run (run_id),
    file_id          int           NOT NULL
        CONSTRAINT FK_audit_silver_load_file REFERENCES audit.file_log (file_id),
    table_name       varchar(128)  NOT NULL,         -- bronze table, e.g. pos_sales, erp_product
    rows_received    int           NOT NULL,         -- rows of the file in the bronze table
    rows_rejected    int           NOT NULL,         -- rows with at least one REJECT finding
    rows_warned      int           NOT NULL,         -- loaded, but with a WARN finding (inside the next four)
    rows_duplicate   int           NOT NULL,         -- same values as the row kept, or as silver already holds
    rows_outdated    int           NOT NULL,         -- silver holds a later landing date's version
    rows_inserted    int           NOT NULL,         -- new business key
    rows_updated     int           NOT NULL,         -- business key already in silver: a correction
    rows_late_loaded int           NOT NULL CONSTRAINT DF_audit_silver_load_late DEFAULT 0,
    loaded_at        datetime2(3)  NOT NULL CONSTRAINT DF_audit_silver_load_loaded DEFAULT SYSDATETIME(),
    CONSTRAINT PK_audit_silver_load PRIMARY KEY (run_id, file_id, table_name),
    CONSTRAINT CK_audit_silver_load_counts CHECK (
        rows_rejected >= 0 AND rows_warned >= 0 AND rows_duplicate >= 0 AND rows_outdated >= 0
        AND rows_inserted >= 0 AND rows_updated >= 0 AND rows_late_loaded >= 0),
    CONSTRAINT CK_audit_silver_load_balanced CHECK (
        rows_received = rows_rejected + rows_duplicate + rows_outdated + rows_inserted + rows_updated)
);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_audit_silver_load_file')
CREATE INDEX IX_audit_silver_load_file ON audit.silver_load (file_id);
GO

-- Upgrade for databases built before Task 23: nothing wrote reconciliation yet, so the empty table of
-- Task 5 is dropped and created again below with the columns the silver load can explain.
-- (Nested IFs: T-SQL does not promise to stop at the first false AND, and the table may not exist.)
IF OBJECT_ID(N'audit.reconciliation') IS NOT NULL
   AND COL_LENGTH(N'audit.reconciliation', N'rows_late_loaded') IS NULL
    IF NOT EXISTS (SELECT 1 FROM audit.reconciliation)
        DROP TABLE audit.reconciliation;
GO

-- Reconciliation (3.3, Task 23, ADR 0016), one row per source per run, written by
-- audit.usp_reconcile_run (sql/silver/220):
--   rows received = rejected + duplicates removed + new + updates.
-- rows_received is counted in bronze (rows of the files the run loaded), the rest comes from
-- audit.silver_load. A file in bronze whose silver load was skipped or failed in the run (failure
-- containment, Task 38) is rows_waiting: the next run loads it. Any other gap is rows_unexplained > 0.
-- Rows loaded with a warning count as loaded (new, updated or duplicate), not as rejected.
-- Whole files rejected or skipped as re-sent never reach bronze: they are counted as files only.
IF OBJECT_ID(N'audit.reconciliation') IS NULL
CREATE TABLE audit.reconciliation (
    run_id             int          NOT NULL
        CONSTRAINT FK_audit_reconciliation_run REFERENCES audit.etl_run (run_id),
    source_name        varchar(50)  NOT NULL,
    files_loaded       int          NOT NULL,        -- file_log status LOADED in this run
    files_rejected     int          NOT NULL,        -- REJECTED: wrong name, unreadable, wrong columns
    files_skipped      int          NOT NULL,        -- SKIPPED_DUPLICATE: same bytes as a loaded file
    rows_received      int          NOT NULL,        -- rows in bronze for the files in this run
    rows_rejected      int          NOT NULL,        -- rows with at least one REJECT rule
    rows_duplicate     int          NOT NULL,        -- same values: twice in a file, or already in silver
    rows_outdated      int          NOT NULL,        -- older than silver's version (latest landing date wins)
    duplicates_removed AS (rows_duplicate + rows_outdated) PERSISTED,
    rows_inserted      int          NOT NULL,        -- new business keys
    rows_updated       int          NOT NULL,        -- business key already loaded (corrections)
    rows_warned        int          NOT NULL,        -- loaded with a warning: inside the counts above
    rows_late_loaded   int          NOT NULL,        -- earlier runs' rejected returns loaded by this run
    rows_waiting       int          NOT NULL         -- in bronze, silver load skipped or failed: next run
        CONSTRAINT DF_audit_reconciliation_waiting DEFAULT 0,
    rows_unexplained   AS (rows_received - rows_rejected - rows_duplicate - rows_outdated
                           - rows_inserted - rows_updated - rows_waiting) PERSISTED,
    is_balanced        AS (CONVERT(bit, CASE WHEN rows_received = rows_rejected + rows_duplicate + rows_outdated
                                                                + rows_inserted + rows_updated + rows_waiting
                                             THEN 1 ELSE 0 END)) PERSISTED,
    computed_at        datetime2(3) NOT NULL
        CONSTRAINT DF_audit_reconciliation_computed DEFAULT SYSDATETIME(),
    CONSTRAINT PK_audit_reconciliation PRIMARY KEY (run_id, source_name),
    CONSTRAINT CK_audit_reconciliation_counts CHECK (
        files_loaded >= 0 AND files_rejected >= 0 AND files_skipped >= 0
        AND rows_received >= 0 AND rows_rejected >= 0 AND rows_duplicate >= 0 AND rows_outdated >= 0
        AND rows_inserted >= 0 AND rows_updated >= 0 AND rows_warned >= 0 AND rows_late_loaded >= 0),
    CONSTRAINT CK_audit_reconciliation_waiting CHECK (rows_waiting >= 0)
);
GO

-- Upgrade for databases built before Task 38 (failure containment, ADR 0033): rows whose silver load was
-- skipped or failed wait in bronze for the next run; they are counted as waiting, not as unexplained.
-- The two computed columns are made again with the new term (dynamic SQL: the batch must compile before
-- rows_waiting exists).
IF COL_LENGTH(N'audit.reconciliation', N'rows_waiting') IS NULL
BEGIN
    ALTER TABLE audit.reconciliation ADD rows_waiting int NOT NULL
        CONSTRAINT DF_audit_reconciliation_waiting DEFAULT 0
        CONSTRAINT CK_audit_reconciliation_waiting CHECK (rows_waiting >= 0);
    ALTER TABLE audit.reconciliation DROP COLUMN rows_unexplained, is_balanced;
    EXEC (N'ALTER TABLE audit.reconciliation ADD
        rows_unexplained AS (rows_received - rows_rejected - rows_duplicate - rows_outdated
                             - rows_inserted - rows_updated - rows_waiting) PERSISTED,
        is_balanced AS (CONVERT(bit, CASE WHEN rows_received = rows_rejected + rows_duplicate + rows_outdated
                                                              + rows_inserted + rows_updated + rows_waiting
                                          THEN 1 ELSE 0 END)) PERSISTED;');
END;
GO

-- DQ score (3.4, Task 24, ADR 0017), one row per source per run, shown in the report; a score below
-- DQ_SCORE_ALERT_THRESHOLD sends an alert. Written by audit.usp_score_run (sql/audit/030) from
-- audit.reconciliation: score = (rows_checked - rows_rejected - 0.5 * rows_warned) / rows_checked,
-- rounded to 4 decimals; 0 when every file of the source was rejected whole. The counts are stored so the
-- score can always be explained.
IF OBJECT_ID(N'audit.dq_score') IS NULL
CREATE TABLE audit.dq_score (
    run_id          int          NOT NULL CONSTRAINT FK_audit_dq_score_run REFERENCES audit.etl_run (run_id),
    source_name     varchar(50)  NOT NULL,
    rows_checked    int          NOT NULL,           -- rows received minus rows waiting (reconciliation)
    rows_rejected   int          NOT NULL,
    rows_warned     int          NOT NULL,           -- loaded, but broke a WARN rule
    files_rejected  int          NOT NULL CONSTRAINT DF_audit_dq_score_files_rejected DEFAULT 0,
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

-- Upgrade for databases built before Task 24: a source whose files were all rejected scores 0, and says why.
IF COL_LENGTH(N'audit.dq_score', N'files_rejected') IS NULL
    ALTER TABLE audit.dq_score ADD files_rejected int NOT NULL
        CONSTRAINT DF_audit_dq_score_files_rejected DEFAULT 0;
GO

-- Gold against silver (Task 34, requirement 4.7, ADR 0027): "Total net sales in the warehouse equal the cleaned
-- data to the cent." One row per check per run, written by audit.usp_reconcile_gold (sql/gold/330): the value
-- in silver (the cleaned data), the value in gold (the warehouse), and whether they are equal. Counts are
-- stored as decimals too, so one table holds every check.
IF OBJECT_ID(N'audit.gold_reconciliation') IS NULL
CREATE TABLE audit.gold_reconciliation (
    run_id       int           NOT NULL
        CONSTRAINT FK_audit_gold_reconciliation_run REFERENCES audit.etl_run (run_id),
    check_name   varchar(50)   NOT NULL,         -- e.g. sales_net_sales; listed in sql/gold/330
    silver_value decimal(18,2) NOT NULL,
    gold_value   decimal(18,2) NOT NULL,
    difference   AS (gold_value - silver_value) PERSISTED,
    is_balanced  AS (CONVERT(bit, CASE WHEN gold_value = silver_value THEN 1 ELSE 0 END)) PERSISTED,
    checked_at   datetime2(3)  NOT NULL CONSTRAINT DF_audit_gold_reconciliation_checked DEFAULT SYSDATETIME(),
    CONSTRAINT PK_audit_gold_reconciliation PRIMARY KEY (run_id, check_name)
);
GO

-- High-water mark per incremental process (e.g. 'gold.fact_sales', Task 33, ADR 0026): the last run whose
-- silver changes the process has loaded. Every silver row keeps the run_id of the run that last inserted or
-- updated it, so "silver rows with run_id > last_run_id" are exactly the new and changed rows, corrections and
-- late returns included (a late return keeps the file_id of its old file, so file_id cannot be the mark).
-- audit.usp_move_watermark moves it in the same transaction as the load it describes.
IF OBJECT_ID(N'audit.watermark') IS NULL
CREATE TABLE audit.watermark (
    process_name      varchar(100) NOT NULL CONSTRAINT PK_audit_watermark PRIMARY KEY,
    last_run_id       int          NOT NULL CONSTRAINT FK_audit_watermark_run REFERENCES audit.etl_run (run_id),
    last_landing_date date         NOT NULL,         -- as_of_date of that run, for freshness
    rows_read         int          NOT NULL,         -- silver rows the last load read (new and changed only)
    updated_at        datetime2(3) NOT NULL CONSTRAINT DF_audit_watermark_updated DEFAULT SYSDATETIME()
);
GO

-- Upgrade for databases built before Task 33: the mark was planned on file_id (never written, so the table is
-- empty) and is the run now.
IF COL_LENGTH(N'audit.watermark', N'last_file_id') IS NOT NULL
BEGIN
    IF EXISTS (SELECT 1 FROM audit.watermark)
        THROW 50011, N'audit.watermark: the upgrade needs an empty table.', 1;
    ALTER TABLE audit.watermark DROP CONSTRAINT DF_audit_watermark_last;
    ALTER TABLE audit.watermark DROP COLUMN last_file_id;
    ALTER TABLE audit.watermark ALTER COLUMN last_run_id int NOT NULL;
    ALTER TABLE audit.watermark ALTER COLUMN last_landing_date date NOT NULL;
    ALTER TABLE audit.watermark ADD rows_read int NOT NULL;
END;
GO

-- One row per alert the pipeline raised (Task 37, brief 5.3, ADR 0032): a failed run, a missing expected file
-- or a low data-quality score, after the run is recorded. status = SENT (the mail server took it), FAILED (it
-- did not: error says why; the run's own status is not changed) or NOT_SENT (ALERT_TO is empty, e.g. tests).
-- A run that could not start at all (SQL Server down) is mailed too (RUN_NOT_STARTED) but has no row here.
IF OBJECT_ID(N'audit.alert_log') IS NULL
CREATE TABLE audit.alert_log (
    alert_id    int IDENTITY(1,1) CONSTRAINT PK_audit_alert_log PRIMARY KEY,
    run_id      int            NOT NULL CONSTRAINT FK_audit_alert_log_run REFERENCES audit.etl_run (run_id),
    as_of_date  date           NOT NULL,
    alert_type  varchar(20)    NOT NULL
        CONSTRAINT CK_audit_alert_log_type
        CHECK (alert_type IN ('RUN_FAILED', 'FILE_MISSING', 'DQ_SCORE_LOW')),
    subject     nvarchar(400)  NOT NULL,
    body        nvarchar(4000) NOT NULL,
    recipients  nvarchar(400)  NOT NULL,
    status      varchar(20)    NOT NULL
        CONSTRAINT CK_audit_alert_log_status CHECK (status IN ('SENT', 'FAILED', 'NOT_SENT')),
    error       nvarchar(1000) NULL,
    created_at  datetime2(3)   NOT NULL CONSTRAINT DF_audit_alert_log_created DEFAULT SYSDATETIME(),
    CONSTRAINT CK_audit_alert_log_error CHECK (status = 'SENT' OR error IS NOT NULL)
);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_audit_alert_log_run')
CREATE INDEX IX_audit_alert_log_run ON audit.alert_log (run_id);
GO

-- The expected-file calendar (Task 69, brief 5.3 and 7.4, ADR 0037): which source's file is due on which
-- business date, and by when. The definition lives in config/contracts/<source>.yaml (arrival, weekdays,
-- due); every pipeline run copies it here first (brightmart.expected_files.sync), so SQL and Power BI use the
-- same calendar as the missing-file alert. Do not edit this table by hand: the next run overwrites it.
--   arrival      daily = every business date; weekly = on the weekdays listed; on_change = a snapshot that
--                only comes when something changed, expected until the first one is loaded
--   weekdays     ISO weekdays for weekly, e.g. '1,4' = Monday and Thursday (Mon = 1, as gold.dim_date)
--   due_minutes  a file of business date D is due at D 00:00 + due_minutes ('D+1 07:00' = 1,860)
IF OBJECT_ID(N'audit.expected_file') IS NULL
CREATE TABLE audit.expected_file (
    source_name  varchar(50)   NOT NULL CONSTRAINT PK_audit_expected_file PRIMARY KEY,
    arrival      varchar(10)   NOT NULL
        CONSTRAINT CK_audit_expected_file_arrival CHECK (arrival IN ('daily', 'weekly', 'on_change')),
    weekdays     varchar(13)   NULL,
    due_minutes  int           NOT NULL
        CONSTRAINT CK_audit_expected_file_due CHECK (due_minutes BETWEEN 0 AND 14399),
    changed_at   datetime2(3)  NOT NULL CONSTRAINT DF_audit_expected_file_changed DEFAULT SYSDATETIME(),
    CONSTRAINT CK_audit_expected_file_weekdays CHECK (
        (arrival = 'weekly' AND weekdays IS NOT NULL AND weekdays NOT LIKE '%[^1-7,]%')
        OR (arrival <> 'weekly' AND weekdays IS NULL))
);
GO
