-- gold.dim_customer: the loyalty customers of the star schema, SCD Type 2 (Task 29, requirements 4.2 and 4.4,
-- ADR 0022).
--
-- Grain: one row per version of a customer (customer_id). Key: customer_key, a surrogate int the facts will store.
--
-- Type 2 for loyalty_tier, city and state: a change closes the current version the day before the change's
-- landing date and opens a new version on it, so "sales by loyalty tier show the tier at the time of purchase"
-- (a sale finds its version with order_date BETWEEN valid_from AND valid_to). The first version of every
-- customer is valid from 1900-01-01: history starts at Day 0 and is never invented (as for products, ADR 0021).
-- Type 1 for first and last name: a change overwrites every version. E-mail and phone stay in silver: no
-- report needs them, so the warehouse does not copy personal contact data.
--
-- Late-arriving customers (4.4: "Once all days are loaded, no sale points to an unknown customer"): a sale
-- whose customer_id the CRM has not sent yet gets an INFERRED member, a placeholder version 1 with the id,
-- name 'Unknown' and tier 'Unknown' (is_inferred = 1). The fact points at its key. When the CRM sends the
-- customer, the placeholder is filled in place and keeps its key, so the sale is linked to the right customer
-- without touching the fact.
--
-- Walk-in sales (4.5: "Sales without a customer are kept and reported as walk-in", Task 32, ADR 0025): one fixed
-- WALK-IN MEMBER, customer_key -1, customer_id 'WALK-IN', name 'Walk-in customer', loyalty_tier 'Walk-in',
-- valid for every date. Every sale and return without a customer_id points at it, so no fact row has an
-- empty customer_key and "sales by loyalty tier" shows walk-in sales as their own tier. The load adds it on its
-- first run. 'WALK-IN' is reserved: a CHECK keeps the member's values fixed and refuses that id for anyone
-- else, so a CRM customer or a sale with that id stops the load instead of being mixed with walk-in sales.
--
-- Incremental: only customers whose tracked values differ from silver are written; nothing is deleted. The
-- CRM side is compared in full (a few thousand rows); the sales side, read for placeholders, only from the sale
-- lines written since the last load (watermark 'gold.dim_customer', Task 33, ADR 0026).

IF OBJECT_ID(N'gold.dim_customer') IS NULL
CREATE TABLE gold.dim_customer (
    customer_key      int           IDENTITY(1, 1) NOT NULL,
    customer_id       varchar(20)   NOT NULL,  -- business key, e.g. C000769
    version_number    int           NOT NULL,  -- 1, 2, ... per customer
    first_name        nvarchar(200) NOT NULL,  -- Type 1; 'Unknown' while inferred
    last_name         nvarchar(200) NOT NULL,  -- Type 1; 'Unknown' while inferred
    city              nvarchar(200) NULL,      -- Type 2; a missing city is a warning in silver
    state             char(2)       NULL,      -- Type 2
    loyalty_tier      varchar(10)   NOT NULL,  -- Type 2: Bronze / Silver / Gold / Platinum; 'Unknown' while inferred
    is_inferred       bit           NOT NULL,  -- 1 = seen in a sale, not sent by the CRM yet
    valid_from        date          NOT NULL,  -- 1900-01-01 for the first version
    valid_to          date          NOT NULL,  -- 9999-12-31 while current
    is_current        bit           NOT NULL,
    source_updated_at datetime2(0)  NULL,      -- the CRM's updated_at of these values; empty while inferred
    inserted_run_id   int           NOT NULL CONSTRAINT FK_gold_dim_customer_inserted_run REFERENCES audit.etl_run (run_id),
    updated_run_id    int           NULL CONSTRAINT FK_gold_dim_customer_updated_run REFERENCES audit.etl_run (run_id),
    inserted_at       datetime2(3)  NOT NULL CONSTRAINT DF_gold_dim_customer_inserted DEFAULT SYSDATETIME(),
    updated_at        datetime2(3)  NULL,
    CONSTRAINT PK_gold_dim_customer PRIMARY KEY CLUSTERED (customer_key),
    CONSTRAINT UQ_gold_dim_customer_version UNIQUE (customer_id, version_number),
    CONSTRAINT CK_gold_dim_customer_valid CHECK (valid_from <= valid_to),
    CONSTRAINT CK_gold_dim_customer_current CHECK ((is_current = 1 AND valid_to = '99991231')
                                                OR (is_current = 0 AND valid_to < '99991231')),
    -- a placeholder is only ever version 1, open to the past and the future
    CONSTRAINT CK_gold_dim_customer_inferred CHECK (is_inferred = 0
        OR (version_number = 1 AND valid_from = '19000101' AND is_current = 1 AND loyalty_tier = 'Unknown')),
    -- the walk-in member (key -1) has fixed values; no other row may use its id or its tier
    CONSTRAINT CK_gold_dim_customer_walk_in CHECK (
        (customer_key = -1 AND customer_id = 'WALK-IN' AND version_number = 1 AND first_name = N'Walk-in'
         AND last_name = N'customer' AND city IS NULL AND state IS NULL AND loyalty_tier = 'Walk-in'
         AND is_inferred = 0 AND valid_from = '19000101' AND is_current = 1)
        OR (customer_key <> -1 AND customer_id <> 'WALK-IN' AND loyalty_tier <> 'Walk-in'))
);
GO

