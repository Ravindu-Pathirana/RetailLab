-- Cleaning rules (Task 17, ADR 0010): turn a bronze text value into its one standard form.
--
--   silver.fn_clean_text    trim spaces, tabs, line breaks and non-breaking spaces; '' -> NULL
--   silver.fn_clean_code    fn_clean_text + upper case        ' str001 ' -> 'STR001', 'ca' -> 'CA'
--   silver.fn_clean_amount  fn_clean_text, drop a leading '$' '$12.50' -> 12.50; 'abc', '1.234' -> NULL
--   silver.fn_parse_date    YYYY-MM-DD, DD/MM/YYYY, YYYYMMDD -> date; anything else -> NULL (Task 18)
--   silver.fn_parse_timestamp  YYYY-MM-DDTHH:MM:SS -> datetime2(0) (CRM updated_at, Task 18)
--   silver.standard_value   every accepted spelling of a coded value, after fn_clean_code, mapped to
--                           its one standard spelling: 'CARD' -> 'Card', 'Y' -> '1' (Is Active)
--   silver.v_clean_<bronze table>  every bronze row with the rules applied (one view per bronze table)
--
-- A value the rules cannot read becomes NULL here and is never guessed. Telling "missing" from "unreadable"
-- and writing the reject to audit.dq_error is Task 19/21's job: they compare the clean column with the
-- raw bronze column (same file_id + source_row_num).
--
-- The functions are INLINE TABLE-VALUED functions: one row, one column `value`, used with
-- CROSS APPLY silver.fn_clean_code(b.store_code) AS store_code  ->  store_code.value
-- SQL Server always expands an inline table-valued function into the calling query like a macro, so the
-- rule is written once and still costs no more than the bare expression. Measured on the 168,831-line
-- sales history (copy of the whole clean sales view): scalar functions 14.7 s (the optimizer stopped
-- inlining them once a query held a dozen nested calls), inline table-valued functions 4.6 s, the same
-- as writing every expression out by hand. Same result, checksum compared.

CREATE OR ALTER FUNCTION silver.fn_clean_text (@value nvarchar(400))
RETURNS TABLE
AS
RETURN
    -- TAB, LF, CR, space, non-breaking space
    SELECT NULLIF(TRIM(NCHAR(9) + NCHAR(10) + NCHAR(13) + NCHAR(32) + NCHAR(160) FROM @value), N'') AS value;
GO

CREATE OR ALTER FUNCTION silver.fn_clean_code (@value nvarchar(400))
RETURNS TABLE
AS
RETURN
    SELECT UPPER(t.value) AS value
    FROM silver.fn_clean_text(@value) AS t;
GO

-- A currency amount: '$' is allowed only as the first character. More than 2 decimals is not a valid
-- amount (no silent rounding of a price), so it becomes NULL like any other unreadable value.
-- The sign is kept: a negative amount is an impossible value that Task 19 rejects.
-- The decimals are checked on the text, so the value is converted to decimal once per row.
CREATE OR ALTER FUNCTION silver.fn_clean_amount (@value nvarchar(400))
RETURNS TABLE
AS
RETURN
    SELECT CASE WHEN a.amount_text NOT LIKE N'%.[0-9][0-9][0-9]%'
                THEN TRY_CONVERT(decimal(12,2), a.amount_text) END AS value
    FROM silver.fn_clean_text(@value) AS t
    CROSS APPLY (SELECT CASE WHEN LEFT(t.value, 1) = N'$' THEN LTRIM(SUBSTRING(t.value, 2, 400))
                             ELSE t.value END AS amount_text) AS a;
GO

