-- gold.dim_product: the products of the star schema, SCD Type 2 (Task 28, requirement 4.2, ADR 0021).
--
-- Grain: one row per version of a product (sku). Key: product_key, a surrogate int the facts will store.
--
-- Type 2 = keep history: when the ERP changes a product's name, category, unit cost, list price or active flag,
-- the current version is closed (valid_to = the day before the change) and a new version starts on the landing
-- date of the change. A sale finds the version valid on its order date:
--     order_date BETWEEN valid_from AND valid_to
-- so sales before and after a price change or a category move point at different versions, and the cost of
-- sales uses the unit cost valid on the order date (brief, metric definitions).
--
-- History starts at Day 0 and is never invented: the first version of every product is valid from 1900-01-01
-- (the brief: "sales dated before Day 0 link to that version"). The same holds for a product first seen later:
-- its first known version is also the version of any earlier-dated sale that arrives late.
--
-- Category name and department are copied from silver.category (one star, no snowflake) and are Type 1: a
-- change there overwrites every version of the products in that category. A category *move* (another
-- category_code) is Type 2.
--
-- Incremental: gold.usp_load_dim_product compares silver.product's row_hash with the current version's
-- source_row_hash, so only new and changed products are written. A product is never deleted. No "unknown
-- product" member: silver rejects a sale of an unknown SKU (SALES_PRODUCT_ORPHAN, ADR 0012).

IF OBJECT_ID(N'gold.dim_product') IS NULL
CREATE TABLE gold.dim_product (
    product_key     int           IDENTITY(1, 1) NOT NULL,
    sku             varchar(20)   NOT NULL,  -- business key, e.g. SKU-10001
    version_number  int           NOT NULL,  -- 1, 2, ... per sku
    product_name    nvarchar(200) NOT NULL,
    category_code   varchar(20)   NOT NULL,
    category_name   nvarchar(200) NOT NULL,  -- Type 1, from silver.category
    department      nvarchar(200) NOT NULL,  -- Type 1, from silver.category
    unit_cost       decimal(10,2) NOT NULL,  -- cost of sales = quantity x the unit cost of the version
    list_price      decimal(10,2) NOT NULL,
    is_active       bit           NOT NULL,
    valid_from      date          NOT NULL,  -- 1900-01-01 for the first version
    valid_to        date          NOT NULL,  -- 9999-12-31 while current
    is_current      bit           NOT NULL,
    source_row_hash binary(32)    NOT NULL,  -- silver.product.row_hash of this version: a difference = a change
    inserted_run_id int           NOT NULL CONSTRAINT FK_gold_dim_product_inserted_run REFERENCES audit.etl_run (run_id),
    updated_run_id  int           NULL CONSTRAINT FK_gold_dim_product_updated_run REFERENCES audit.etl_run (run_id),
    inserted_at     datetime2(3)  NOT NULL CONSTRAINT DF_gold_dim_product_inserted DEFAULT SYSDATETIME(),
    updated_at      datetime2(3)  NULL,
    CONSTRAINT PK_gold_dim_product PRIMARY KEY CLUSTERED (product_key),
    CONSTRAINT UQ_gold_dim_product_version UNIQUE (sku, version_number),
    CONSTRAINT CK_gold_dim_product_valid CHECK (valid_from <= valid_to),
    CONSTRAINT CK_gold_dim_product_current CHECK ((is_current = 1 AND valid_to = '99991231')
                                               OR (is_current = 0 AND valid_to < '99991231'))
);
GO

-- The fact load finds a version by sku and order date; at most one current version per sku
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UX_gold_dim_product_valid_from')
    CREATE UNIQUE INDEX UX_gold_dim_product_valid_from ON gold.dim_product (sku, valid_from) INCLUDE (valid_to);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UX_gold_dim_product_current')
    CREATE UNIQUE INDEX UX_gold_dim_product_current ON gold.dim_product (sku) WHERE is_current = 1;
GO

