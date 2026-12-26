-- gold.fact_sales: the sales fact of the star schema (Task 30, requirements 4.1 and 4.7, ADR 0023).
--
-- Grain: one row per order line (order_id, line_number), the same grain as silver.sales_line. Every cleaned
-- sale line is here once: corrections update the row in place (4.4), nothing is deleted.
--
-- Keys: date_key (gold.dim_date), store_key (gold.dim_store, Type 1), and the VERSION of the product and the
-- customer valid on the order date (order_date BETWEEN valid_from AND valid_to, ADR 0021 / 0022). A sale of a
-- customer the CRM has not sent yet points at its placeholder, which is filled in later with the same key.
-- A walk-in sale (no customer_id, is_walk_in = 1) points at the walk-in member, customer_key -1 (Task 32,
-- ADR 0025): every line has a customer key, and walk-in sales are reported as walk-in.
--
-- Amounts follow the brief's metric definitions, in US dollars:
--   gross_sales     = quantity x unit_price
--   net_sales       = quantity x unit_price x (1 - discount_pct), rounded to the cent per line, half away from
--                     zero: copied from silver.sales_line.net_sales, so the metric is defined in one place
--   discount_amount = gross_sales - net_sales
--   cost_of_sales   = quantity x unit_cost of the product version valid on the order date
--   gross_margin    = net_sales - cost_of_sales;  is_below_cost = 1 when net_sales < cost_of_sales
-- Totals sum the rounded lines; returns are not deducted (gold.fact_returns). CHECK constraints keep the
-- amounts consistent with each other.
--
-- Load: gold.usp_load_fact_sales inserts silver lines the fact does not have and updates the lines whose
-- silver row_hash changed (corrections). The dimensions must be loaded first; a line whose date, store,
-- product or customer is not in its dimension stops the load with an error, so no sale is ever dropped.
-- Incremental (Task 33, ADR 0026): it reads only the silver lines written by runs after its watermark
-- (silver.sales_line.run_id > audit.watermark 'gold.fact_sales') and moves the mark in the same transaction.

IF OBJECT_ID(N'gold.fact_sales') IS NULL
CREATE TABLE gold.fact_sales (
    order_id        varchar(20)   NOT NULL,  -- degenerate dimension: the order (order count = distinct order_id)
    line_number     smallint      NOT NULL,
    date_key        int           NOT NULL CONSTRAINT FK_gold_fact_sales_date REFERENCES gold.dim_date (date_key),
    store_key       int           NOT NULL CONSTRAINT FK_gold_fact_sales_store REFERENCES gold.dim_store (store_key),
    product_key     int           NOT NULL CONSTRAINT FK_gold_fact_sales_product REFERENCES gold.dim_product (product_key),
    customer_key    int           NOT NULL CONSTRAINT FK_gold_fact_sales_customer REFERENCES gold.dim_customer (customer_key),
    is_walk_in      bit           NOT NULL,  -- no customer_id on the sale: customer_key = -1, the walk-in member
    payment_method  varchar(20)   NOT NULL,  -- Card / Cash / Mobile Wallet / Gift Card
    quantity        int           NOT NULL,
    unit_price      decimal(10,2) NOT NULL,
    discount_pct    decimal(5,4)  NOT NULL,  -- 0.05 = 5%
    gross_sales     decimal(12,2) NOT NULL,
    discount_amount decimal(12,2) NOT NULL,
    net_sales       decimal(12,2) NOT NULL,
    unit_cost       decimal(10,2) NOT NULL,  -- of the product version valid on the order date
    cost_of_sales   decimal(12,2) NOT NULL,
    gross_margin    decimal(12,2) NOT NULL,
    is_below_cost   bit           NOT NULL,
    landing_date    date          NOT NULL,  -- landing date of the silver line (latest correction)
    source_row_hash binary(32)    NOT NULL,  -- silver.sales_line.row_hash when copied: a difference = a correction
    inserted_run_id int           NOT NULL CONSTRAINT FK_gold_fact_sales_inserted_run REFERENCES audit.etl_run (run_id),
    updated_run_id  int           NULL CONSTRAINT FK_gold_fact_sales_updated_run REFERENCES audit.etl_run (run_id),
    inserted_at     datetime2(3)  NOT NULL CONSTRAINT DF_gold_fact_sales_inserted DEFAULT SYSDATETIME(),
    updated_at      datetime2(3)  NULL,
    CONSTRAINT PK_gold_fact_sales PRIMARY KEY NONCLUSTERED (order_id, line_number),
    CONSTRAINT CK_gold_fact_sales_walk_in CHECK ((is_walk_in = 1 AND customer_key = -1)
                                              OR (is_walk_in = 0 AND customer_key <> -1)),
    CONSTRAINT CK_gold_fact_sales_amounts CHECK (
        gross_sales = quantity * unit_price
        AND discount_amount = gross_sales - net_sales
        AND cost_of_sales = quantity * unit_cost
        AND gross_margin = net_sales - cost_of_sales
        AND is_below_cost = CASE WHEN net_sales < cost_of_sales THEN 1 ELSE 0 END)
);
GO

