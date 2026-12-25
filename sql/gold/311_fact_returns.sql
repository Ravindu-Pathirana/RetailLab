-- gold.fact_returns: the returns fact of the star schema (Task 31, requirement 4.1, ADR 0024).
--
-- Grain: one row per return line (return_id), the same grain as silver.return_line. A return line returns
-- some units of ONE sale line (order_id, line_number), which must be in gold.fact_sales (foreign key).
-- Corrections of a return update the row in place; nothing is deleted.
--
-- Keys: date_key = the RETURN date (gold.dim_date). store_key, product_key, customer_key and is_walk_in are
-- copied from the returned sale line in gold.fact_sales: the store of the sale and the product and customer
-- VERSIONS valid on the order date (the walk-in member, -1, for a walk-in sale), so returns by category, store or loyalty tier group like the sales they
-- undo (brief question 5: which reasons, categories and stores drive returns).
--
-- Amount (brief metric definition, US dollars):
--   returned_value = returned quantity x the original line's net sales per unit, rounded to the cent,
--                    half away from zero = ROUND(quantity x sale net_sales / sale quantity, 2)
-- Multiplying before dividing keeps the exact per-unit value until the one rounding, so returning a whole line
-- gives back exactly its net sales. Returns are not deducted from net sales (gold.fact_sales).
--
-- Load: gold.usp_load_fact_returns inserts silver return lines the fact does not have and updates those whose
-- silver row_hash changed or whose sale line changed in gold.fact_sales since they were copied (a corrected
-- sale changes the per-unit value and can move to other versions). gold.fact_sales must be loaded first; a
-- return whose sale line or return date is missing stops the load with an error, so no return is dropped.
-- Incremental (Task 33, ADR 0026): it reads only the return lines written by runs after its watermark
-- ('gold.fact_returns') and the returns of sale lines written since then (a corrected sale changes its
-- returns' value), and moves the mark in the same transaction. It runs only after gold.fact_sales has loaded
-- the same run, so a corrected sale line is already in gold when its returns are recalculated.

IF OBJECT_ID(N'gold.fact_returns') IS NULL
CREATE TABLE gold.fact_returns (
    return_id       varchar(20)   NOT NULL,  -- degenerate dimension: the return
    order_id        varchar(20)   NOT NULL,  -- with line_number: the sale line returned (gold.fact_sales)
    line_number     smallint      NOT NULL,
    date_key        int           NOT NULL CONSTRAINT FK_gold_fact_returns_date REFERENCES gold.dim_date (date_key),
    store_key       int           NOT NULL CONSTRAINT FK_gold_fact_returns_store REFERENCES gold.dim_store (store_key),
    product_key     int           NOT NULL CONSTRAINT FK_gold_fact_returns_product REFERENCES gold.dim_product (product_key),
    customer_key    int           NOT NULL CONSTRAINT FK_gold_fact_returns_customer REFERENCES gold.dim_customer (customer_key),
    is_walk_in      bit           NOT NULL,  -- the returned sale had no customer_id: customer_key = -1 (walk-in)
    reason          varchar(20)   NULL,      -- Damaged / Expired / Wrong item / Changed mind / Not as described
    quantity        int           NOT NULL,  -- units returned
    returned_value  decimal(12,2) NOT NULL,
    landing_date    date          NOT NULL,  -- landing date of the silver return line (latest correction)
    source_row_hash binary(32)    NOT NULL,  -- silver.return_line.row_hash when copied: a difference = a correction
    sale_row_hash   binary(32)    NOT NULL,  -- gold.fact_sales.source_row_hash of the sale line when copied
    inserted_run_id int           NOT NULL CONSTRAINT FK_gold_fact_returns_inserted_run REFERENCES audit.etl_run (run_id),
    updated_run_id  int           NULL CONSTRAINT FK_gold_fact_returns_updated_run REFERENCES audit.etl_run (run_id),
    inserted_at     datetime2(3)  NOT NULL CONSTRAINT DF_gold_fact_returns_inserted DEFAULT SYSDATETIME(),
    updated_at      datetime2(3)  NULL,
    CONSTRAINT PK_gold_fact_returns PRIMARY KEY NONCLUSTERED (return_id),
    CONSTRAINT FK_gold_fact_returns_sale FOREIGN KEY (order_id, line_number)
        REFERENCES gold.fact_sales (order_id, line_number),
    CONSTRAINT CK_gold_fact_returns_walk_in CHECK ((is_walk_in = 1 AND customer_key = -1)
                                                OR (is_walk_in = 0 AND customer_key <> -1)),
    CONSTRAINT CK_gold_fact_returns_amounts CHECK (quantity > 0 AND returned_value >= 0)
);
GO

-- Upgrade for databases built before Task 32 (ADR 0025): walk-in rows had an empty customer_key; now they point
-- at the walk-in member (-1) and the key is required. Rows with an empty key must be loaded again first.
IF COLUMNPROPERTY(OBJECT_ID(N'gold.fact_returns'), N'customer_key', 'AllowsNull') = 1
BEGIN
    IF EXISTS (SELECT 1 FROM gold.fact_returns WHERE customer_key IS NULL)
        THROW 50119, N'gold.fact_returns has walk-in rows without the walk-in member: delete them and load again.', 1;
    IF OBJECT_ID(N'gold.CK_gold_fact_returns_walk_in') IS NOT NULL
        ALTER TABLE gold.fact_returns DROP CONSTRAINT CK_gold_fact_returns_walk_in;
    ALTER TABLE gold.fact_returns ALTER COLUMN customer_key int NOT NULL;
    ALTER TABLE gold.fact_returns ADD CONSTRAINT CK_gold_fact_returns_walk_in
        CHECK ((is_walk_in = 1 AND customer_key = -1) OR (is_walk_in = 0 AND customer_key <> -1));
END;
GO

-- Clustered by return date, like gold.fact_sales by sale date: the report reads returns by period.
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'CIX_gold_fact_returns_date')
    CREATE CLUSTERED INDEX CIX_gold_fact_returns_date ON gold.fact_returns (date_key);