-- Copies new and changed products from silver into gold.dim_product, in one transaction. Call it in every run
-- after the silver load and before the facts (pipeline wiring: Task 67).
--   @rows_inserted      new products (their first version)
--   @rows_new_versions  changed products: the current version closed, a new one opened
--   @rows_updated       versions changed in place: a second change on the same landing date, or a category
--                       renamed / moved to another department (Type 1)
CREATE OR ALTER PROCEDURE gold.usp_load_dim_product
    @run_id            int,
    @rows_inserted     int = NULL OUTPUT,
    @rows_new_versions int = NULL OUTPUT,
    @rows_updated      int = NULL OUTPUT
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    IF @run_id IS NULL
        THROW 50081, N'gold.usp_load_dim_product: @run_id is required.', 1;

    DECLARE @first_day date = '19000101', @open_end date = '99991231', @now datetime2(3) = SYSDATETIME();

    -- silver's products with their category; a product without its category fails the NOT NULL columns below
    -- (it cannot happen: silver rejects PRODUCT_CATEGORY_ORPHAN)
    SELECT p.sku, p.product_name, p.category_code, c.category_name, c.department, p.unit_cost, p.list_price,
           p.is_active, p.landing_date, p.row_hash
    INTO #source
    FROM silver.product AS p
    LEFT JOIN silver.category AS c ON c.category_code = p.category_code;

    -- current versions that silver has changed
    SELECT d.product_key, d.sku, d.version_number, d.valid_from, s.landing_date
    INTO #changed
    FROM gold.dim_product AS d
    JOIN #source AS s ON s.sku = d.sku
    WHERE d.is_current = 1 AND d.source_row_hash <> s.row_hash;

    BEGIN TRANSACTION;

    -- a second change on the day the current version started: overwrite it, no version of zero days
    UPDATE d
    SET product_name = s.product_name, category_code = s.category_code, category_name = s.category_name,
        department = s.department, unit_cost = s.unit_cost, list_price = s.list_price, is_active = s.is_active,
        source_row_hash = s.row_hash, updated_run_id = @run_id, updated_at = @now
    FROM gold.dim_product AS d
    JOIN #changed AS x ON x.product_key = d.product_key
    JOIN #source AS s ON s.sku = d.sku
    WHERE x.landing_date <= x.valid_from;
    SET @rows_updated = @@ROWCOUNT;

    -- otherwise close the current version the day before the change ...
    UPDATE d
    SET valid_to = DATEADD(DAY, -1, x.landing_date), is_current = 0, updated_run_id = @run_id, updated_at = @now
    FROM gold.dim_product AS d
    JOIN #changed AS x ON x.product_key = d.product_key
    WHERE x.landing_date > x.valid_from;

    -- ... and open the new one on the day of the change
    INSERT gold.dim_product (sku, version_number, product_name, category_code, category_name, department,
                             unit_cost, list_price, is_active, valid_from, valid_to, is_current, source_row_hash,
                             inserted_run_id)
    SELECT s.sku, x.version_number + 1, s.product_name, s.category_code, s.category_name, s.department,
           s.unit_cost, s.list_price, s.is_active, x.landing_date, @open_end, 1, s.row_hash, @run_id
    FROM #changed AS x
    JOIN #source AS s ON s.sku = x.sku
    WHERE x.landing_date > x.valid_from;
    SET @rows_new_versions = @@ROWCOUNT;

    -- new products: the first known version, valid for every earlier sale too
    INSERT gold.dim_product (sku, version_number, product_name, category_code, category_name, department,
                             unit_cost, list_price, is_active, valid_from, valid_to, is_current, source_row_hash,
                             inserted_run_id)
    SELECT s.sku, 1, s.product_name, s.category_code, s.category_name, s.department, s.unit_cost, s.list_price,
           s.is_active, @first_day, @open_end, 1, s.row_hash, @run_id
    FROM #source AS s
    WHERE NOT EXISTS (SELECT 1 FROM gold.dim_product AS d WHERE d.sku = s.sku)
    ORDER BY s.sku;  -- keys follow the SKUs on a first load
    SET @rows_inserted = @@ROWCOUNT;

    -- Type 1: a category's name or department changed -> every version in that category
    UPDATE d
    SET category_name = c.category_name, department = c.department, updated_run_id = @run_id, updated_at = @now
    FROM gold.dim_product AS d
    JOIN silver.category AS c ON c.category_code = d.category_code
    WHERE d.category_name COLLATE Latin1_General_100_BIN2 <> c.category_name
       OR d.department COLLATE Latin1_General_100_BIN2 <> c.department;
    SET @rows_updated += @@ROWCOUNT;

    COMMIT;
END;
GO
