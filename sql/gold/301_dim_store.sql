-- gold.dim_store: the stores of the star schema, SCD Type 1 (Task 27, requirement 4.3, ADR 0020).
--
-- Grain: one row per store (store_code). Key: store_key, a surrogate int the facts will store.
--
-- Type 1 = overwrite: when the store master changes a store (STR005 'BrightMart Atlanta' became
-- 'BrightMart Atlanta Midtown' on 30 Nov), its one row is updated in place and keeps its store_key. Every fact
-- row points at that key, so the new name shows everywhere, for old sales too. No history is kept for stores
-- (ADR 0004); product and customer keep history (Type 2).
--
-- Incremental: gold.usp_load_dim_store compares silver.store's row_hash (SHA-256 of name, city, state,
-- region, open date) with the hash copied into the dimension last time. Only new stores are inserted and only
-- changed ones updated; an unchanged store is not touched. A store is never deleted: if it is missing from a
-- later store master, silver keeps it, and so does the dimension (old sales still need it).
--
-- No "unknown store" member: silver rejects a sale whose store is not in silver.store (SALES_STORE_ORPHAN,
-- ADR 0012), so every sale's store is in the dimension once it has been loaded.

IF OBJECT_ID(N'gold.dim_store') IS NULL
CREATE TABLE gold.dim_store (
    store_key       int           IDENTITY(1, 1) NOT NULL,
    store_code      varchar(20)   NOT NULL,  -- business key, e.g. STR005
    store_name      nvarchar(200) NOT NULL,
    city            nvarchar(200) NULL,      -- a store without a city still loads (warning STORE_CITY_MISSING)
    state           char(2)       NOT NULL,
    region          varchar(10)   NOT NULL,  -- North / South / East / West: regional managers see only theirs
    open_date       date          NOT NULL,
    source_row_hash binary(32)    NOT NULL,  -- silver.store.row_hash when last copied: a difference = a change
    inserted_run_id int           NOT NULL CONSTRAINT FK_gold_dim_store_inserted_run REFERENCES audit.etl_run (run_id),
    updated_run_id  int           NULL CONSTRAINT FK_gold_dim_store_updated_run REFERENCES audit.etl_run (run_id),
    inserted_at     datetime2(3)  NOT NULL CONSTRAINT DF_gold_dim_store_inserted DEFAULT SYSDATETIME(),
    updated_at      datetime2(3)  NULL,
    CONSTRAINT PK_gold_dim_store PRIMARY KEY CLUSTERED (store_key),
    CONSTRAINT UQ_gold_dim_store_code UNIQUE (store_code)
);
GO

-- Copies new and changed stores from silver.store into gold.dim_store, in one transaction. Call it in every
-- run after the silver load and before the facts (pipeline wiring: Task 67).
CREATE OR ALTER PROCEDURE gold.usp_load_dim_store
    @run_id        int,
    @rows_inserted int = NULL OUTPUT,
    @rows_updated  int = NULL OUTPUT
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    IF @run_id IS NULL
        THROW 50071, N'gold.usp_load_dim_store: @run_id is required.', 1;

    BEGIN TRANSACTION;

    -- Type 1: overwrite the changed stores in place; the key stays
    UPDATE d
    SET store_name      = s.store_name,
        city            = s.city,
        state           = s.state,
        region          = s.region,
        open_date       = s.open_date,
        source_row_hash = s.row_hash,
        updated_run_id  = @run_id,
        updated_at      = SYSDATETIME()
    FROM gold.dim_store AS d
    JOIN silver.store AS s ON s.store_code = d.store_code
    WHERE d.source_row_hash <> s.row_hash;
    SET @rows_updated = @@ROWCOUNT;

    INSERT gold.dim_store (store_code, store_name, city, state, region, open_date, source_row_hash,
                           inserted_run_id)
    SELECT s.store_code, s.store_name, s.city, s.state, s.region, s.open_date, s.row_hash, @run_id
    FROM silver.store AS s
    WHERE NOT EXISTS (SELECT 1 FROM gold.dim_store AS d WHERE d.store_code = s.store_code)
    ORDER BY s.store_code;  -- keys follow the store codes on a first load
    SET @rows_inserted = @@ROWCOUNT;

    COMMIT;
END;
GO
