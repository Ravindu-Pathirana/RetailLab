-- Reject rules (Task 19, ADR 0012): which rows of a loaded file must not reach silver, and why.
--
--   audit.dq_rule                    the catalogue: one row per rule (code, source, column, meaning)
--   silver.fn_reject_<bronze table>(@file_id)
--                                    one row per rule a bronze row breaks:
--                                    (file_id, source_row_num, rule_code, column_name, bad_value)
--
-- A row with at least one reject is not loaded; every other row of the file still is (brief 3.1: "handled
-- without failing the whole load"). Writing these rows to audit.dq_error is Task 21; warnings that let the
-- row load (missing city) are Task 20.
--
-- How every function works: the clean view (205) gives the cleaned value, bronze gives the raw value. A
-- required value is MISSING when the raw value is empty, INVALID or UNKNOWN when something was sent but the
-- cleaning or the parser could not read it (cleaning gives NULL, ADR 0010 / 0011), and ORPHAN when it reads
-- fine but points at a store, product, category or sale line that silver does not have. The rules are listed
-- as rows of a VALUES table (rule, column, raw value, broken?), so each rule is one readable line.
--
-- ORDER MATTERS: orphans are checked against the silver tables as they are when the function runs, so the
-- silver load of one business date must go stores -> categories -> products -> customers -> sales ->
-- returns (STR013 arrives in the store file of 30 Nov, the same day as its first sales).
--
-- Keys are compared as varchar(20), the silver type, so the lookup can use the silver primary key; a key
-- longer than 20 characters cannot be in silver and is reported as orphan (or INVALID for the row's own key).

MERGE audit.dq_rule AS target
USING (VALUES
    -- store_master
    ('STORE_CODE_MISSING',        'store_master', 'store_code',  'REJECT', N'Store code is empty'),
    ('STORE_CODE_INVALID',        'store_master', 'store_code',  'REJECT', N'Store code is longer than 20 characters'),
    ('STORE_NAME_MISSING',        'store_master', 'store_name',  'REJECT', N'Store name is empty'),
    ('STORE_NAME_INVALID',        'store_master', 'store_name',  'REJECT', N'Store name is longer than 200 characters'),
    ('STORE_CITY_MISSING',        'store_master', 'city',        'REJECT', N'Store city is empty'),
    ('STORE_STATE_MISSING',       'store_master', 'state',       'REJECT', N'Store state is empty'),
    ('STORE_STATE_INVALID',       'store_master', 'state',       'REJECT', N'Store state is not two letters'),
    ('STORE_REGION_MISSING',      'store_master', 'region',      'REJECT', N'Store region is empty'),
    ('STORE_REGION_UNKNOWN',      'store_master', 'region',      'REJECT', N'Store region is not North, South, East or West'),
    ('STORE_OPEN_DATE_MISSING',   'store_master', 'open_date',   'REJECT', N'Store open date is empty'),
    ('STORE_OPEN_DATE_INVALID',   'store_master', 'open_date',   'REJECT', N'Store open date is not a valid YYYY-MM-DD, DD/MM/YYYY or YYYYMMDD date'),
    -- erp_products, Categories sheet
    ('CATEGORY_CODE_MISSING',     'erp_products', 'category_code', 'REJECT', N'Category code is empty'),
    ('CATEGORY_CODE_INVALID',     'erp_products', 'category_code', 'REJECT', N'Category code is longer than 20 characters'),
    ('CATEGORY_NAME_MISSING',     'erp_products', 'category_name', 'REJECT', N'Category name is empty'),
    ('CATEGORY_NAME_INVALID',     'erp_products', 'category_name', 'REJECT', N'Category name is longer than 200 characters'),
    ('CATEGORY_DEPARTMENT_MISSING', 'erp_products', 'department',  'REJECT', N'Category department is empty'),
    -- erp_products, Products sheet
    ('PRODUCT_SKU_MISSING',       'erp_products', 'sku',           'REJECT', N'SKU is empty'),
    ('PRODUCT_SKU_INVALID',       'erp_products', 'sku',           'REJECT', N'SKU is longer than 20 characters'),
    ('PRODUCT_NAME_MISSING',      'erp_products', 'product_name',  'REJECT', N'Product name is empty'),
    ('PRODUCT_NAME_INVALID',      'erp_products', 'product_name',  'REJECT', N'Product name is longer than 200 characters'),
    ('PRODUCT_CATEGORY_MISSING',  'erp_products', 'category_code', 'REJECT', N'Product category code is empty'),
    ('PRODUCT_CATEGORY_ORPHAN',   'erp_products', 'category_code', 'REJECT', N'Product category code is not a known category'),
    ('PRODUCT_COST_MISSING',      'erp_products', 'unit_cost',     'REJECT', N'Unit cost is empty'),
    ('PRODUCT_COST_INVALID',      'erp_products', 'unit_cost',     'REJECT', N'Unit cost is not an amount (number, optional leading $, at most 2 decimals, not negative)'),
    ('PRODUCT_PRICE_MISSING',     'erp_products', 'list_price',    'REJECT', N'List price is empty'),
    ('PRODUCT_PRICE_INVALID',     'erp_products', 'list_price',    'REJECT', N'List price is not an amount (number, optional leading $, at most 2 decimals, not negative)'),
    ('PRODUCT_ACTIVE_MISSING',    'erp_products', 'is_active',     'REJECT', N'Is Active is empty'),
    ('PRODUCT_ACTIVE_UNKNOWN',    'erp_products', 'is_active',     'REJECT', N'Is Active is not one of TRUE/YES/Y/1 or FALSE/NO/N/0'),
    -- crm_customers
    ('CUSTOMER_ID_MISSING',       'crm_customers', 'customer_id',  'REJECT', N'Customer id is empty'),
    ('CUSTOMER_ID_INVALID',       'crm_customers', 'customer_id',  'REJECT', N'Customer id is longer than 20 characters'),
    ('CUSTOMER_FIRST_NAME_MISSING', 'crm_customers', 'name_first', 'REJECT', N'First name is empty'),
    ('CUSTOMER_LAST_NAME_MISSING', 'crm_customers', 'name_last',   'REJECT', N'Last name is empty'),
    ('CUSTOMER_EMAIL_INVALID',    'crm_customers', 'contact_email', 'REJECT', N'E-mail is longer than 320 characters'),
    ('CUSTOMER_PHONE_INVALID',    'crm_customers', 'contact_phone', 'REJECT', N'Phone is longer than 30 characters'),
    ('CUSTOMER_STATE_INVALID',    'crm_customers', 'address_state', 'REJECT', N'State is given but is not two letters'),
    ('CUSTOMER_TIER_MISSING',     'crm_customers', 'loyalty_tier', 'REJECT', N'Loyalty tier is empty'),
    ('CUSTOMER_TIER_UNKNOWN',     'crm_customers', 'loyalty_tier', 'REJECT', N'Loyalty tier is not Bronze, Silver, Gold or Platinum'),
    ('CUSTOMER_UPDATED_AT_MISSING', 'crm_customers', 'updated_at', 'REJECT', N'updated_at is empty'),
    ('CUSTOMER_UPDATED_AT_INVALID', 'crm_customers', 'updated_at', 'REJECT', N'updated_at is not a YYYY-MM-DDTHH:MM:SS timestamp'),
    -- pos_sales
    ('SALES_ORDER_ID_MISSING',    'pos_sales', 'order_id',       'REJECT', N'Order id is empty'),
    ('SALES_ORDER_ID_INVALID',    'pos_sales', 'order_id',       'REJECT', N'Order id is longer than 20 characters'),
    ('SALES_LINE_NUMBER_INVALID', 'pos_sales', 'line_number',    'REJECT', N'Line number is empty, not a whole number, or not positive'),
    ('SALES_DATE_MISSING',        'pos_sales', 'order_date',     'REJECT', N'Order date is empty'),
    ('SALES_DATE_INVALID',        'pos_sales', 'order_date',     'REJECT', N'Order date is not a valid YYYY-MM-DD, DD/MM/YYYY or YYYYMMDD date'),
    ('SALES_STORE_MISSING',       'pos_sales', 'store_code',     'REJECT', N'Store code is empty'),
    ('SALES_STORE_ORPHAN',        'pos_sales', 'store_code',     'REJECT', N'Store code is not a known store'),
    ('SALES_CUSTOMER_INVALID',    'pos_sales', 'customer_id',    'REJECT', N'Customer id is longer than 20 characters (an empty one is a walk-in sale and is kept)'),
    ('SALES_PRODUCT_MISSING',     'pos_sales', 'product_sku',    'REJECT', N'Product SKU is empty'),
    ('SALES_PRODUCT_ORPHAN',      'pos_sales', 'product_sku',    'REJECT', N'Product SKU is not a known product'),
    ('SALES_QTY_MISSING',         'pos_sales', 'quantity',       'REJECT', N'Quantity is empty'),
    ('SALES_QTY_INVALID',         'pos_sales', 'quantity',       'REJECT', N'Quantity is not a whole number'),
    ('SALES_QTY_NOT_POSITIVE',    'pos_sales', 'quantity',       'REJECT', N'Quantity is zero or negative'),
    ('SALES_PRICE_MISSING',       'pos_sales', 'unit_price',     'REJECT', N'Unit price is empty'),
    ('SALES_PRICE_INVALID',       'pos_sales', 'unit_price',     'REJECT', N'Unit price is not an amount (number, optional leading $, at most 2 decimals, not negative)'),
    ('SALES_DISCOUNT_INVALID',    'pos_sales', 'discount_pct',   'REJECT', N'Discount is not a number between 0 and 1 (an empty one means no discount)'),
    ('SALES_PAYMENT_MISSING',     'pos_sales', 'payment_method', 'REJECT', N'Payment method is empty'),
    ('SALES_PAYMENT_UNKNOWN',     'pos_sales', 'payment_method', 'REJECT', N'Payment method is not Card, Cash, Mobile Wallet or Gift Card'),
    -- returns
    ('RETURN_ID_MISSING',         'returns', 'return_id',   'REJECT', N'Return id is empty'),
    ('RETURN_ID_INVALID',         'returns', 'return_id',   'REJECT', N'Return id is longer than 20 characters'),
    ('RETURN_ORDER_MISSING',      'returns', 'order_id',    'REJECT', N'Order id of the returned sale is empty'),
    ('RETURN_LINE_NUMBER_INVALID', 'returns', 'line_number', 'REJECT', N'Line number of the returned sale is empty, not a whole number, or not positive'),
    ('RETURN_ORDER_ORPHAN',       'returns', 'order_id',    'REJECT', N'The returned sale line (order id + line number) is not a known sale'),
    ('RETURN_DATE_MISSING',       'returns', 'return_date', 'REJECT', N'Return date is empty'),
    ('RETURN_DATE_INVALID',       'returns', 'return_date', 'REJECT', N'Return date is not a valid YYYY-MM-DD, DD/MM/YYYY or YYYYMMDD date'),
    ('RETURN_QTY_MISSING',        'returns', 'quantity',    'REJECT', N'Returned quantity is empty'),
    ('RETURN_QTY_INVALID',        'returns', 'quantity',    'REJECT', N'Returned quantity is not a whole number'),
    ('RETURN_QTY_NOT_POSITIVE',   'returns', 'quantity',    'REJECT', N'Returned quantity is zero or negative'),
    ('RETURN_QTY_EXCEEDS_SOLD',   'returns', 'quantity',    'REJECT', N'All returns of this sale line together are more than was sold'),
    ('RETURN_REASON_UNKNOWN',     'returns', 'reason',      'REJECT', N'Reason is given but is not one of the five standard reasons')
) AS source (rule_code, source_name, column_name, severity, description)
ON target.rule_code = source.rule_code
WHEN MATCHED AND (target.source_name <> source.source_name OR target.column_name <> source.column_name
                  OR target.severity <> source.severity
                  OR target.description COLLATE Latin1_General_100_BIN2 <> source.description)
    THEN UPDATE SET source_name = source.source_name, column_name = source.column_name,
                    severity = source.severity, description = source.description
WHEN NOT MATCHED BY TARGET
    THEN INSERT (rule_code, source_name, column_name, severity, description)
         VALUES (source.rule_code, source.source_name, source.column_name, source.severity, source.description);
-- No DELETE: audit.dq_error keeps the codes of past rejects, and a rule removed here must stay explainable.
GO

CREATE OR ALTER FUNCTION silver.fn_reject_store_master (@file_id int)
RETURNS TABLE
AS
RETURN
    SELECT v.file_id, v.source_row_num, r.rule_code, r.column_name, r.bad_value
    FROM silver.v_clean_store_master AS v
    JOIN bronze.store_master AS b ON b.file_id = v.file_id AND b.source_row_num = v.source_row_num
    CROSS APPLY silver.fn_clean_text(b.region)    AS region_raw
    CROSS APPLY silver.fn_clean_text(b.open_date) AS date_raw
    CROSS APPLY (VALUES
        ('STORE_CODE_MISSING',      'store_code', b.store_code, IIF(v.store_code IS NULL, 1, 0)),
        ('STORE_CODE_INVALID',      'store_code', b.store_code, IIF(LEN(v.store_code) > 20, 1, 0)),
        ('STORE_NAME_MISSING',      'store_name', b.store_name, IIF(v.store_name IS NULL, 1, 0)),
        ('STORE_NAME_INVALID',      'store_name', b.store_name, IIF(LEN(v.store_name) > 200, 1, 0)),
        ('STORE_CITY_MISSING',      'city',       b.city,       IIF(v.city IS NULL, 1, 0)),
        ('STORE_STATE_MISSING',     'state',      b.state,      IIF(v.state IS NULL, 1, 0)),
        ('STORE_STATE_INVALID',     'state',      b.state,
            IIF(v.state IS NOT NULL AND v.state COLLATE Latin1_General_100_BIN2 NOT LIKE '[A-Z][A-Z]', 1, 0)),
        ('STORE_REGION_MISSING',    'region',     b.region,     IIF(region_raw.value IS NULL, 1, 0)),
        ('STORE_REGION_UNKNOWN',    'region',     b.region,     IIF(region_raw.value IS NOT NULL AND v.region IS NULL, 1, 0)),
        ('STORE_OPEN_DATE_MISSING', 'open_date',  b.open_date,  IIF(date_raw.value IS NULL, 1, 0)),
        ('STORE_OPEN_DATE_INVALID', 'open_date',  b.open_date,  IIF(date_raw.value IS NOT NULL AND v.open_date IS NULL, 1, 0))
    ) AS r (rule_code, column_name, bad_value, broken)
    WHERE v.file_id = @file_id AND r.broken = 1;
GO

CREATE OR ALTER FUNCTION silver.fn_reject_erp_category (@file_id int)
RETURNS TABLE
AS
RETURN
    SELECT v.file_id, v.source_row_num, r.rule_code, r.column_name, r.bad_value
    FROM silver.v_clean_erp_category AS v
    JOIN bronze.erp_category AS b ON b.file_id = v.file_id AND b.source_row_num = v.source_row_num
    CROSS APPLY (VALUES
        ('CATEGORY_CODE_MISSING',       'category_code', b.category_code, IIF(v.category_code IS NULL, 1, 0)),
        ('CATEGORY_CODE_INVALID',       'category_code', b.category_code, IIF(LEN(v.category_code) > 20, 1, 0)),
        ('CATEGORY_NAME_MISSING',       'category_name', b.category_name, IIF(v.category_name IS NULL, 1, 0)),
        ('CATEGORY_NAME_INVALID',       'category_name', b.category_name, IIF(LEN(v.category_name) > 200, 1, 0)),
        ('CATEGORY_DEPARTMENT_MISSING', 'department',    b.department,    IIF(v.department IS NULL, 1, 0))
    ) AS r (rule_code, column_name, bad_value, broken)
    WHERE v.file_id = @file_id AND r.broken = 1;
GO

-- Products are checked against silver.category, so the Categories sheet of the same file loads first.
CREATE OR ALTER FUNCTION silver.fn_reject_erp_product (@file_id int)
RETURNS TABLE
AS
RETURN
    SELECT v.file_id, v.source_row_num, r.rule_code, r.column_name, r.bad_value
    FROM silver.v_clean_erp_product AS v
    JOIN bronze.erp_product AS b ON b.file_id = v.file_id AND b.source_row_num = v.source_row_num
    CROSS APPLY silver.fn_clean_text(b.unit_cost)  AS cost_raw
    CROSS APPLY silver.fn_clean_text(b.list_price) AS price_raw
    CROSS APPLY silver.fn_clean_text(b.is_active)  AS active_raw
    CROSS APPLY (SELECT CAST(IIF(LEN(v.category_code) <= 20, v.category_code, NULL) AS varchar(20)) AS category) AS k
    OUTER APPLY (SELECT 1 AS found FROM silver.category AS c WHERE c.category_code = k.category) AS category
    CROSS APPLY (VALUES
        ('PRODUCT_SKU_MISSING',      'sku',           b.sku,           IIF(v.sku IS NULL, 1, 0)),
        ('PRODUCT_SKU_INVALID',      'sku',           b.sku,           IIF(LEN(v.sku) > 20, 1, 0)),
        ('PRODUCT_NAME_MISSING',     'product_name',  b.product_name,  IIF(v.product_name IS NULL, 1, 0)),
        ('PRODUCT_NAME_INVALID',     'product_name',  b.product_name,  IIF(LEN(v.product_name) > 200, 1, 0)),
        ('PRODUCT_CATEGORY_MISSING', 'category_code', b.category_code, IIF(v.category_code IS NULL, 1, 0)),
        ('PRODUCT_CATEGORY_ORPHAN',  'category_code', b.category_code,
            IIF(v.category_code IS NOT NULL AND category.found IS NULL, 1, 0)),
        ('PRODUCT_COST_MISSING',     'unit_cost',     b.unit_cost,     IIF(cost_raw.value IS NULL, 1, 0)),
        ('PRODUCT_COST_INVALID',     'unit_cost',     b.unit_cost,
            IIF(cost_raw.value IS NOT NULL AND (v.unit_cost IS NULL OR v.unit_cost < 0 OR v.unit_cost >= 100000000), 1, 0)),
        ('PRODUCT_PRICE_MISSING',    'list_price',    b.list_price,    IIF(price_raw.value IS NULL, 1, 0)),
        ('PRODUCT_PRICE_INVALID',    'list_price',    b.list_price,
            IIF(price_raw.value IS NOT NULL AND (v.list_price IS NULL OR v.list_price < 0 OR v.list_price >= 100000000), 1, 0)),
        ('PRODUCT_ACTIVE_MISSING',   'is_active',     b.is_active,     IIF(active_raw.value IS NULL, 1, 0)),
        ('PRODUCT_ACTIVE_UNKNOWN',   'is_active',     b.is_active,     IIF(active_raw.value IS NOT NULL AND v.is_active IS NULL, 1, 0))
    ) AS r (rule_code, column_name, bad_value, broken)
    WHERE v.file_id = @file_id AND r.broken = 1;
GO

-- A missing city is not here on purpose: it is a warning, the customer still loads (Task 20).
CREATE OR ALTER FUNCTION silver.fn_reject_crm_customer (@file_id int)
RETURNS TABLE
AS
RETURN
    SELECT v.file_id, v.source_row_num, r.rule_code, r.column_name, r.bad_value
    FROM silver.v_clean_crm_customer AS v
    JOIN bronze.crm_customer AS b ON b.file_id = v.file_id AND b.source_row_num = v.source_row_num
    CROSS APPLY silver.fn_clean_text(b.loyalty_tier) AS tier_raw
    CROSS APPLY silver.fn_clean_text(b.updated_at)   AS updated_raw
    CROSS APPLY (VALUES
        ('CUSTOMER_ID_MISSING',         'customer_id',   b.customer_id,   IIF(v.customer_id IS NULL, 1, 0)),
        ('CUSTOMER_ID_INVALID',         'customer_id',   b.customer_id,   IIF(LEN(v.customer_id) > 20, 1, 0)),
        ('CUSTOMER_FIRST_NAME_MISSING', 'name_first',    b.name_first,    IIF(v.first_name IS NULL, 1, 0)),
        ('CUSTOMER_LAST_NAME_MISSING',  'name_last',     b.name_last,     IIF(v.last_name IS NULL, 1, 0)),
        ('CUSTOMER_EMAIL_INVALID',      'contact_email', b.contact_email, IIF(LEN(v.email) > 320, 1, 0)),
        ('CUSTOMER_PHONE_INVALID',      'contact_phone', b.contact_phone, IIF(LEN(v.phone) > 30, 1, 0)),
        ('CUSTOMER_STATE_INVALID',      'address_state', b.address_state,
            IIF(v.state IS NOT NULL AND v.state COLLATE Latin1_General_100_BIN2 NOT LIKE '[A-Z][A-Z]', 1, 0)),
        ('CUSTOMER_TIER_MISSING',       'loyalty_tier',  b.loyalty_tier,  IIF(tier_raw.value IS NULL, 1, 0)),
        ('CUSTOMER_TIER_UNKNOWN',       'loyalty_tier',  b.loyalty_tier,  IIF(tier_raw.value IS NOT NULL AND v.loyalty_tier IS NULL, 1, 0)),
        ('CUSTOMER_UPDATED_AT_MISSING', 'updated_at',    b.updated_at,    IIF(updated_raw.value IS NULL, 1, 0)),
        ('CUSTOMER_UPDATED_AT_INVALID', 'updated_at',    b.updated_at,
            IIF(updated_raw.value IS NOT NULL AND v.updated_at_source IS NULL, 1, 0))
    ) AS r (rule_code, column_name, bad_value, broken)
    WHERE v.file_id = @file_id AND r.broken = 1;
GO

-- An empty customer_id is a walk-in sale and is kept; a customer the CRM has not sent yet is kept too
-- (late-arriving customer, linked in gold once it arrives), so there is no customer orphan rule.
CREATE OR ALTER FUNCTION silver.fn_reject_pos_sales (@file_id int)
RETURNS TABLE
AS
RETURN
    SELECT v.file_id, v.source_row_num, r.rule_code, r.column_name, r.bad_value
    FROM silver.v_clean_pos_sales AS v
    JOIN bronze.pos_sales AS b ON b.file_id = v.file_id AND b.source_row_num = v.source_row_num
    CROSS APPLY silver.fn_clean_text(b.order_date)     AS date_raw
    CROSS APPLY silver.fn_clean_text(b.quantity)       AS qty_raw
    CROSS APPLY silver.fn_clean_text(b.unit_price)     AS price_raw
    CROSS APPLY silver.fn_clean_text(b.payment_method) AS payment_raw
    CROSS APPLY (SELECT CAST(IIF(LEN(v.store_code) <= 20, v.store_code, NULL) AS varchar(20))   AS store,
                        CAST(IIF(LEN(v.product_sku) <= 20, v.product_sku, NULL) AS varchar(20)) AS product) AS k
    OUTER APPLY (SELECT 1 AS found FROM silver.store AS s WHERE s.store_code = k.store)  AS store
    OUTER APPLY (SELECT 1 AS found FROM silver.product AS p WHERE p.sku = k.product)     AS product
    CROSS APPLY (VALUES
        ('SALES_ORDER_ID_MISSING',    'order_id',       b.order_id,       IIF(v.order_id IS NULL, 1, 0)),
        ('SALES_ORDER_ID_INVALID',    'order_id',       b.order_id,       IIF(LEN(v.order_id) > 20, 1, 0)),
        ('SALES_LINE_NUMBER_INVALID', 'line_number',    b.line_number,
            IIF(v.line_number IS NULL OR v.line_number <= 0, 1, 0)),
        ('SALES_DATE_MISSING',        'order_date',     b.order_date,     IIF(date_raw.value IS NULL, 1, 0)),
        ('SALES_DATE_INVALID',        'order_date',     b.order_date,     IIF(date_raw.value IS NOT NULL AND v.order_date IS NULL, 1, 0)),
        ('SALES_STORE_MISSING',       'store_code',     b.store_code,     IIF(v.store_code IS NULL, 1, 0)),
        ('SALES_STORE_ORPHAN',        'store_code',     b.store_code,     IIF(v.store_code IS NOT NULL AND store.found IS NULL, 1, 0)),
        ('SALES_CUSTOMER_INVALID',    'customer_id',    b.customer_id,    IIF(LEN(v.customer_id) > 20, 1, 0)),
        ('SALES_PRODUCT_MISSING',     'product_sku',    b.product_sku,    IIF(v.product_sku IS NULL, 1, 0)),
        ('SALES_PRODUCT_ORPHAN',      'product_sku',    b.product_sku,    IIF(v.product_sku IS NOT NULL AND product.found IS NULL, 1, 0)),
        ('SALES_QTY_MISSING',         'quantity',       b.quantity,       IIF(qty_raw.value IS NULL, 1, 0)),
        ('SALES_QTY_INVALID',         'quantity',       b.quantity,       IIF(qty_raw.value IS NOT NULL AND v.quantity IS NULL, 1, 0)),
        ('SALES_QTY_NOT_POSITIVE',    'quantity',       b.quantity,       IIF(v.quantity <= 0, 1, 0)),
        ('SALES_PRICE_MISSING',       'unit_price',     b.unit_price,     IIF(price_raw.value IS NULL, 1, 0)),
        ('SALES_PRICE_INVALID',       'unit_price',     b.unit_price,
            IIF(price_raw.value IS NOT NULL AND (v.unit_price IS NULL OR v.unit_price < 0 OR v.unit_price >= 100000000), 1, 0)),
        ('SALES_DISCOUNT_INVALID',    'discount_pct',   b.discount_pct,
            IIF(v.discount_pct IS NULL OR v.discount_pct < 0 OR v.discount_pct > 1, 1, 0)),
        ('SALES_PAYMENT_MISSING',     'payment_method', b.payment_method, IIF(payment_raw.value IS NULL, 1, 0)),
        ('SALES_PAYMENT_UNKNOWN',     'payment_method', b.payment_method, IIF(payment_raw.value IS NOT NULL AND v.payment_method IS NULL, 1, 0))
    ) AS r (rule_code, column_name, bad_value, broken)
    WHERE v.file_id = @file_id AND r.broken = 1;
GO

-- A return must point at a sale line silver has, and all returns of that line together may not be more than
-- was sold: the returns already in silver (other return ids) plus this file's returns of the same line up to
-- and including this row (in file order). A correction of a return (same return_id sent again) replaces the
-- old quantity, so it is not counted twice.
CREATE OR ALTER FUNCTION silver.fn_reject_returns (@file_id int)
RETURNS TABLE
AS
RETURN
    SELECT v.file_id, v.source_row_num, r.rule_code, r.column_name, r.bad_value
    FROM (
        SELECT c.*,
               SUM(IIF(c.quantity > 0, c.quantity, 0)) OVER (
                   PARTITION BY c.order_id, c.line_number ORDER BY c.source_row_num
                   ROWS UNBOUNDED PRECEDING) AS returned_in_file
        FROM silver.v_clean_returns AS c
        WHERE c.file_id = @file_id
    ) AS v
    JOIN bronze.returns AS b ON b.file_id = v.file_id AND b.source_row_num = v.source_row_num
    CROSS APPLY silver.fn_clean_text(b.return_date) AS date_raw
    CROSS APPLY silver.fn_clean_text(b.quantity)    AS qty_raw
    CROSS APPLY silver.fn_clean_text(b.reason)      AS reason_raw
    CROSS APPLY (SELECT CAST(IIF(LEN(v.order_id) <= 20, v.order_id, NULL) AS varchar(20))   AS order_id,
                        CAST(IIF(LEN(v.return_id) <= 20, v.return_id, NULL) AS varchar(20)) AS return_id) AS k
    OUTER APPLY (SELECT s.quantity AS sold
                 FROM silver.sales_line AS s
                 WHERE s.order_id = k.order_id AND s.line_number = v.line_number) AS sale
    OUTER APPLY (SELECT SUM(x.quantity) AS returned
                 FROM silver.return_line AS x
                 WHERE x.order_id = k.order_id AND x.line_number = v.line_number
                   AND x.return_id <> ISNULL(k.return_id, '')) AS earlier
    CROSS APPLY (VALUES
        ('RETURN_ID_MISSING',          'return_id',   b.return_id,   IIF(v.return_id IS NULL, 1, 0)),
        ('RETURN_ID_INVALID',          'return_id',   b.return_id,   IIF(LEN(v.return_id) > 20, 1, 0)),
        ('RETURN_ORDER_MISSING',       'order_id',    b.order_id,    IIF(v.order_id IS NULL, 1, 0)),
        ('RETURN_LINE_NUMBER_INVALID', 'line_number', b.line_number,
            IIF(v.line_number IS NULL OR v.line_number <= 0, 1, 0)),
        ('RETURN_ORDER_ORPHAN',        'order_id',    b.order_id,
            IIF(v.order_id IS NOT NULL AND v.line_number > 0 AND sale.sold IS NULL, 1, 0)),
        ('RETURN_DATE_MISSING',        'return_date', b.return_date, IIF(date_raw.value IS NULL, 1, 0)),
        ('RETURN_DATE_INVALID',        'return_date', b.return_date, IIF(date_raw.value IS NOT NULL AND v.return_date IS NULL, 1, 0)),
        ('RETURN_QTY_MISSING',         'quantity',    b.quantity,    IIF(qty_raw.value IS NULL, 1, 0)),
        ('RETURN_QTY_INVALID',         'quantity',    b.quantity,    IIF(qty_raw.value IS NOT NULL AND v.quantity IS NULL, 1, 0)),
        ('RETURN_QTY_NOT_POSITIVE',    'quantity',    b.quantity,    IIF(v.quantity <= 0, 1, 0)),
        ('RETURN_QTY_EXCEEDS_SOLD',    'quantity',    b.quantity,
            IIF(v.quantity > 0 AND ISNULL(earlier.returned, 0) + v.returned_in_file > sale.sold, 1, 0)),
        ('RETURN_REASON_UNKNOWN',      'reason',      b.reason,      IIF(reason_raw.value IS NOT NULL AND v.reason IS NULL, 1, 0))
    ) AS r (rule_code, column_name, bad_value, broken)
    WHERE r.broken = 1;
GO