-- Date parser (Task 18, ADR 0011). Exactly three formats are valid (brief, metric definitions):
--   YYYY-MM-DD   2026-11-03
--   DD/MM/YYYY   03/11/2026 = 3 November (day first, always: also when the day is 12 or less)
--   YYYYMMDD     20261103
-- Anything else is NULL, so the row can be rejected: N/A, yesterday, empty, 12-03-26 (2-digit year, order
-- unknown), 3/11/2026 (one digit), 2026/11/03, and impossible dates such as 2026-02-30 or 31/31/2026.
-- How: the shape is checked first with LIKE (binary collation, so [0-9] means the ASCII digits only),
-- then TRY_CONVERT with an explicit style turns it into a date or NULL for an impossible day:
-- 23 = yyyy-mm-dd, 103 = dd/mm/yyyy, 112 = yyyymmdd. With a style the result does not depend on the
-- session's SET DATEFORMAT or SET LANGUAGE, so the Agent job and a laptop session read dates the same way.
CREATE OR ALTER FUNCTION silver.fn_parse_date (@value nvarchar(400))
RETURNS TABLE
AS
RETURN
    SELECT CASE
               WHEN d.text LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(date, d.text, 23)
               WHEN d.text LIKE '[0-9][0-9]/[0-9][0-9]/[0-9][0-9][0-9][0-9]' THEN TRY_CONVERT(date, d.text, 103)
               WHEN d.text LIKE '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'   THEN TRY_CONVERT(date, d.text, 112)
           END AS value
    FROM silver.fn_clean_text(@value) AS t
    CROSS APPLY (SELECT t.value COLLATE Latin1_General_100_BIN2 AS text) AS d;
GO

-- The CRM's updated_at timestamp: one format only, ISO 8601 to the second (2026-11-28T16:07:55).
-- Style 126 = yyyy-mm-ddThh:mi:ss. Anything else, or an impossible time, is NULL.
CREATE OR ALTER FUNCTION silver.fn_parse_timestamp (@value nvarchar(400))
RETURNS TABLE
AS
RETURN
    SELECT CASE
               WHEN d.text LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]'
               THEN TRY_CONVERT(datetime2(0), d.text, 126)
           END AS value
    FROM silver.fn_clean_text(@value) AS t
    CROSS APPLY (SELECT t.value COLLATE Latin1_General_100_BIN2 AS text) AS d;
GO

-- One row per accepted spelling. source_value is the spelling after fn_clean_code (trimmed, upper case),
-- so 'card', ' Card ' and 'CARD' all need just the one row 'CARD'. A new spelling = a new row here.
-- standard_value must be allowed by the matching CHECK in 200_silver_tables.sql
-- (tests/unit/test_cleaning_rules.py keeps the two in step).
IF OBJECT_ID(N'silver.standard_value') IS NULL
CREATE TABLE silver.standard_value (
    domain         varchar(30)   NOT NULL,
    source_value   nvarchar(100) NOT NULL,
    standard_value varchar(30)   NOT NULL,
    CONSTRAINT PK_silver_standard_value PRIMARY KEY (domain, source_value),
    CONSTRAINT CK_silver_standard_value_source
        CHECK (source_value COLLATE Latin1_General_100_BIN2 = UPPER(TRIM(source_value)))
);
GO

-- The script is the single source of truth: rows not listed here are removed on the next build.
MERGE silver.standard_value AS target
USING (VALUES
    ('PAYMENT_METHOD', N'CARD',             'Card'),
    ('PAYMENT_METHOD', N'CASH',             'Cash'),
    ('PAYMENT_METHOD', N'MOBILE WALLET',    'Mobile Wallet'),
    ('PAYMENT_METHOD', N'GIFT CARD',        'Gift Card'),
    ('LOYALTY_TIER',   N'BRONZE',           'Bronze'),
    ('LOYALTY_TIER',   N'SILVER',           'Silver'),
    ('LOYALTY_TIER',   N'GOLD',             'Gold'),
    ('LOYALTY_TIER',   N'PLATINUM',         'Platinum'),
    ('REGION',         N'NORTH',            'North'),
    ('REGION',         N'SOUTH',            'South'),
    ('REGION',         N'EAST',             'East'),
    ('REGION',         N'WEST',             'West'),
    ('RETURN_REASON',  N'DAMAGED',          'Damaged'),
    ('RETURN_REASON',  N'EXPIRED',          'Expired'),
    ('RETURN_REASON',  N'WRONG ITEM',       'Wrong item'),
    ('RETURN_REASON',  N'CHANGED MIND',     'Changed mind'),
    ('RETURN_REASON',  N'NOT AS DESCRIBED', 'Not as described'),
    ('IS_ACTIVE',      N'TRUE',             '1'),
    ('IS_ACTIVE',      N'YES',              '1'),
    ('IS_ACTIVE',      N'Y',                '1'),
    ('IS_ACTIVE',      N'1',                '1'),
    ('IS_ACTIVE',      N'FALSE',            '0'),
    ('IS_ACTIVE',      N'NO',               '0'),
    ('IS_ACTIVE',      N'N',                '0'),
    ('IS_ACTIVE',      N'0',                '0')
) AS source (domain, source_value, standard_value)
ON target.domain = source.domain AND target.source_value = source.source_value
WHEN MATCHED AND target.standard_value COLLATE Latin1_General_100_BIN2 <> source.standard_value
    THEN UPDATE SET standard_value = source.standard_value
