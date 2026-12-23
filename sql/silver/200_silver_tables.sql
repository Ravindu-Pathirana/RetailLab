-- Silver = the trusted, current state of every source (Task 16, ADR 0009).
--   * one table per business entity, PRIMARY KEY = the business key from the contract, so a key can
--     never be stored twice ("one row per business key", brief 3.1);
--   * typed columns (date, decimal, int, bit) and standard codes: trimmed, upper case, one spelling;
--     the CHECK constraints below are the promise silver makes to gold and Power BI. A load procedure
--     (Tasks 17-22) must send a row that would break them to audit.dq_error instead of inserting it;
--   * current state only: a correction or a CRM update overwrites the row ("latest landing date
--     wins"). History of products and customers is kept in gold (SCD Type 2, ADR 0004);
--   * no foreign keys between silver tables: an orphan (unknown store, SKU, category, order) is a
--     row-level rule that rejects to audit.dq_error (Task 19), it must never fail the whole load;
--   * lineage on every row: the file that last wrote it (file_id + source_row_num -> bronze row),
--     its landing_date, the run, and row_hash (SHA-256 of the business columns) so a re-sent row with
--     no real change is not counted as an update.
--   * row_hash and sales_line.net_sales are persisted computed columns: one definition, in one place.
--
-- Codes are varchar (ASCII), names nvarchar. Widths: the longest value in the provided data is
-- 15 characters for a code (return_id) and 39 for a name, so 20 / 200 leave room for the 0.5M-row
-- generator without inflating memory grants.
--
-- Standard-code CHECKs compare with a binary collation, because the database collation ignores case
-- ('CARD' = 'Card'). A code must be non-empty, have no leading or trailing space and be upper case:
--   LEN(x) > 0 AND DATALENGTH(x) = LEN(x)                        -- not empty, no trailing space
--   AND x COLLATE Latin1_General_100_BIN2 = UPPER(LTRIM(x))      -- no leading space, upper case

IF OBJECT_ID(N'silver.store') IS NULL
CREATE TABLE silver.store (
    store_code     varchar(20)   NOT NULL,
    store_name     nvarchar(200) NOT NULL,
    city           nvarchar(200) NULL,               -- missing city: a warning, the store still loads (Task 20)
    state          char(2)       NOT NULL,
    region         varchar(10)   NOT NULL,
    open_date      date          NOT NULL,
    landing_date   date          NOT NULL,
    file_id        int           NOT NULL CONSTRAINT FK_silver_store_file REFERENCES audit.file_log (file_id),
    source_row_num int           NOT NULL,
    run_id         int           NOT NULL CONSTRAINT FK_silver_store_run REFERENCES audit.etl_run (run_id),
    row_hash       AS CAST(HASHBYTES('SHA2_256', CONCAT_WS(N'|', store_name, ISNULL(city, N'~'), state, region,
                       CONVERT(char(8), open_date, 112))) AS binary(32)) PERSISTED,
    created_at     datetime2(3)  NOT NULL CONSTRAINT DF_silver_store_created DEFAULT SYSDATETIME(),
    updated_at     datetime2(3)  NULL,
    CONSTRAINT PK_silver_store PRIMARY KEY (store_code),
    CONSTRAINT CK_silver_store_code CHECK (LEN(store_code) > 0 AND DATALENGTH(store_code) = LEN(store_code)
        AND store_code COLLATE Latin1_General_100_BIN2 = UPPER(LTRIM(store_code))),
    CONSTRAINT CK_silver_store_state CHECK (state COLLATE Latin1_General_100_BIN2 LIKE '[A-Z][A-Z]'),
    CONSTRAINT CK_silver_store_region
        CHECK (region COLLATE Latin1_General_100_BIN2 IN ('North', 'South', 'East', 'West'))
);
GO

-- Upgrade for databases built before Task 20 (ADR 0013): a missing store city became a warning, so city
-- allows NULL and row_hash spells a missing city '~', as silver.customer does (CONCAT_WS would skip a NULL
-- and shift the columns). row_hash is computed from city, so it is dropped and added again; nothing is lost.
IF COLUMNPROPERTY(OBJECT_ID(N'silver.store'), N'city', 'AllowsNull') = 0
BEGIN
    ALTER TABLE silver.store DROP COLUMN row_hash;
    ALTER TABLE silver.store ALTER COLUMN city nvarchar(200) NULL;
    ALTER TABLE silver.store ADD row_hash AS CAST(HASHBYTES('SHA2_256', CONCAT_WS(N'|', store_name,
        ISNULL(city, N'~'), state, region, CONVERT(char(8), open_date, 112))) AS binary(32)) PERSISTED;
END
GO

IF OBJECT_ID(N'silver.category') IS NULL
CREATE TABLE silver.category (
    category_code  varchar(20)   NOT NULL,
    category_name  nvarchar(200) NOT NULL,
    department     nvarchar(200) NOT NULL,
    landing_date   date          NOT NULL,
    file_id        int           NOT NULL CONSTRAINT FK_silver_category_file REFERENCES audit.file_log (file_id),
    source_row_num int           NOT NULL,
    run_id         int           NOT NULL CONSTRAINT FK_silver_category_run REFERENCES audit.etl_run (run_id),
    row_hash       AS CAST(HASHBYTES('SHA2_256', CONCAT_WS(N'|', category_name, department)) AS binary(32))
                       PERSISTED,
    created_at     datetime2(3)  NOT NULL CONSTRAINT DF_silver_category_created DEFAULT SYSDATETIME(),
    updated_at     datetime2(3)  NULL,
    CONSTRAINT PK_silver_category PRIMARY KEY (category_code),
    CONSTRAINT CK_silver_category_code CHECK (LEN(category_code) > 0
        AND DATALENGTH(category_code) = LEN(category_code)
        AND category_code COLLATE Latin1_General_100_BIN2 = UPPER(LTRIM(category_code)))
);
GO

IF OBJECT_ID(N'silver.product') IS NULL
CREATE TABLE silver.product (
    sku            varchar(20)   NOT NULL,
    product_name   nvarchar(200) NOT NULL,
    category_code  varchar(20)   NOT NULL,           -- exists in silver.category (Task 19 rejects orphans)
    unit_cost      decimal(10,2) NOT NULL,
    list_price     decimal(10,2) NOT NULL,           -- '$3.31' arrives as text; stored as 3.31
    is_active      bit           NOT NULL,           -- TRUE/1/Yes/Y -> 1, 0/N -> 0 (Task 17)
    landing_date   date          NOT NULL,
    file_id        int           NOT NULL CONSTRAINT FK_silver_product_file REFERENCES audit.file_log (file_id),
    source_row_num int           NOT NULL,
    run_id         int           NOT NULL CONSTRAINT FK_silver_product_run REFERENCES audit.etl_run (run_id),
    row_hash       AS CAST(HASHBYTES('SHA2_256', CONCAT_WS(N'|', product_name, category_code, unit_cost,
                       list_price, is_active)) AS binary(32)) PERSISTED,
    created_at     datetime2(3)  NOT NULL CONSTRAINT DF_silver_product_created DEFAULT SYSDATETIME(),
    updated_at     datetime2(3)  NULL,
    CONSTRAINT PK_silver_product PRIMARY KEY (sku),
    CONSTRAINT CK_silver_product_sku CHECK (LEN(sku) > 0 AND DATALENGTH(sku) = LEN(sku)
        AND sku COLLATE Latin1_General_100_BIN2 = UPPER(LTRIM(sku))),
    CONSTRAINT CK_silver_product_category_code CHECK (LEN(category_code) > 0
        AND DATALENGTH(category_code) = LEN(category_code)
        AND category_code COLLATE Latin1_General_100_BIN2 = UPPER(LTRIM(category_code))),
    CONSTRAINT CK_silver_product_amounts CHECK (unit_cost >= 0 AND list_price >= 0)
);
GO

-- city NULL is allowed on purpose: a missing city is a warning, the customer still loads (brief 3.1).
IF OBJECT_ID(N'silver.customer') IS NULL
CREATE TABLE silver.customer (
    customer_id    varchar(20)   NOT NULL,
    first_name     nvarchar(200) NOT NULL,
    last_name      nvarchar(200) NOT NULL,
    email          nvarchar(320) NULL,
    phone          varchar(30)   NULL,
    city           nvarchar(200) NULL,
    state          char(2)       NULL,
    loyalty_tier   varchar(10)   NOT NULL,
    updated_at_source datetime2(0) NOT NULL,         -- CRM updated_at: the newest version wins
    landing_date   date          NOT NULL,
    file_id        int           NOT NULL CONSTRAINT FK_silver_customer_file REFERENCES audit.file_log (file_id),
    source_row_num int           NOT NULL,
    run_id         int           NOT NULL CONSTRAINT FK_silver_customer_run REFERENCES audit.etl_run (run_id),
    -- updated_at_source is left out: a re-sent customer with a new timestamp but the same data is no change
    row_hash       AS CAST(HASHBYTES('SHA2_256', CONCAT_WS(N'|', first_name, last_name, ISNULL(email, N'~'),
                       ISNULL(phone, '~'), ISNULL(city, N'~'), ISNULL(state, '~'), loyalty_tier))
                       AS binary(32)) PERSISTED,
    created_at     datetime2(3)  NOT NULL CONSTRAINT DF_silver_customer_created DEFAULT SYSDATETIME(),
    updated_at     datetime2(3)  NULL,
    CONSTRAINT PK_silver_customer PRIMARY KEY (customer_id),
    CONSTRAINT CK_silver_customer_id CHECK (LEN(customer_id) > 0 AND DATALENGTH(customer_id) = LEN(customer_id)
        AND customer_id COLLATE Latin1_General_100_BIN2 = UPPER(LTRIM(customer_id))),
    CONSTRAINT CK_silver_customer_state
        CHECK (state IS NULL OR state COLLATE Latin1_General_100_BIN2 LIKE '[A-Z][A-Z]'),
    CONSTRAINT CK_silver_customer_tier
        CHECK (loyalty_tier COLLATE Latin1_General_100_BIN2 IN ('Bronze', 'Silver', 'Gold', 'Platinum'))
);
GO

-- One order line. customer_id NULL = walk-in sale, kept (brief 3.1, 4.5); a customer_id the CRM has
-- not sent yet is kept too and linked once it arrives (late-arriving customer, Task 19 / gold).
-- net_sales = quantity x unit_price x (1 - discount_pct), rounded to the cent per line. ROUND on a
-- decimal rounds half away from zero (0.125 -> 0.13), which is the brief's rule; totals sum the lines.
IF OBJECT_ID(N'silver.sales_line') IS NULL
CREATE TABLE silver.sales_line (
    order_id       varchar(20)   NOT NULL,
    line_number    smallint      NOT NULL,
    order_date     date          NOT NULL,
    store_code     varchar(20)   NOT NULL,
    customer_id    varchar(20)   NULL,
    product_sku    varchar(20)   NOT NULL,
    quantity       int           NOT NULL,
    unit_price     decimal(10,2) NOT NULL,
    discount_pct   decimal(5,4)  NOT NULL,           -- 0.05 = 5%; empty in the file -> 0 (Task 17)
    payment_method varchar(20)   NOT NULL,
    net_sales      AS CAST(ROUND(quantity * unit_price * (1 - discount_pct), 2) AS decimal(12,2)) PERSISTED,
    landing_date   date          NOT NULL,
    file_id        int           NOT NULL CONSTRAINT FK_silver_sales_line_file REFERENCES audit.file_log (file_id),
    source_row_num int           NOT NULL,
    run_id         int           NOT NULL CONSTRAINT FK_silver_sales_line_run REFERENCES audit.etl_run (run_id),
    row_hash       AS CAST(HASHBYTES('SHA2_256', CONCAT_WS(N'|', CONVERT(char(8), order_date, 112), store_code,
                       ISNULL(customer_id, '~'), product_sku, quantity, unit_price, discount_pct,
                       payment_method)) AS binary(32)) PERSISTED,
    created_at     datetime2(3)  NOT NULL CONSTRAINT DF_silver_sales_line_created DEFAULT SYSDATETIME(),
    updated_at     datetime2(3)  NULL,
    CONSTRAINT PK_silver_sales_line PRIMARY KEY (order_id, line_number),
    CONSTRAINT CK_silver_sales_line_order_id CHECK (LEN(order_id) > 0 AND DATALENGTH(order_id) = LEN(order_id)
        AND order_id COLLATE Latin1_General_100_BIN2 = UPPER(LTRIM(order_id))),
    CONSTRAINT CK_silver_sales_line_line_number CHECK (line_number > 0),
    CONSTRAINT CK_silver_sales_line_store_code CHECK (LEN(store_code) > 0
        AND DATALENGTH(store_code) = LEN(store_code)
        AND store_code COLLATE Latin1_General_100_BIN2 = UPPER(LTRIM(store_code))),
    CONSTRAINT CK_silver_sales_line_customer_id CHECK (customer_id IS NULL OR (LEN(customer_id) > 0
        AND DATALENGTH(customer_id) = LEN(customer_id)
        AND customer_id COLLATE Latin1_General_100_BIN2 = UPPER(LTRIM(customer_id)))),
    CONSTRAINT CK_silver_sales_line_product_sku CHECK (LEN(product_sku) > 0
        AND DATALENGTH(product_sku) = LEN(product_sku)
        AND product_sku COLLATE Latin1_General_100_BIN2 = UPPER(LTRIM(product_sku))),
    CONSTRAINT CK_silver_sales_line_quantity CHECK (quantity > 0),          -- missing / negative: rejected
    CONSTRAINT CK_silver_sales_line_unit_price CHECK (unit_price >= 0),
    CONSTRAINT CK_silver_sales_line_discount CHECK (discount_pct >= 0 AND discount_pct <= 1),
    CONSTRAINT CK_silver_sales_line_payment CHECK (payment_method COLLATE Latin1_General_100_BIN2
        IN ('Card', 'Cash', 'Mobile Wallet', 'Gift Card'))
);
GO

-- Rows of one file (lineage, checks by file).
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_silver_sales_line_file')
CREATE INDEX IX_silver_sales_line_file ON silver.sales_line (file_id);
GO

-- Gold loads incrementally (Task 33, ADR 0026): "silver rows with run_id > the watermark". run_id is the run
-- that last inserted or updated the row, so it also finds corrections. file_id would not: a late return loaded
-- by silver.usp_recheck_late_returns keeps the file_id of its old file.
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_silver_sales_line_run')
CREATE INDEX IX_silver_sales_line_run ON silver.sales_line (run_id);
GO

-- One return line. reason NULL is allowed: 7 returns arrive with "reason": null (a warning, Task 20);
-- a reason that is given must be one of the five standard ones.
IF OBJECT_ID(N'silver.return_line') IS NULL
CREATE TABLE silver.return_line (
    return_id      varchar(20)   NOT NULL,
    order_id       varchar(20)   NOT NULL,           -- with line_number: the sale line returned
    line_number    smallint      NOT NULL,
    return_date    date          NOT NULL,
    quantity       int           NOT NULL,           -- not more than sold on that line (Task 19)
    reason         varchar(20)   NULL,
    landing_date   date          NOT NULL,
    file_id        int           NOT NULL CONSTRAINT FK_silver_return_line_file REFERENCES audit.file_log (file_id),
    source_row_num int           NOT NULL,
    run_id         int           NOT NULL CONSTRAINT FK_silver_return_line_run REFERENCES audit.etl_run (run_id),
    row_hash       AS CAST(HASHBYTES('SHA2_256', CONCAT_WS(N'|', order_id, line_number,
                       CONVERT(char(8), return_date, 112), quantity, ISNULL(reason, '~'))) AS binary(32))
                       PERSISTED,
    created_at     datetime2(3)  NOT NULL CONSTRAINT DF_silver_return_line_created DEFAULT SYSDATETIME(),
    updated_at     datetime2(3)  NULL,
    CONSTRAINT PK_silver_return_line PRIMARY KEY (return_id),
    CONSTRAINT CK_silver_return_line_return_id CHECK (LEN(return_id) > 0 AND DATALENGTH(return_id) = LEN(return_id)
        AND return_id COLLATE Latin1_General_100_BIN2 = UPPER(LTRIM(return_id))),
    CONSTRAINT CK_silver_return_line_order_id CHECK (LEN(order_id) > 0 AND DATALENGTH(order_id) = LEN(order_id)
        AND order_id COLLATE Latin1_General_100_BIN2 = UPPER(LTRIM(order_id))),
    CONSTRAINT CK_silver_return_line_line_number CHECK (line_number > 0),
    CONSTRAINT CK_silver_return_line_quantity CHECK (quantity > 0),
    CONSTRAINT CK_silver_return_line_reason CHECK (reason IS NULL OR reason COLLATE Latin1_General_100_BIN2
        IN ('Damaged', 'Expired', 'Wrong item', 'Changed mind', 'Not as described'))
);
GO

-- "Return quantity <= quantity sold" and fact_returns look returns up by the sale line.
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_silver_return_line_sale')
CREATE INDEX IX_silver_return_line_sale ON silver.return_line (order_id, line_number);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_silver_return_line_file')
CREATE INDEX IX_silver_return_line_file ON silver.return_line (file_id);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_silver_return_line_run')
CREATE INDEX IX_silver_return_line_run ON silver.return_line (run_id);
GO