-- Upgrade for databases built before Task 32 (ADR 0025): walk-in rows had an empty customer_key; now they point
-- at the walk-in member (-1) and the key is required. Rows with an empty key must be loaded again first.
IF COLUMNPROPERTY(OBJECT_ID(N'gold.fact_sales'), N'customer_key', 'AllowsNull') = 1
BEGIN
    IF EXISTS (SELECT 1 FROM gold.fact_sales WHERE customer_key IS NULL)
        THROW 50109, N'gold.fact_sales has walk-in rows without the walk-in member: delete them and load again.', 1;
    IF OBJECT_ID(N'gold.CK_gold_fact_sales_walk_in') IS NOT NULL
        ALTER TABLE gold.fact_sales DROP CONSTRAINT CK_gold_fact_sales_walk_in;
    ALTER TABLE gold.fact_sales ALTER COLUMN customer_key int NOT NULL;
    ALTER TABLE gold.fact_sales ADD CONSTRAINT CK_gold_fact_sales_walk_in
        CHECK ((is_walk_in = 1 AND customer_key = -1) OR (is_walk_in = 0 AND customer_key <> -1));
END;
GO

-- Clustered by date: the report reads sales by period ("monthly sales by region and store"). Measured against a
-- clustered columnstore at 0.5M lines (Task 44, ADR 0040): the monthly sales query went from 0.16 s to 0.14 s,
-- but the history fact load took 3.5 s longer and every daily fact load 0.5 s longer (delta store), so the
-- rowstore stays. Revisit when the fact is tens of millions of rows.
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'CIX_gold_fact_sales_date')
    CREATE CLUSTERED INDEX CIX_gold_fact_sales_date ON gold.fact_sales (date_key);
GO

