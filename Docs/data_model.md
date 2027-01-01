# Data model

The tables of `RetailDW` and how they connect. Every column of the gold tables is explained in the
[data dictionary](data_dictionary.md); how the data gets here is in [architecture.md](architecture.md).

How to read the lines: `||` is exactly one, `o{` is zero or more, `o|` is zero or one. **PK** is the primary key, **FK** a
foreign key, **UK** a unique business key (two in one table: together). A full line is a foreign key in the database, a dashed line is checked by a rule.

## Gold: the star schema

Two facts share four dimensions. This is what the report reads, through the views `gold.vw_*`.

```mermaid
erDiagram
    dim_date ||--o{ fact_sales : "order date"
    dim_store ||--o{ fact_sales : "sold in"
    dim_product ||--o{ fact_sales : "version on the order date"
    dim_customer ||--o{ fact_sales : "version on the order date"
    fact_sales ||--o{ fact_returns : "returned by"
    dim_date ||--o{ fact_returns : "return date"
    dim_store ||--o{ fact_returns : "sold in"
    dim_product ||--o{ fact_returns : "as on the sale"
    dim_customer ||--o{ fact_returns : "as on the sale"

    fact_sales {
        varchar order_id PK
        smallint line_number PK
        int date_key FK
        int store_key FK
        int product_key FK
        int customer_key FK "-1 for a walk-in sale"
        bit is_walk_in
        varchar payment_method
        int quantity
        decimal unit_price
        decimal discount_pct
        decimal gross_sales
        decimal discount_amount
        decimal net_sales "rounded to the cent per line"
        decimal unit_cost
        decimal cost_of_sales
        decimal gross_margin
        bit is_below_cost
    }
    fact_returns {
        varchar return_id PK
        varchar order_id FK
        smallint line_number FK
        int date_key FK "return date"
        int store_key FK
        int product_key FK
        int customer_key FK
        bit is_walk_in
        varchar reason
        int quantity
        decimal returned_value "share of the line's net sales"
    }
    dim_date {
        int date_key PK "yyyymmdd"
        date calendar_date UK
        smallint year
        tinyint quarter
        tinyint month
        int year_month
        tinyint iso_week
        varchar day_name
        date same_weekday_last_year
    }
    dim_store {
        int store_key PK
        varchar store_code UK
        nvarchar store_name
        nvarchar city
        char state
        varchar region "filter of the region roles"
        date open_date
    }
    dim_product {
        int product_key PK
        varchar sku UK
        int version_number UK "1, 2, 3 ..."
        nvarchar product_name
        varchar category_code
        nvarchar category_name
        nvarchar department
        decimal unit_cost
        decimal list_price
        bit is_active
        date valid_from "first day of this version"
        date valid_to "9999-12-31 while current"
        bit is_current
    }
    dim_customer {
        int customer_key PK
        varchar customer_id UK
        int version_number UK "1, 2, 3 ..."
        nvarchar first_name
        nvarchar last_name
        nvarchar city
        char state
        varchar loyalty_tier "tier in this version"
        bit is_inferred "1 = not sent by the CRM yet"
        date valid_from "first day of this version"
        date valid_to "9999-12-31 while current"
        bit is_current
        datetime2 source_updated_at
    }
```

Left out of the picture: the technical columns of each table (landing date, row hashes, run ids, times) and the other
columns of `dim_date`. The run ids point to `audit.etl_run`.

| Table | One row is | Rows with the provided data |
| --- | --- | ---: |
| `fact_sales` | one order line | 166,865 |
| `fact_returns` | one return line | 3,277 |
| `dim_date` | one day, 2023 to 2027 (more in a database built later) | 1,826 |
| `dim_store` | one store | 13 |
| `dim_product` | one version of a product | 161 |
| `dim_customer` | one version of a customer, plus the walk-in customer | 2,755 |

### What to know before you query it

- **A return belongs to one sale line.** It copies the store, product and customer keys of that sale. Its date is the
  return date ([ADR 0024](adr/0024-returns-fact.md)).
- **Products and customers have versions.** A sale points to the version valid on its order date. Stores have one row, which
  is overwritten ([ADR 0004](adr/0004-scd-type-2-for-product-and-customer.md)).
- **Count customers by `customer_id`**, not by `customer_key`: one customer can have several keys.
- **Walk-in sales** point to customer key -1, so no sale has an empty key ([ADR 0025](adr/0025-walk-in-member.md)).
- **A customer the CRM has not sent yet** gets a placeholder row (`is_inferred` = 1). It is filled in later and keeps its
  key ([ADR 0022](adr/0022-customer-dimension-scd2-inferred-members.md)).

### Example: a product that moved category

On 29 November 2026, product SKU-10020 moved from Snacks (SNK) to Bakery (BAK). Old sales stay under Snacks:

| `sku` | `version_number` | `category_code` | `valid_from` | `valid_to` | Sale lines | Net sales |
| --- | ---: | --- | --- | --- | ---: | ---: |
| SKU-10020 | 1 | SNK | 1900-01-01 | 2026-11-28 | 1,163 | 13,136.05 |
| SKU-10020 | 2 | BAK | 2026-11-29 | 9999-12-31 | 6 | 44.98 |