WHEN NOT MATCHED BY TARGET
    THEN INSERT (domain, source_value, standard_value)
         VALUES (source.domain, source.source_value, source.standard_value)
WHEN NOT MATCHED BY SOURCE
    THEN DELETE;
GO

-- ---------------------------------------------------------------------------------------------------
-- Clean views: one row per bronze row, same file_id + source_row_num, so a load procedure can read the
-- clean value and, when it is NULL, the raw value from bronze for audit.dq_error. landing_date comes
-- from audit.file_log ("latest landing date wins", Task 22). One CROSS APPLY per cleaned column.
-- ---------------------------------------------------------------------------------------------------

CREATE OR ALTER VIEW silver.v_clean_store_master
AS
SELECT b.file_id, b.source_row_num, b.run_id, f.landing_date,
       store_code.value      AS store_code,
       store_name.value      AS store_name,
       city.value            AS city,
       state.value           AS state,
       region.standard_value AS region,
       open_date.value       AS open_date
FROM bronze.store_master AS b
JOIN audit.file_log AS f ON f.file_id = b.file_id
CROSS APPLY silver.fn_clean_code(b.store_code) AS store_code
CROSS APPLY silver.fn_clean_text(b.store_name) AS store_name
CROSS APPLY silver.fn_clean_text(b.city)       AS city
CROSS APPLY silver.fn_clean_code(b.state)      AS state
CROSS APPLY silver.fn_clean_code(b.region)     AS region_code
CROSS APPLY silver.fn_parse_date(b.open_date)  AS open_date
LEFT JOIN silver.standard_value AS region
    ON region.domain = 'REGION' AND region.source_value = region_code.value;
GO

CREATE OR ALTER VIEW silver.v_clean_erp_category
AS
SELECT b.file_id, b.source_row_num, b.run_id, f.landing_date,
       category_code.value AS category_code,
       category_name.value AS category_name,
       department.value    AS department
FROM bronze.erp_category AS b
JOIN audit.file_log AS f ON f.file_id = b.file_id
CROSS APPLY silver.fn_clean_code(b.category_code) AS category_code
CROSS APPLY silver.fn_clean_text(b.category_name) AS category_name
CROSS APPLY silver.fn_clean_text(b.department)    AS department;
GO

CREATE OR ALTER VIEW silver.v_clean_erp_product
AS
SELECT b.file_id, b.source_row_num, b.run_id, f.landing_date,
       sku.value                          AS sku,
       product_name.value                 AS product_name,
       category_code.value                AS category_code,
       unit_cost.value                    AS unit_cost,
       list_price.value                   AS list_price,
       CAST(active.standard_value AS bit) AS is_active
FROM bronze.erp_product AS b
JOIN audit.file_log AS f ON f.file_id = b.file_id
CROSS APPLY silver.fn_clean_code(b.sku)           AS sku
CROSS APPLY silver.fn_clean_text(b.product_name)  AS product_name
CROSS APPLY silver.fn_clean_code(b.category_code) AS category_code
CROSS APPLY silver.fn_clean_amount(b.unit_cost)   AS unit_cost
CROSS APPLY silver.fn_clean_amount(b.list_price)  AS list_price
CROSS APPLY silver.fn_clean_code(b.is_active)     AS active_code
LEFT JOIN silver.standard_value AS active
    ON active.domain = 'IS_ACTIVE' AND active.source_value = active_code.value;
GO

-- Email in lower case: 158 customers arrive in upper case, and an e-mail address is used case-insensitively.
CREATE OR ALTER VIEW silver.v_clean_crm_customer
AS
SELECT b.file_id, b.source_row_num, b.run_id, f.landing_date,
       customer_id.value   AS customer_id,
       first_name.value    AS first_name,
       last_name.value     AS last_name,
       LOWER(email.value)  AS email,
       phone.value         AS phone,
       city.value          AS city,
       state.value         AS state,
       tier.standard_value AS loyalty_tier,
       updated_at.value    AS updated_at_source