-- Copies new and corrected sale lines from silver into gold.fact_sales, in one transaction. Call it in every
-- run after the dimensions (pipeline wiring: Task 67).
--   @rows_inserted  sale lines new to the fact
--   @rows_updated   sale lines corrected in silver since they were copied (the new values replace the old)
--   @rows_read      silver lines read: those written since the last load (new, corrected or sent again)
--   @month_key      yyyymm, for gold.usp_rebuild_month (Task 39, ADR 0034): read every silver line ordered in
--                   that month instead, and leave the watermark alone. NULL (the default) = the daily load.
CREATE OR ALTER PROCEDURE gold.usp_load_fact_sales
    @run_id        int,
    @rows_inserted int = NULL OUTPUT,
    @rows_updated  int = NULL OUTPUT,
    @rows_read     int = NULL OUTPUT,
    @month_key     int = NULL
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    IF @run_id IS NULL
        THROW 50101, N'gold.usp_load_fact_sales: @run_id is required.', 1;
    DECLARE @first date = IIF(@month_key IS NULL, NULL, DATEFROMPARTS(@month_key / 100, @month_key % 100, 1));
    DECLARE @next date = DATEADD(MONTH, 1, @first);

    -- the silver lines written since the last load (watermark), then only those not in the fact yet or changed
    -- since they were copied (a line sent again with the same values is read but not written)
    DECLARE @mark int = audit.fn_watermark(N'gold.fact_sales');

    SELECT s.order_id, s.line_number, s.order_date, s.store_code, s.customer_id, s.product_sku,
           s.payment_method, s.quantity, s.unit_price, s.discount_pct, s.net_sales, s.landing_date, s.row_hash,
           CAST(CASE WHEN f.order_id IS NULL THEN 0 ELSE 1 END AS bit) AS is_update,
           f.source_row_hash AS fact_row_hash
    INTO #todo
    FROM silver.sales_line AS s
    LEFT JOIN gold.fact_sales AS f ON f.order_id = s.order_id AND f.line_number = s.line_number
    WHERE (@month_key IS NULL AND s.run_id > @mark)
       OR (s.order_date >= @first AND s.order_date < @next)
    OPTION (RECOMPILE);
    SET @rows_read = @@ROWCOUNT;

    DELETE #todo WHERE is_update = 1 AND fact_row_hash = row_hash;

    -- their dimension keys: the product and customer versions valid on the order date; a walk-in sale gets the
    -- walk-in member ('WALK-IN', valid on every date)
    SELECT t.*, dd.date_key, ds.store_key, dp.product_key, dp.unit_cost, dc.customer_key
    INTO #keyed
    FROM #todo AS t
    LEFT JOIN gold.dim_date AS dd ON dd.calendar_date = t.order_date
    LEFT JOIN gold.dim_store AS ds ON ds.store_code = t.store_code
    LEFT JOIN gold.dim_product AS dp ON dp.sku = t.product_sku
                                    AND t.order_date BETWEEN dp.valid_from AND dp.valid_to
    LEFT JOIN gold.dim_customer AS dc ON dc.customer_id = ISNULL(t.customer_id, 'WALK-IN')
                                     AND t.order_date BETWEEN dc.valid_from AND dc.valid_to;

    -- a line without its dimension row means a dimension was not loaded first: stop, drop nothing
    DECLARE @no_date int, @no_store int, @no_product int, @no_customer int;
    SELECT @no_date = SUM(CASE WHEN date_key IS NULL THEN 1 ELSE 0 END),
           @no_store = SUM(CASE WHEN store_key IS NULL THEN 1 ELSE 0 END),
           @no_product = SUM(CASE WHEN product_key IS NULL THEN 1 ELSE 0 END),
           @no_customer = SUM(CASE WHEN customer_key IS NULL THEN 1 ELSE 0 END)
    FROM #keyed;
    IF @no_date + @no_store + @no_product + @no_customer > 0
    BEGIN
        DECLARE @message nvarchar(400) = CONCAT(N'gold.usp_load_fact_sales: sale lines without a dimension row ',
            N'(date ', @no_date, N', store ', @no_store, N', product ', @no_product, N', customer ', @no_customer,
            N'). Load gold.dim_date, dim_store, dim_product and dim_customer first.');
        THROW 50102, @message, 1;
    END;

    DECLARE @now datetime2(3) = SYSDATETIME();

    BEGIN TRANSACTION;

    -- corrections: the latest silver values replace the line in place (one row, the new quantity)
    UPDATE f
    SET date_key = k.date_key, store_key = k.store_key, product_key = k.product_key,
        customer_key = k.customer_key, is_walk_in = CASE WHEN k.customer_id IS NULL THEN 1 ELSE 0 END,
        payment_method = k.payment_method, quantity = k.quantity, unit_price = k.unit_price,
        discount_pct = k.discount_pct, gross_sales = k.quantity * k.unit_price,
        discount_amount = k.quantity * k.unit_price - k.net_sales, net_sales = k.net_sales,
        unit_cost = k.unit_cost, cost_of_sales = k.quantity * k.unit_cost,
        gross_margin = k.net_sales - k.quantity * k.unit_cost,
        is_below_cost = CASE WHEN k.net_sales < k.quantity * k.unit_cost THEN 1 ELSE 0 END,
        landing_date = k.landing_date, source_row_hash = k.row_hash, updated_run_id = @run_id, updated_at = @now
    FROM gold.fact_sales AS f
    JOIN #keyed AS k ON k.order_id = f.order_id AND k.line_number = f.line_number
    WHERE k.is_update = 1;
    SET @rows_updated = @@ROWCOUNT;

    INSERT gold.fact_sales (order_id, line_number, date_key, store_key, product_key, customer_key, is_walk_in,
                            payment_method, quantity, unit_price, discount_pct, gross_sales, discount_amount,
                            net_sales, unit_cost, cost_of_sales, gross_margin, is_below_cost, landing_date,
                            source_row_hash, inserted_run_id)
    SELECT k.order_id, k.line_number, k.date_key, k.store_key, k.product_key, k.customer_key,
           CASE WHEN k.customer_id IS NULL THEN 1 ELSE 0 END, k.payment_method, k.quantity, k.unit_price,
           k.discount_pct, k.quantity * k.unit_price, k.quantity * k.unit_price - k.net_sales, k.net_sales,
           k.unit_cost, k.quantity * k.unit_cost, k.net_sales - k.quantity * k.unit_cost,
           CASE WHEN k.net_sales < k.quantity * k.unit_cost THEN 1 ELSE 0 END, k.landing_date, k.row_hash, @run_id
    FROM #keyed AS k
    WHERE k.is_update = 0
    ORDER BY k.date_key;
    SET @rows_inserted = @@ROWCOUNT;

    -- with the writes: a failed load leaves the mark where it was, so the next run reads these lines again.
    -- A month rebuild leaves it alone: lines newer than the mark are read again by the next daily load (and
    -- skipped there, their hash unchanged).
    IF @month_key IS NULL
        EXEC audit.usp_move_watermark N'gold.fact_sales', @run_id, @rows_read;

    COMMIT;
END;
GO