Version 1 starts in 1900 because history starts at Day 0: older sales use the first version we know
([ADR 0021](adr/0021-product-dimension-scd2.md)).

## Silver: the clean data

One row per business key, and only the latest values. There are no foreign keys between these tables (dashed lines). A row
that points to something unknown is rejected by a rule and kept in `audit.dq_error`, so it cannot stop the load
([ADR 0009](adr/0009-silver-table-design.md)).

```mermaid
erDiagram
    category ||..o{ product : "groups"
    store ||..o{ sales_line : "sells"
    product ||..o{ sales_line : "is sold in"
    customer |o..o{ sales_line : "buys (empty = walk-in)"
    sales_line ||..o{ return_line : "is returned in"

    category {
        varchar category_code PK
        nvarchar category_name
        nvarchar department
    }
    product {
        varchar sku PK
        nvarchar product_name
        varchar category_code
        decimal unit_cost
        decimal list_price
        bit is_active
    }
    store {
        varchar store_code PK
        nvarchar store_name
        nvarchar city
        char state
        varchar region
        date open_date
    }
    customer {
        varchar customer_id PK
        nvarchar first_name
        nvarchar last_name
        nvarchar email
        varchar phone
        nvarchar city
        char state
        varchar loyalty_tier
        datetime2 updated_at_source
    }
    sales_line {
        varchar order_id PK
        smallint line_number PK
        date order_date
        varchar store_code
        varchar customer_id
        varchar product_sku
        int quantity
        decimal unit_price
        decimal discount_pct
        varchar payment_method
        decimal net_sales
    }
    return_line {
        varchar return_id PK
        varchar order_id
        smallint line_number
        date return_date
        int quantity
        varchar reason
    }
```

Every silver table also has the file, the row number in that file and the run it came from.

Bronze is not drawn. It has one table for each table in a source file, with the columns as delivered
([ADR 0005](adr/0005-bronze-table-design.md)).

## Audit: what happened

Everything starts from a run. Only the keys and the most useful columns are shown.

### What a run reads and finds

```mermaid
erDiagram
    etl_run ||--o{ file_log : "reads"
    file_log |o--o{ file_log : "is repeated by"
    etl_run ||--o{ step_log : "has steps"
    file_log |o--o{ step_log : "is handled by"
    etl_run ||--o{ dq_error : "finds"
    file_log ||--o{ dq_error : "contains"
    dq_rule ||--o{ dq_error : "is broken in"
    etl_run ||--o{ silver_load : "counts"
    file_log ||--o{ silver_load : "is loaded in"

    etl_run {
        int run_id PK
        date as_of_date
        varchar run_type
        varchar status
        datetime2 started_at
        datetime2 finished_at
        nvarchar message
    }
    file_log {
        int file_id PK
        int run_id FK
        varchar source_name
        nvarchar file_name
        date landing_date
        char file_hash
        varchar status
        int rows_read
        nvarchar reject_reason
        nvarchar schema_drift
        int duplicate_of_file_id FK
    }
    step_log {
        int step_id PK
        int run_id FK
        int file_id FK
        varchar step_name
        varchar status
        int rows_affected
        nvarchar error_message
    }
    dq_rule {
        varchar rule_code PK
        varchar source_name
        varchar severity
        nvarchar description
    }
    dq_error {
        bigint dq_error_id PK
        int run_id FK
        int file_id FK
        varchar rule_code FK
        varchar table_name
        int source_row_num
        varchar column_name
        nvarchar bad_value
    }
    silver_load {
        int run_id PK, FK
        int file_id PK, FK
        varchar table_name PK
        int rows_received
        int rows_rejected
        int rows_duplicate
        int rows_inserted
        int rows_updated
    }
```

### What a run concludes

```mermaid
erDiagram
    etl_run ||--o{ reconciliation : "is reconciled in"
    etl_run ||--o{ dq_score : "is scored in"
    etl_run ||--o{ gold_reconciliation : "is checked in"
    etl_run ||--o{ watermark : "last read by"
    etl_run ||--o{ alert_log : "sends"

    etl_run {
        int run_id PK
        date as_of_date
        varchar status
    }
    reconciliation {
        int run_id PK, FK
        varchar source_name PK
        int rows_received
        int rows_waiting
        bit is_balanced
    }
    dq_score {
        int run_id PK, FK
        varchar source_name PK
        decimal score
        decimal threshold
    }
    gold_reconciliation {
        int run_id PK, FK
        varchar check_name PK
        decimal silver_value
        decimal gold_value
        bit is_balanced
    }
    watermark {
        varchar process_name PK
        int last_run_id FK
        date last_landing_date
    }
    alert_log {
        int alert_id PK
        int run_id FK
        varchar alert_type
        nvarchar subject
        varchar status
    }
```

`etl_run` and `file_log` are also what every bronze and silver row points to, so each number can be traced back to its file.

### Which files should come

This table stands alone. It is the calendar of files, copied from the contracts by every run
([ADR 0037](adr/0037-expected-file-calendar.md)).

```mermaid
erDiagram
    expected_file {
        varchar source_name PK
        varchar arrival
        varchar weekdays
        int due_minutes
    }
```