-- Upgrade for databases built before Task 32: the walk-in member's CHECK.
IF OBJECT_ID(N'gold.CK_gold_dim_customer_walk_in') IS NULL
    ALTER TABLE gold.dim_customer ADD CONSTRAINT CK_gold_dim_customer_walk_in CHECK (
        (customer_key = -1 AND customer_id = 'WALK-IN' AND version_number = 1 AND first_name = N'Walk-in'
         AND last_name = N'customer' AND city IS NULL AND state IS NULL AND loyalty_tier = 'Walk-in'
         AND is_inferred = 0 AND valid_from = '19000101' AND is_current = 1)
        OR (customer_key <> -1 AND customer_id <> 'WALK-IN' AND loyalty_tier <> 'Walk-in'));
GO

-- The fact load finds a version by customer_id and order date; at most one current version per customer
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UX_gold_dim_customer_valid_from')
    CREATE UNIQUE INDEX UX_gold_dim_customer_valid_from
        ON gold.dim_customer (customer_id, valid_from) INCLUDE (valid_to);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UX_gold_dim_customer_current')
    CREATE UNIQUE INDEX UX_gold_dim_customer_current ON gold.dim_customer (customer_id) WHERE is_current = 1;
GO

-- Adds the walk-in member if it is missing, copies new and changed customers from silver.customer into
-- gold.dim_customer, and adds a placeholder for every customer_id of a silver sale that is not a customer yet,
-- in one transaction. Call it in every run
-- after the silver load and before the facts (pipeline wiring: Task 67).
--   @rows_inserted      new customers from the CRM (their first version)
--   @rows_new_versions  tier, city or state changed: the current version closed, a new one opened
--   @rows_updated       rows changed in place: a name (Type 1, every version), or a second change on the
--                       landing date the current version started
--   @rows_inferred      placeholders added for customers seen in sales before the CRM sent them
--   @rows_completed     placeholders filled in because the CRM has now sent the customer
--   @rows_read          sale lines read for placeholders: those written since the last load
CREATE OR ALTER PROCEDURE gold.usp_load_dim_customer
    @run_id            int,
    @rows_inserted     int = NULL OUTPUT,
    @rows_new_versions int = NULL OUTPUT,
    @rows_updated      int = NULL OUTPUT,
    @rows_inferred     int = NULL OUTPUT,
    @rows_completed    int = NULL OUTPUT,
    @rows_read         int = NULL OUTPUT
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    IF @run_id IS NULL
        THROW 50091, N'gold.usp_load_dim_customer: @run_id is required.', 1;

    DECLARE @first_day date = '19000101', @open_end date = '99991231', @now datetime2(3) = SYSDATETIME(),
            @n int, @mark int = audit.fn_watermark(N'gold.dim_customer');

    -- the customer ids of the sale lines written since the last load: only they can need a placeholder
    SELECT customer_id
    INTO #sold
    FROM silver.sales_line
    WHERE run_id > @mark AND customer_id IS NOT NULL;
    SET @rows_read = @@ROWCOUNT;

    BEGIN TRANSACTION;

    -- 0. The walk-in member, once: key -1 for every sale without a customer (not counted in the outputs)
    IF NOT EXISTS (SELECT 1 FROM gold.dim_customer WHERE customer_key = -1)
    BEGIN
        SET IDENTITY_INSERT gold.dim_customer ON;
        INSERT gold.dim_customer (customer_key, customer_id, version_number, first_name, last_name, city, state,
                                  loyalty_tier, is_inferred, valid_from, valid_to, is_current, source_updated_at,
                                  inserted_run_id)
        VALUES (-1, 'WALK-IN', 1, N'Walk-in', N'customer', NULL, NULL, 'Walk-in', 0, @first_day, @open_end, 1, NULL,
                @run_id);
        SET IDENTITY_INSERT gold.dim_customer OFF;
    END;

    -- 1. The CRM has sent a customer that was a placeholder: fill it in, same key, same version
    UPDATE d
    SET first_name = s.first_name, last_name = s.last_name, city = s.city, state = s.state,
        loyalty_tier = s.loyalty_tier, is_inferred = 0, source_updated_at = s.updated_at_source,
        updated_run_id = @run_id, updated_at = @now
    FROM gold.dim_customer AS d
    JOIN silver.customer AS s ON s.customer_id = d.customer_id
    WHERE d.is_inferred = 1;
    SET @rows_completed = @@ROWCOUNT;

    -- 2. Type 1: a new spelling of the name overwrites every version (case counts)
    UPDATE d
    SET first_name = s.first_name, last_name = s.last_name, source_updated_at = IIF(d.is_current = 1,
        s.updated_at_source, d.source_updated_at), updated_run_id = @run_id, updated_at = @now
    FROM gold.dim_customer AS d
    JOIN silver.customer AS s ON s.customer_id = d.customer_id
    WHERE d.first_name COLLATE Latin1_General_100_BIN2 <> s.first_name
       OR d.last_name COLLATE Latin1_General_100_BIN2 <> s.last_name;
    SET @rows_updated = @@ROWCOUNT;

    -- 3. Type 2: current versions whose tier, city or state differ from silver (NULL = NULL, case counts)
    SELECT d.customer_key, d.customer_id, d.version_number, d.valid_from, s.landing_date
    INTO #changed
    FROM gold.dim_customer AS d
    JOIN silver.customer AS s ON s.customer_id = d.customer_id
    WHERE d.is_current = 1
      AND EXISTS (SELECT s.loyalty_tier COLLATE Latin1_General_100_BIN2, s.city COLLATE Latin1_General_100_BIN2,
                         s.state COLLATE Latin1_General_100_BIN2
                  EXCEPT
                  SELECT d.loyalty_tier, d.city, d.state);

    -- a second change on the day the current version started: overwrite it, no version of zero days
    UPDATE d
    SET city = s.city, state = s.state, loyalty_tier = s.loyalty_tier, source_updated_at = s.updated_at_source,
        updated_run_id = @run_id, updated_at = @now
    FROM gold.dim_customer AS d
    JOIN #changed AS x ON x.customer_key = d.customer_key
    JOIN silver.customer AS s ON s.customer_id = d.customer_id
    WHERE x.landing_date <= x.valid_from;
    SET @n = @@ROWCOUNT;
    SET @rows_updated += @n;

    -- otherwise close the current version the day before the change ...
    UPDATE d
    SET valid_to = DATEADD(DAY, -1, x.landing_date), is_current = 0, updated_run_id = @run_id, updated_at = @now
    FROM gold.dim_customer AS d
    JOIN #changed AS x ON x.customer_key = d.customer_key
    WHERE x.landing_date > x.valid_from;

    -- ... and open the new one on the day of the change
    INSERT gold.dim_customer (customer_id, version_number, first_name, last_name, city, state, loyalty_tier,
                              is_inferred, valid_from, valid_to, is_current, source_updated_at, inserted_run_id)
    SELECT s.customer_id, x.version_number + 1, s.first_name, s.last_name, s.city, s.state, s.loyalty_tier,
           0, x.landing_date, @open_end, 1, s.updated_at_source, @run_id
    FROM #changed AS x
    JOIN silver.customer AS s ON s.customer_id = x.customer_id
    WHERE x.landing_date > x.valid_from;
    SET @rows_new_versions = @@ROWCOUNT;

    -- 4. New customers from the CRM: the first known version, valid for every earlier sale too
    INSERT gold.dim_customer (customer_id, version_number, first_name, last_name, city, state, loyalty_tier,
                              is_inferred, valid_from, valid_to, is_current, source_updated_at, inserted_run_id)
    SELECT s.customer_id, 1, s.first_name, s.last_name, s.city, s.state, s.loyalty_tier, 0, @first_day,
           @open_end, 1, s.updated_at_source, @run_id
    FROM silver.customer AS s
    WHERE NOT EXISTS (SELECT 1 FROM gold.dim_customer AS d
                      WHERE d.customer_id = s.customer_id AND d.customer_key <> -1)  -- 'WALK-IN': CHECK fails
    ORDER BY s.customer_id;  -- keys follow the customer ids on a first load
    SET @rows_inserted = @@ROWCOUNT;

    -- 5. Customers in sales that the CRM has not sent yet: a placeholder the sale can point at
    INSERT gold.dim_customer (customer_id, version_number, first_name, last_name, city, state, loyalty_tier,
                              is_inferred, valid_from, valid_to, is_current, source_updated_at, inserted_run_id)
    SELECT x.customer_id, 1, N'Unknown', N'Unknown', NULL, NULL, 'Unknown', 1, @first_day, @open_end, 1, NULL,
           @run_id
    FROM (SELECT DISTINCT customer_id FROM #sold) AS x
    WHERE NOT EXISTS (SELECT 1 FROM gold.dim_customer AS d
                      WHERE d.customer_id = x.customer_id AND d.customer_key <> -1)  -- 'WALK-IN': CHECK fails
    ORDER BY x.customer_id;
    SET @rows_inferred = @@ROWCOUNT;

    EXEC audit.usp_move_watermark N'gold.dim_customer', @run_id, @rows_read;

    COMMIT;
END;
GO
