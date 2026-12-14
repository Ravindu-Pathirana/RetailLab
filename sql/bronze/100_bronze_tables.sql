-- Bronze = exact copy of what arrived (Task 6, ADR 0001 and 0005). Nothing is lost to a bad value:
--   * one table per table/sheet in a contract (config/contracts/*.yaml, key bronze_tables);
--   * every source column is NVARCHAR, exactly as delivered (empty string stays empty, nothing is trimmed);
--   * column name = source column name in snake_case; nested JSON is flattened with "_"
--     (name.first -> name_first), see contracts.bronze_column();
--   * lineage on every row: run_id, file_id (audit.file_log) and source_row_num
--     (1 = first data row of that table/sheet in the file, header not counted);
--   * extra_columns: columns not in the contract (schema drift), as a JSON object {"column": "value"};
--     NULL when the file had none. The drift itself is logged in audit.file_log.schema_drift.
-- Widths: the longest value in the provided data is 39 characters (a product name), so 200/400 leave
-- ample headroom without inflating memory grants on 0.5M-row queries. A longer value makes the insert
-- fail; the loader (Task 11) must then roll back the whole file and mark it FAILED with the reason.

IF OBJECT_ID(N'bronze.store_master') IS NULL
CREATE TABLE bronze.store_master (
    run_id         int NOT NULL CONSTRAINT FK_bronze_store_master_run REFERENCES audit.etl_run (run_id),
    file_id        int NOT NULL CONSTRAINT FK_bronze_store_master_file REFERENCES audit.file_log (file_id),
    source_row_num int NOT NULL,
    store_code     nvarchar(200) NULL,
    store_name     nvarchar(400) NULL,
    city           nvarchar(200) NULL,
    state          nvarchar(200) NULL,
    region         nvarchar(200) NULL,
    open_date      nvarchar(200) NULL,
    extra_columns  nvarchar(max) NULL,
    loaded_at      datetime2(3) NOT NULL CONSTRAINT DF_bronze_store_master_loaded DEFAULT SYSDATETIME(),
    CONSTRAINT PK_bronze_store_master PRIMARY KEY (file_id, source_row_num)
);
GO

IF OBJECT_ID(N'bronze.erp_product') IS NULL
CREATE TABLE bronze.erp_product (
    run_id         int NOT NULL CONSTRAINT FK_bronze_erp_product_run REFERENCES audit.etl_run (run_id),
    file_id        int NOT NULL CONSTRAINT FK_bronze_erp_product_file REFERENCES audit.file_log (file_id),
    source_row_num int NOT NULL,
    sku            nvarchar(200) NULL,
    product_name   nvarchar(400) NULL,
    category_code  nvarchar(200) NULL,
    unit_cost      nvarchar(200) NULL,
    list_price     nvarchar(200) NULL,
    is_active      nvarchar(200) NULL,
    extra_columns  nvarchar(max) NULL,
    loaded_at      datetime2(3) NOT NULL CONSTRAINT DF_bronze_erp_product_loaded DEFAULT SYSDATETIME(),
    CONSTRAINT PK_bronze_erp_product PRIMARY KEY (file_id, source_row_num)
);
GO

IF OBJECT_ID(N'bronze.erp_category') IS NULL
CREATE TABLE bronze.erp_category (
    run_id         int NOT NULL CONSTRAINT FK_bronze_erp_category_run REFERENCES audit.etl_run (run_id),
    file_id        int NOT NULL CONSTRAINT FK_bronze_erp_category_file REFERENCES audit.file_log (file_id),
    source_row_num int NOT NULL,
    category_code  nvarchar(200) NULL,
    category_name  nvarchar(400) NULL,
    department     nvarchar(200) NULL,
    extra_columns  nvarchar(max) NULL,
    loaded_at      datetime2(3) NOT NULL CONSTRAINT DF_bronze_erp_category_loaded DEFAULT SYSDATETIME(),
    CONSTRAINT PK_bronze_erp_category PRIMARY KEY (file_id, source_row_num)
);
GO

-- The CRM file header: one row per file (FULL on Day 0, then DELTA). record_count is what the
-- sender says the file holds; reconciliation compares it with the rows in bronze.crm_customer.
IF OBJECT_ID(N'bronze.crm_extract') IS NULL
CREATE TABLE bronze.crm_extract (
    run_id         int NOT NULL CONSTRAINT FK_bronze_crm_extract_run REFERENCES audit.etl_run (run_id),
    file_id        int NOT NULL CONSTRAINT FK_bronze_crm_extract_file REFERENCES audit.file_log (file_id),
    source_row_num int NOT NULL,                      -- always 1
    extract_type   nvarchar(200) NULL,
    extract_date   nvarchar(200) NULL,
    record_count   nvarchar(200) NULL,
    extra_columns  nvarchar(max) NULL,
    loaded_at      datetime2(3) NOT NULL CONSTRAINT DF_bronze_crm_extract_loaded DEFAULT SYSDATETIME(),
    CONSTRAINT PK_bronze_crm_extract PRIMARY KEY (file_id, source_row_num)
);
GO

IF OBJECT_ID(N'bronze.crm_customer') IS NULL
CREATE TABLE bronze.crm_customer (
    run_id         int NOT NULL CONSTRAINT FK_bronze_crm_customer_run REFERENCES audit.etl_run (run_id),
    file_id        int NOT NULL CONSTRAINT FK_bronze_crm_customer_file REFERENCES audit.file_log (file_id),
    source_row_num int NOT NULL,                      -- position in customers[], from 1
    customer_id    nvarchar(200) NULL,
    name_first     nvarchar(200) NULL,
    name_last      nvarchar(200) NULL,
    contact_email  nvarchar(400) NULL,
    contact_phone  nvarchar(200) NULL,
    address_city   nvarchar(200) NULL,
    address_state  nvarchar(200) NULL,
    loyalty_tier   nvarchar(200) NULL,
    updated_at     nvarchar(200) NULL,
    extra_columns  nvarchar(max) NULL,
    loaded_at      datetime2(3) NOT NULL CONSTRAINT DF_bronze_crm_customer_loaded DEFAULT SYSDATETIME(),
    CONSTRAINT PK_bronze_crm_customer PRIMARY KEY (file_id, source_row_num)
);
GO

IF OBJECT_ID(N'bronze.pos_sales') IS NULL
CREATE TABLE bronze.pos_sales (
    run_id         int NOT NULL CONSTRAINT FK_bronze_pos_sales_run REFERENCES audit.etl_run (run_id),
    file_id        int NOT NULL CONSTRAINT FK_bronze_pos_sales_file REFERENCES audit.file_log (file_id),
    source_row_num int NOT NULL,
    order_id       nvarchar(200) NULL,
    line_number    nvarchar(200) NULL,
    order_date     nvarchar(200) NULL,
    store_code     nvarchar(200) NULL,
    customer_id    nvarchar(200) NULL,
    product_sku    nvarchar(200) NULL,
    quantity       nvarchar(200) NULL,
    unit_price     nvarchar(200) NULL,
    discount_pct   nvarchar(200) NULL,
    payment_method nvarchar(200) NULL,
    extra_columns  nvarchar(max) NULL,
    loaded_at      datetime2(3) NOT NULL CONSTRAINT DF_bronze_pos_sales_loaded DEFAULT SYSDATETIME(),
    CONSTRAINT PK_bronze_pos_sales PRIMARY KEY (file_id, source_row_num)
);
GO

IF OBJECT_ID(N'bronze.returns') IS NULL
CREATE TABLE bronze.returns (
    run_id         int NOT NULL CONSTRAINT FK_bronze_returns_run REFERENCES audit.etl_run (run_id),
    file_id        int NOT NULL CONSTRAINT FK_bronze_returns_file REFERENCES audit.file_log (file_id),
    source_row_num int NOT NULL,                      -- position in the JSON array, from 1
    return_id      nvarchar(200) NULL,
    order_id       nvarchar(200) NULL,
    line_number    nvarchar(200) NULL,
    return_date    nvarchar(200) NULL,
    quantity       nvarchar(200) NULL,
    reason         nvarchar(400) NULL,
    extra_columns  nvarchar(max) NULL,
    loaded_at      datetime2(3) NOT NULL CONSTRAINT DF_bronze_returns_loaded DEFAULT SYSDATETIME(),
    CONSTRAINT PK_bronze_returns PRIMARY KEY (file_id, source_row_num)
);
GO
