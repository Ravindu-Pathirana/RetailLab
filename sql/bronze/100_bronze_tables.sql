-- Bronze = exact copy of what arrived. Every source column is NVARCHAR so nothing is lost
-- to a bad value. Lineage columns tie each row to its file. See ADR 0001.
-- TODO(you): check max lengths after profiling; decide how to handle schema drift columns.

IF OBJECT_ID(N'bronze.store_master') IS NULL
CREATE TABLE bronze.store_master (
    file_load_id   int NOT NULL,
    source_row_num int NOT NULL,
    store_code     nvarchar(200) NULL,
    store_name     nvarchar(400) NULL,
    city           nvarchar(200) NULL,
    state          nvarchar(200) NULL,
    region         nvarchar(200) NULL,
    open_date      nvarchar(200) NULL,
    loaded_at      datetime2(3) NOT NULL CONSTRAINT DF_bronze_store_loaded DEFAULT SYSDATETIME(),
    CONSTRAINT PK_bronze_store_master PRIMARY KEY (file_load_id, source_row_num)
);
GO

IF OBJECT_ID(N'bronze.erp_product') IS NULL
CREATE TABLE bronze.erp_product (
    file_load_id   int NOT NULL,
    source_row_num int NOT NULL,
    sku            nvarchar(200) NULL,
    product_name   nvarchar(400) NULL,
    category_code  nvarchar(200) NULL,
    unit_cost      nvarchar(200) NULL,
    list_price     nvarchar(200) NULL,
    is_active      nvarchar(200) NULL,
    loaded_at      datetime2(3) NOT NULL CONSTRAINT DF_bronze_product_loaded DEFAULT SYSDATETIME(),
    CONSTRAINT PK_bronze_erp_product PRIMARY KEY (file_load_id, source_row_num)
);
GO

IF OBJECT_ID(N'bronze.erp_category') IS NULL
CREATE TABLE bronze.erp_category (
    file_load_id   int NOT NULL,
    source_row_num int NOT NULL,
    category_code  nvarchar(200) NULL,
    category_name  nvarchar(400) NULL,
    department     nvarchar(200) NULL,
    loaded_at      datetime2(3) NOT NULL CONSTRAINT DF_bronze_category_loaded DEFAULT SYSDATETIME(),
    CONSTRAINT PK_bronze_erp_category PRIMARY KEY (file_load_id, source_row_num)
);
GO

IF OBJECT_ID(N'bronze.crm_customer') IS NULL
CREATE TABLE bronze.crm_customer (
    file_load_id   int NOT NULL,
    source_row_num int NOT NULL,
    extract_type   nvarchar(50)  NULL,
    customer_id    nvarchar(200) NULL,
    first_name     nvarchar(200) NULL,
    last_name      nvarchar(200) NULL,
    email          nvarchar(400) NULL,
    phone          nvarchar(200) NULL,
    city           nvarchar(200) NULL,
    state          nvarchar(200) NULL,
    loyalty_tier   nvarchar(200) NULL,
    updated_at     nvarchar(200) NULL,
    raw_json       nvarchar(max) NULL,   -- optional: the original object, for drift/debugging
    loaded_at      datetime2(3) NOT NULL CONSTRAINT DF_bronze_customer_loaded DEFAULT SYSDATETIME(),
    CONSTRAINT PK_bronze_crm_customer PRIMARY KEY (file_load_id, source_row_num)
);
GO

IF OBJECT_ID(N'bronze.pos_sales') IS NULL
CREATE TABLE bronze.pos_sales (
    file_load_id   int NOT NULL,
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
    loaded_at      datetime2(3) NOT NULL CONSTRAINT DF_bronze_sales_loaded DEFAULT SYSDATETIME(),
    CONSTRAINT PK_bronze_pos_sales PRIMARY KEY (file_load_id, source_row_num)
);
GO

IF OBJECT_ID(N'bronze.returns') IS NULL
CREATE TABLE bronze.returns (
    file_load_id   int NOT NULL,
    source_row_num int NOT NULL,
    return_id      nvarchar(200) NULL,
    order_id       nvarchar(200) NULL,
    line_number    nvarchar(200) NULL,
    return_date    nvarchar(200) NULL,
    quantity       nvarchar(200) NULL,
    reason         nvarchar(400) NULL,
    loaded_at      datetime2(3) NOT NULL CONSTRAINT DF_bronze_returns_loaded DEFAULT SYSDATETIME(),
    CONSTRAINT PK_bronze_returns PRIMARY KEY (file_load_id, source_row_num)
);
GO