FROM bronze.crm_customer AS b
JOIN audit.file_log AS f ON f.file_id = b.file_id
CROSS APPLY silver.fn_clean_code(b.customer_id)   AS customer_id
CROSS APPLY silver.fn_clean_text(b.name_first)    AS first_name
CROSS APPLY silver.fn_clean_text(b.name_last)     AS last_name
CROSS APPLY silver.fn_clean_text(b.contact_email) AS email
CROSS APPLY silver.fn_clean_text(b.contact_phone) AS phone
CROSS APPLY silver.fn_clean_text(b.address_city)  AS city
CROSS APPLY silver.fn_clean_code(b.address_state) AS state
CROSS APPLY silver.fn_clean_code(b.loyalty_tier)  AS tier_code
CROSS APPLY silver.fn_parse_timestamp(b.updated_at) AS updated_at
LEFT JOIN silver.standard_value AS tier
    ON tier.domain = 'LOYALTY_TIER' AND tier.source_value = tier_code.value;
GO

-- An empty discount_pct means "no discount" (about 25% of sales lines): it becomes 0, not NULL.
-- A discount that is given but unreadable stays NULL and is rejected later.
CREATE OR ALTER VIEW silver.v_clean_pos_sales
AS
SELECT b.file_id, b.source_row_num, b.run_id, f.landing_date,
       order_id.value                              AS order_id,
       TRY_CONVERT(smallint, line_number.value)    AS line_number,
       order_date.value                            AS order_date,
       store_code.value                            AS store_code,
       customer_id.value                           AS customer_id,      -- NULL = walk-in
       product_sku.value                           AS product_sku,
       TRY_CONVERT(int, quantity.value)            AS quantity,
       unit_price.value                            AS unit_price,
       CASE WHEN discount.value IS NULL THEN CAST(0 AS decimal(5,4))
            ELSE TRY_CONVERT(decimal(5,4), discount.value) END AS discount_pct,
       payment.standard_value                      AS payment_method
FROM bronze.pos_sales AS b
JOIN audit.file_log AS f ON f.file_id = b.file_id
CROSS APPLY silver.fn_clean_code(b.order_id)       AS order_id
CROSS APPLY silver.fn_clean_text(b.line_number)    AS line_number
CROSS APPLY silver.fn_parse_date(b.order_date)     AS order_date
CROSS APPLY silver.fn_clean_code(b.store_code)     AS store_code
CROSS APPLY silver.fn_clean_code(b.customer_id)    AS customer_id
CROSS APPLY silver.fn_clean_code(b.product_sku)    AS product_sku
CROSS APPLY silver.fn_clean_text(b.quantity)       AS quantity
CROSS APPLY silver.fn_clean_amount(b.unit_price)   AS unit_price
CROSS APPLY silver.fn_clean_text(b.discount_pct)   AS discount
CROSS APPLY silver.fn_clean_code(b.payment_method) AS payment_code
LEFT JOIN silver.standard_value AS payment
    ON payment.domain = 'PAYMENT_METHOD' AND payment.source_value = payment_code.value;
GO

CREATE OR ALTER VIEW silver.v_clean_returns
AS
SELECT b.file_id, b.source_row_num, b.run_id, f.landing_date,
       return_id.value                          AS return_id,
       order_id.value                           AS order_id,
       TRY_CONVERT(smallint, line_number.value) AS line_number,
       return_date.value                        AS return_date,
       TRY_CONVERT(int, quantity.value)         AS quantity,
       reason.standard_value                    AS reason
FROM bronze.returns AS b
JOIN audit.file_log AS f ON f.file_id = b.file_id
CROSS APPLY silver.fn_clean_code(b.return_id)   AS return_id
CROSS APPLY silver.fn_clean_code(b.order_id)    AS order_id
CROSS APPLY silver.fn_clean_text(b.line_number) AS line_number
CROSS APPLY silver.fn_parse_date(b.return_date) AS return_date
CROSS APPLY silver.fn_clean_text(b.quantity)    AS quantity
CROSS APPLY silver.fn_clean_code(b.reason)      AS reason_code
LEFT JOIN silver.standard_value AS reason
    ON reason.domain = 'RETURN_REASON' AND reason.source_value = reason_code.value;
GO