GO

-- Returns of a sale line: the foreign key check when a sale line is deleted, and return rate per sale line.
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_gold_fact_returns_sale')
    CREATE INDEX IX_gold_fact_returns_sale ON gold.fact_returns (order_id, line_number);
GO

-- Copies new and corrected return lines from silver into gold.fact_returns, in one transaction. Call it in
-- every run after gold.usp_load_fact_sales (pipeline wiring: Task 67).
--   @rows_inserted  return lines new to the fact
--   @rows_updated   return lines corrected in silver, or whose sale line was corrected, since they were copied
--   @rows_read      silver return lines read: written since the last load, or their sale line was
--   @month_key      yyyymm, for gold.usp_rebuild_month (Task 39, ADR 0034): read every silver return dated in
--                   that month or of a sale line ordered in it instead, and leave the watermark alone.
CREATE OR ALTER PROCEDURE gold.usp_load_fact_returns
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
        THROW 50111, N'gold.usp_load_fact_returns: @run_id is required.', 1;
    DECLARE @first date = IIF(@month_key IS NULL, NULL, DATEFROMPARTS(@month_key / 100, @month_key % 100, 1));
    DECLARE @next date = DATEADD(MONTH, 1, @first);

    -- returns follow their sale lines: gold.fact_sales must have loaded this run first (a month rebuild loads
    -- the month's sale lines just before)
    IF @month_key IS NULL AND audit.fn_watermark(N'gold.fact_sales') < @run_id
        THROW 50113, N'gold.usp_load_fact_returns: load gold.fact_sales for this run first.', 1;

    -- the silver return lines written since the last load (watermark), or whose sale line was, with their sale
    -- line in gold (NULL when it is missing) and their return date key
    DECLARE @mark int = audit.fn_watermark(N'gold.fact_returns');

    SELECT r.return_id, r.order_id, r.line_number, r.reason, r.quantity, r.landing_date, r.row_hash,
           dd.date_key, s.store_key, s.product_key, s.customer_key, s.is_walk_in,
           s.quantity AS sold_quantity, s.net_sales AS sale_net_sales, s.source_row_hash AS sale_row_hash,
           CAST(CASE WHEN f.return_id IS NULL THEN 0 ELSE 1 END AS bit) AS is_update,
           f.source_row_hash AS fact_row_hash, f.sale_row_hash AS fact_sale_row_hash
    INTO #keyed
    FROM silver.return_line AS r
    LEFT JOIN gold.fact_returns AS f ON f.return_id = r.return_id
    LEFT JOIN gold.fact_sales AS s ON s.order_id = r.order_id AND s.line_number = r.line_number
    LEFT JOIN gold.dim_date AS dd ON dd.calendar_date = r.return_date
    WHERE (@month_key IS NULL
           AND (r.run_id > @mark
                OR EXISTS (SELECT 1 FROM silver.sales_line AS sl
                           WHERE sl.order_id = r.order_id AND sl.line_number = r.line_number
                             AND sl.run_id > @mark)))
       OR (r.return_date >= @first AND r.return_date < @next)
       OR EXISTS (SELECT 1 FROM silver.sales_line AS sl
                  WHERE sl.order_id = r.order_id AND sl.line_number = r.line_number
                    AND sl.order_date >= @first AND sl.order_date < @next)
    OPTION (RECOMPILE);
    SET @rows_read = @@ROWCOUNT;

    -- written: not in the fact yet, changed in silver, or their sale line changed in gold
    DELETE #keyed
    WHERE is_update = 1 AND fact_row_hash = row_hash AND fact_sale_row_hash = sale_row_hash;

    -- a return without its sale line or date means fact_sales or dim_date was not loaded first: stop, drop
    -- nothing (silver only holds returns of known sale lines, RETURN_ORDER_ORPHAN)
    DECLARE @no_date int, @no_sale int;
    SELECT @no_date = SUM(CASE WHEN date_key IS NULL THEN 1 ELSE 0 END),
           @no_sale = SUM(CASE WHEN sale_row_hash IS NULL THEN 1 ELSE 0 END)
    FROM #keyed;
    IF @no_date + @no_sale > 0
    BEGIN
        DECLARE @message nvarchar(400) = CONCAT(N'gold.usp_load_fact_returns: return lines without ',
            N'their return date or sale line (date ', @no_date, N', sale line ', @no_sale,
            N'). Load gold.dim_date and gold.fact_sales first.');
        THROW 50112, @message, 1;
    END;

    DECLARE @now datetime2(3) = SYSDATETIME();

    BEGIN TRANSACTION;

    -- returned value = returned quantity x the sale line's net sales per unit, rounded to the cent (ROUND on a
    -- decimal rounds half away from zero); multiplied before divided, so the per-unit value is not rounded
    UPDATE f
    SET order_id = k.order_id, line_number = k.line_number, date_key = k.date_key, store_key = k.store_key,
        product_key = k.product_key, customer_key = k.customer_key, is_walk_in = k.is_walk_in,
        reason = k.reason, quantity = k.quantity,
        returned_value = ROUND(k.quantity * k.sale_net_sales / k.sold_quantity, 2),
        landing_date = k.landing_date, source_row_hash = k.row_hash, sale_row_hash = k.sale_row_hash,
        updated_run_id = @run_id, updated_at = @now
    FROM gold.fact_returns AS f
    JOIN #keyed AS k ON k.return_id = f.return_id
    WHERE k.is_update = 1;
    SET @rows_updated = @@ROWCOUNT;

    INSERT gold.fact_returns (return_id, order_id, line_number, date_key, store_key, product_key, customer_key,
                              is_walk_in, reason, quantity, returned_value, landing_date, source_row_hash,
                              sale_row_hash, inserted_run_id)
    SELECT k.return_id, k.order_id, k.line_number, k.date_key, k.store_key, k.product_key, k.customer_key,
           k.is_walk_in, k.reason, k.quantity, ROUND(k.quantity * k.sale_net_sales / k.sold_quantity, 2),
           k.landing_date, k.row_hash, k.sale_row_hash, @run_id
    FROM #keyed AS k
    WHERE k.is_update = 0
    ORDER BY k.date_key;
    SET @rows_inserted = @@ROWCOUNT;

    -- with the writes: a failed load leaves the mark where it was, so the next run reads these lines again;
    -- a month rebuild leaves it alone
    IF @month_key IS NULL
        EXEC audit.usp_move_watermark N'gold.fact_returns', @run_id, @rows_read;

    COMMIT;
END;
GO
