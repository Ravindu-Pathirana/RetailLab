# Data dictionary

Every table of the warehouse `RetailDW`: what one row is (the grain), its key, and what each column means.

| Part | What it is for | Tables |
| --- | --- | --- |
| [Gold](#gold-the-star-schema) | The star schema for reporting | `dim_date`, `dim_store`, `dim_product`, `dim_customer`, `fact_sales`, `fact_returns` |
| [Reporting views](#reporting-views-power-bi) | What Power BI reads | `gold.vw_*` |
| [Silver](#silver-the-cleaned-data) | The cleaned data, current state | `store`, `category`, `product`, `customer`, `sales_line`, `return_line`, `standard_value` |
| [Bronze](#bronze-the-files-as-they-arrived) | The files exactly as they arrived | `store_master`, `erp_product`, `erp_category`, `crm_extract`, `crm_customer`, `pos_sales`, `returns` |
| [Audit](#audit-what-happened-in-every-run) | Runs, files, rejected rows, checks, alerts | `etl_run`, `file_log`, `step_log`, `dq_rule`, `dq_error`, `dq_score`, `silver_load`, `reconciliation`, `gold_reconciliation`, `watermark`, `alert_log`, `expected_file` |

How to read it:

- **Type** is the SQL Server type. "computed" means that SQL Server works the value out from other columns.
- **Empty?** says if the column can be empty (NULL).
- **Example** is a real value from the provided data. Run numbers, file numbers, surrogate keys and times are different
  in another database. Long texts and hashes are cut with `...`.
- How the tables connect is drawn in [data_model.md](data_model.md).

`tests/unit/test_data_dictionary.py` compares this page with the `CREATE TABLE` scripts on every push, and
`tests/e2e/test_data_dictionary.py` with a real database. A new table or column without a line here fails the test.

# Gold: the star schema

Power BI reads these tables through the views in the next part, never directly.

## gold.dim_date

The calendar. Built by `sql/gold/300_dim_date.sql` (Task 26, ADR 0019).

- **Grain:** one row per calendar day.
- **Key:** `date_key` = the date as `yyyymmdd` (an int, e.g. `20261127`). `calendar_date` is unique too.
- **Range:** whole calendar years, from 1 January of the year of the oldest sale or return to 31 December of
  the year after the latest one (or after the as-of date). With the provided data: 2023-01-01 to
  2027-12-31, 1,826 days. No gaps, so Power BI can mark it as the date table.
- **Load:** `gold.usp_load_dim_date [@as_of_date]` adds missing days; it never deletes or changes a day.
- Names are English, whatever the server's language. Weeks are ISO 8601 (Monday is day 1).

| Column | Type | Empty? | Meaning | Example (2026-11-27) |
| --- | --- | --- | --- | --- |
| `date_key` | int | no | The day as yyyymmdd. Fact tables store this. | 20261127 |
| `calendar_date` | date | no | The day. Mark this column as the date in Power BI. | 2026-11-27 |
| `year` | smallint | no | Calendar year. | 2026 |
| `quarter` | tinyint | no | Quarter, 1-4. | 4 |
| `quarter_name` | char(2) | no | Quarter label. | Q4 |
| `year_quarter` | char(7) | no | Year and quarter label. | 2026 Q4 |
| `month` | tinyint | no | Month, 1-12. | 11 |
| `month_name` | varchar(9) | no | Month name. Sort by `month`. | November |
| `month_short` | char(3) | no | Short month name. Sort by `month`. | Nov |
| `year_month` | int | no | Year and month as yyyymm. | 202611 |
| `year_month_name` | char(8) | no | Month label for a time axis. Sort by `year_month`. | Nov 2026 |
| `month_start_date` | date | no | First day of the month. | 2026-11-01 |
| `month_end_date` | date | no | Last day of the month. | 2026-11-30 |
| `day_of_month` | tinyint | no | Day of the month, 1-31. | 27 |
| `day_of_year` | smallint | no | Day of the year, 1-366. | 331 |
| `day_of_week` | tinyint | no | ISO weekday: 1 = Monday to 7 = Sunday. | 5 |
| `day_name` | varchar(9) | no | Weekday name (business question 3). Sort by `day_of_week`. | Friday |
| `day_short` | char(3) | no | Short weekday name. Sort by `day_of_week`. | Fri |
| `is_weekend` | bit | no | 1 on Saturday and Sunday. | 0 |
| `iso_week` | tinyint | no | ISO week number, 1-53. | 48 |
| `iso_year` | smallint | no | The year the ISO week belongs to (2027-01-01 is in week 53 of 2026). | 2026 |
| `week_start_date` | date | no | The Monday of the week. | 2026-11-23 |
| `same_weekday_last_year` | date | no | The day 364 days (52 weeks) before: the same weekday a year ago, for a weekly comparison with last year. | 2025-11-28 |

## gold.dim_store

The stores. Built by `sql/gold/301_dim_store.sql` (Task 27, ADR 0020).

- **Grain:** one row per store (`store_code`).
- **Key:** `store_key`, a surrogate int that facts store. `store_code` is unique too.
- **History:** none, SCD Type 1. A change in the store master (a rename, a new region) overwrites the row in
  place and the key stays, so every sale, old or new, shows the store's current values.
- **Load:** `gold.usp_load_dim_store @run_id` inserts new stores and updates changed ones (silver's
  `row_hash` differs from `source_row_hash`). An unchanged store is not touched; a store is never deleted.
- With the provided data: 12 stores on Day 0; on 30 Nov STR005 is renamed "BrightMart Atlanta Midtown" and
  STR013 "BrightMart Denver" (West, opened 2026-11-30) is added, so 13 stores.

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `store_key` | int | no | Surrogate key. Fact tables store this. | 5 |
| `store_code` | varchar(20) | no | Business key from the store master. | STR005 |
| `store_name` | nvarchar(200) | no | Current store name. | BrightMart Atlanta Midtown |
| `city` | nvarchar(200) | yes | City. Empty when the store master has none (warning `STORE_CITY_MISSING`). | Atlanta |
| `state` | char(2) | no | US state code. | GA |
| `region` | varchar(10) | no | North, South, East or West. Regional managers see only their own region. | South |
| `open_date` | date | no | The day the store opened (business question 6: Denver since its opening day). | 2017-04-01 |
| `source_row_hash` | binary(32) | no | `silver.store.row_hash` when the row was last copied; used to find changes. | 0x0382... |
| `inserted_run_id` | int | no | The run (`audit.etl_run`) that added the store. | 1 |
| `updated_run_id` | int | yes | The run that last changed it; empty if never changed. | 4 |
| `inserted_at` | datetime2(3) | no | When the row was added. | 2026-12-28 20:15:40.057 |
| `updated_at` | datetime2(3) | yes | When the row was last changed; empty if never changed. | 2026-12-28 20:15:49.307 |

## gold.dim_product

The products, with history. Built by `sql/gold/302_dim_product.sql` (Task 28, ADR 0021).

- **Grain:** one row per version of a product (`sku`).
- **Key:** `product_key`, a surrogate int that facts store. `sku` + `version_number` is unique, and so is
  `sku` + `valid_from`; a SKU has one current version.
- **History:** SCD Type 2. A change of name, category, unit cost, list price or active flag closes the current
  version the day before the change's landing date and opens a new version on that date. A sale finds its
  version with `order_date BETWEEN valid_from AND valid_to`, so cost of sales uses the unit cost valid on the
  order date. The first version of every product is valid from 1900-01-01: sales before Day 0 (and late sales
  dated before a product's first file) link to the first known version; no earlier history is invented.
- **Category name and department** are Type 1: renaming a category overwrites every version in it. A move to
  another category is Type 2.
- **Load:** `gold.usp_load_dim_product @run_id` writes only new and changed products (silver's `row_hash`
  against the current version's `source_row_hash`). A second change on the same landing date overwrites that
  day's version. A product is never deleted.
- With the provided data: 144 products on Day 0; on 29 Nov 3 new products and 14 new versions (10 price
  changes, 2 moves from Snacks to Bakery, 2 deactivated), so 161 rows, 147 current.

| Column | Type | Empty? | Meaning | Example (SKU-10038, version 2) |
| --- | --- | --- | --- | --- |
| `product_key` | int | no | Surrogate key of the version. Fact tables store this. | (a number given by the load) |
| `sku` | varchar(20) | no | Business key from the ERP. | SKU-10038 |
| `version_number` | int | no | 1 for the first known version, then 2, 3, ... | 2 |
| `product_name` | nvarchar(200) | no | Product name (not unique across SKUs). | Silverleaf Whole Milk 2-Pack |
| `category_code` | varchar(20) | no | Category of this version. | DAI |
| `category_name` | nvarchar(200) | no | Category name, current (Type 1). | Dairy |
| `department` | nvarchar(200) | no | Department of the category, current (Type 1). | Fresh |
| `unit_cost` | decimal(10,2) | no | Cost per unit in this version: cost of sales = quantity × unit cost. | 4.84 |
| `list_price` | decimal(10,2) | no | List price in this version (sales carry their own unit price). | 7.61 |
| `is_active` | bit | no | 0 once the ERP marks the product inactive. | 1 |
| `valid_from` | date | no | First day of this version; 1900-01-01 for version 1. | 2026-11-29 |
| `valid_to` | date | no | Last day of this version; 9999-12-31 while current. | 9999-12-31 |
| `is_current` | bit | no | 1 for the version in force now. | 1 |
| `source_row_hash` | binary(32) | no | `silver.product.row_hash` of this version; used to find changes. | 0xF337... |
| `inserted_run_id` | int | no | The run (`audit.etl_run`) that created this version. | 3 |
| `updated_run_id` | int | yes | The run that last changed this row (closed it, or a Type 1 change); empty if never. | (empty) |
| `inserted_at` | datetime2(3) | no | When the row was created. | 2026-12-28 20:15:48.282 |
| `updated_at` | datetime2(3) | yes | When the row was last changed; empty if never. | (empty) |

## gold.dim_customer

The loyalty customers, with history, and one walk-in member. Built by `sql/gold/303_dim_customer.sql`
(Task 29, ADR 0022; walk-in member Task 32, ADR 0025).

- **Grain:** one row per version of a customer (`customer_id`).
- **Key:** `customer_key`, a surrogate int that facts store. `customer_id` + `version_number` is unique, and
  so is `customer_id` + `valid_from`; a customer has one current version.
- **History:** SCD Type 2 for `loyalty_tier`, `city` and `state`: a change closes the current version the
  day before the change's landing date and opens a new one on that date, so sales by tier show the tier at
  the time of purchase (`order_date BETWEEN valid_from AND valid_to`). The first version is valid from
  1900-01-01, so sales before Day 0 link to the first known version. `first_name` and `last_name` are Type 1
  (a change overwrites every version). E-mail and phone are not copied from silver: no report needs them.
- **Late-arriving customers:** a sale whose customer the CRM has not sent yet gets an *inferred member*: a
  placeholder version 1 with the `customer_id`, name and tier `Unknown`, `is_inferred = 1`. When the CRM sends
  the customer, the placeholder is filled in place and keeps its key, so the sale is linked to the right
  customer.
- **Walk-in member:** one fixed row, `customer_key` **-1**, `customer_id` `WALK-IN`, name `Walk-in customer`,
  `loyalty_tier` `Walk-in`, valid on every date. Every sale and return without a `customer_id` points at it,
  so no fact row has an empty customer, and sales by loyalty tier show walk-in sales as the tier `Walk-in`.
  The first load adds it. Its values cannot change, and no CRM customer or sale may use the id `WALK-IN`
  (CHECK `CK_gold_dim_customer_walk_in`): such a row stops the load instead of being counted as walk-in.
- **Load:** `gold.usp_load_dim_customer @run_id` writes only new and changed customers and new placeholders.
  For placeholders it reads only the sale lines written since its last run (watermark, ADR 0026).
  Nothing is deleted.
- With the provided data: 2,500 customers on Day 0; the deltas add 92 customers and 162 versions (98 tier,
  63 city and state, 1 tier and city); 5 customers buy on 29 Nov before the CRM sends them on 30 Nov
  (placeholders for one day); 2,754 customer rows, 2,592 current, 0 inferred at the end, plus the walk-in
  member.

| Column | Type | Empty? | Meaning | Example (C002518) |
| --- | --- | --- | --- | --- |
| `customer_key` | int | no | Surrogate key of the version. Fact tables store this. -1 = the walk-in member. | (a number given by the load) |
| `customer_id` | varchar(20) | no | Business key from the CRM. | C002518 |
| `version_number` | int | no | 1 for the first known version (or the placeholder), then 2, 3, ... | 1 |
| `first_name` | nvarchar(200) | no | First name, current (Type 1); `Unknown` while inferred. | Nicholas |
| `last_name` | nvarchar(200) | no | Last name, current (Type 1); `Unknown` while inferred. | Watts |
| `city` | nvarchar(200) | yes | City in this version; empty if the CRM has none (warning `CUSTOMER_CITY_MISSING`) or while inferred. | Atlanta |
| `state` | char(2) | yes | State in this version; empty while inferred. | GA |
| `loyalty_tier` | varchar(10) | no | Bronze, Silver, Gold or Platinum in this version; `Unknown` while inferred; `Walk-in` for the walk-in member. | Silver |
| `is_inferred` | bit | no | 1 = seen in a sale, not sent by the CRM yet (placeholder). | 0 (1 on 29 Nov) |
| `valid_from` | date | no | First day of this version; 1900-01-01 for version 1. | 1900-01-01 |
| `valid_to` | date | no | Last day of this version; 9999-12-31 while current. | 9999-12-31 |
| `is_current` | bit | no | 1 for the version in force now. | 1 |
| `source_updated_at` | datetime2(0) | yes | The CRM's `updated_at` of these values; empty while inferred. | 2026-11-29 09:48:53 |
| `inserted_run_id` | int | no | The run (`audit.etl_run`) that created this row. | 3 |
| `updated_run_id` | int | yes | The run that last changed this row (filled in, closed, renamed); empty if never. | 4 |
| `inserted_at` | datetime2(3) | no | When the row was created. | 2026-12-28 20:15:48.321 |
| `updated_at` | datetime2(3) | yes | When the row was last changed; empty if never. | 2026-12-28 20:15:49.323 |

## gold.fact_sales

The sales. Built by `sql/gold/310_fact_sales.sql` (Task 30, ADR 0023).

- **Grain:** one row per order line (`order_id`, `line_number`), the same as `silver.sales_line`. Every
  cleaned line is here exactly once; a correction updates its row in place.
- **Key:** `order_id` + `line_number` (primary key). Clustered by `date_key`.
- **Dimensions:** `date_key` → `gold.dim_date`; `store_key` → `gold.dim_store`; `product_key` and
  `customer_key` → the **version** of the product and the customer valid on the order date (so cost and
  loyalty tier are those at the time of purchase). A walk-in sale (`is_walk_in = 1`) points at the walk-in
  member, `customer_key` -1: walk-in sales are kept and reported as walk-in (Task 32).
- **Amounts** (US dollars, the brief's metric definitions): net sales are rounded to the cent per line, half
  away from zero; totals sum the rounded lines; returns are not deducted. CHECK constraints keep the amounts
  consistent with each other.
- **Load:** `gold.usp_load_fact_sales @run_id`, after the dimensions. A line whose date, store, product or
  customer is not in its dimension stops the load (error 50102); no line is dropped. Incremental: it reads only
  the silver lines written since its last run (watermark in `audit.watermark`, ADR 0026).
- With the provided data: 166,865 lines (165,264 on Day 0), net sales 4,980,576.86, the same as silver to the
  cent; 24,675 walk-in lines with net sales 724,108.79 (walk-in share 14.54%); 4 corrections on 1 Dec.

| Column | Type | Empty? | Meaning | Example (SO00074885 line 1: a walk-in sale, corrected on 1 Dec) |
| --- | --- | --- | --- | --- |
| `order_id` | varchar(20) | no | The order (degenerate dimension). Order count = distinct `order_id`. | SO00074885 |
| `line_number` | smallint | no | Line of the order. | 1 |
| `date_key` | int | no | Order date → `gold.dim_date`. | 20261130 |
| `store_key` | int | no | Store → `gold.dim_store`. | the key of STR006 |
| `product_key` | int | no | Product version valid on the order date → `gold.dim_product`. | the key of SKU-10136 version 2 |
| `customer_key` | int | no | Customer version valid on the order date → `gold.dim_customer`; -1 (the walk-in member) for walk-in sales. | -1 |
| `is_walk_in` | bit | no | 1 when the sale has no customer, and then `customer_key` = -1 (walk-in share = walk-in net sales / total). | 1 |
| `payment_method` | varchar(20) | no | Card, Cash, Mobile Wallet or Gift Card (business question 3). | Card |
| `quantity` | int | no | Units sold (latest correction). | 5 (4 before the correction) |
| `unit_price` | decimal(10,2) | no | Price per unit on the sale. | 115.04 |
| `discount_pct` | decimal(5,4) | no | Discount as a fraction: 0.05 = 5%. | 0.0000 |
| `gross_sales` | decimal(12,2) | no | quantity × unit_price. | 575.20 |
| `discount_amount` | decimal(12,2) | no | gross_sales − net_sales. | 0.00 |
| `net_sales` | decimal(12,2) | no | quantity × unit_price × (1 − discount_pct), rounded to the cent per line, half away from zero. | 575.20 |
| `unit_cost` | decimal(10,2) | no | Unit cost of the product version valid on the order date. | 81.84 |
| `cost_of_sales` | decimal(12,2) | no | quantity × unit_cost. | 409.20 |
| `gross_margin` | decimal(12,2) | no | net_sales − cost_of_sales (gross margin % = gross_margin / net_sales). | 166.00 |
| `is_below_cost` | bit | no | 1 when net_sales < cost_of_sales ("sold below cost"). | 0 |
| `landing_date` | date | no | Landing date of the line's latest version in silver. | 2026-12-01 |
| `source_row_hash` | binary(32) | no | `silver.sales_line.row_hash` when copied; a difference = a correction. | 0x78D4... |
| `inserted_run_id` | int | no | The run (`audit.etl_run`) that added the line. | 4 |
| `updated_run_id` | int | yes | The run that last corrected it; empty if never. | 5 |
| `inserted_at` | datetime2(3) | no | When the line was added. | 2026-12-28 20:15:49.418 |
| `updated_at` | datetime2(3) | yes | When the line was last corrected; empty if never. | 2026-12-28 20:15:50.257 |

## gold.fact_returns

The returns. Built by `sql/gold/311_fact_returns.sql` (Task 31, ADR 0024).

- **Grain:** one row per return line (`return_id`), the same as `silver.return_line`. A return line gives back
  some units of one sale line (`order_id`, `line_number`), which must be in `gold.fact_sales` (foreign key).
  Every cleaned return is here exactly once; a correction updates its row in place.
- **Key:** `return_id` (primary key). Clustered by `date_key`.
- **Dimensions:** `date_key` → `gold.dim_date`, the **return** date. `store_key`, `product_key`,
  `customer_key` and `is_walk_in` are copied from the returned sale line: the store of the sale and the
  product and customer versions valid on the **order** date, so returns by category, store or loyalty tier
  group like the sales they undo.
- **Amount** (US dollars, the brief's metric definition): returned value = returned quantity × the original
  line's net sales per unit, rounded to the cent, half away from zero. Returning a whole line gives back exactly
  its net sales. Returns are not deducted from net sales.
- **Return rate** (brief) = returned quantity / sold quantity, with sales counted only from the first return
  date (the returns history covers one year, the sales history three). Query in `sql/README.md`.
- **Load:** `gold.usp_load_fact_returns @run_id`, after `gold.fact_sales`. A return whose sale line or return
  date is not in gold stops the load (error 50112); no return is dropped. A corrected sale line updates its
  returns too (new value per unit, new versions). Incremental: it reads only the return lines written since
  its last run, and the returns of sale lines written since then; it runs after `gold.fact_sales` has loaded
  the same run (ADR 0026).
- With the provided data: 3,277 return lines (2,761 on Day 0), 4,411 units, returned value 73,810.68, the same
  as recomputed from silver; 479 returns of walk-in sales; 3 late returns loaded on the day their sale line
  arrived; return rate 4.06% (4,411 of 108,643 units sold since 29 Nov 2025).

| Column | Type | Empty? | Meaning | Example (RT2026113000062: 1 of the 2 units of SO00073271 line 3) |
| --- | --- | --- | --- | --- |
| `return_id` | varchar(20) | no | The return (degenerate dimension). | RT2026113000062 |
| `order_id` | varchar(20) | no | Order of the returned sale line → `gold.fact_sales`. | SO00073271 |
| `line_number` | smallint | no | Line of the returned sale. | 3 |
| `date_key` | int | no | Return date → `gold.dim_date`. | 20261115 |
| `store_key` | int | no | Store of the sale → `gold.dim_store`. | the key of STR007 |
| `product_key` | int | no | Product version valid on the order date → `gold.dim_product`. | the key of SKU-10107 |
| `customer_key` | int | no | Customer version valid on the order date → `gold.dim_customer`; -1 (the walk-in member) for walk-in sales. | the key of C000055 |
| `is_walk_in` | bit | no | 1 when the returned sale had no customer. | 0 |
| `reason` | varchar(20) | yes | Damaged, Expired, Wrong item, Changed mind or Not as described; empty if not given. | Not as described |
| `quantity` | int | no | Units returned. | 1 |
| `returned_value` | decimal(12,2) | no | quantity × the sale line's net sales / its quantity, rounded to the cent, half away from zero. | 19.11 (1 × 38.21 / 2 = 19.105) |
| `landing_date` | date | no | Landing date of the return's latest version in silver. | 2026-11-30 |
| `source_row_hash` | binary(32) | no | `silver.return_line.row_hash` when copied; a difference = a correction. | (a SHA-256 hash) |
| `sale_row_hash` | binary(32) | no | `gold.fact_sales.source_row_hash` of the sale line when copied; a difference = the sale was corrected. | (a SHA-256 hash) |
| `inserted_run_id` | int | no | The run (`audit.etl_run`) that added the return. | the run of 30 Nov |
| `updated_run_id` | int | yes | The run that last corrected it; empty if never. | (empty) |
| `inserted_at` | datetime2(3) | no | When the return was added. | the time of that run |
| `updated_at` | datetime2(3) | yes | When the return was last corrected; empty if never. | (empty) |

# Reporting views (Power BI)

Power BI reads these views, never the tables (`sql/gold/320_reporting_views.sql`, Task 68, ADR 0030). A table
can then change without breaking the report, as long as its view returns the same columns. Each view below
lists exactly its columns: `tests/e2e/test_reporting_views.py` compares them with SQL Server, and
`tests/unit/test_reporting_views.py` checks that every view has a section here. Measures (net sales, order
count, average order value, gross margin %, return rate, walk-in share, loyalty customers) are DAX over these
views, with the brief's metric definitions.

### gold.vw_sales

- **Grain:** one row per order line, as `gold.fact_sales`.

| Column | Meaning |
| --- | --- |
| `order_id` | Order number. Order count = distinct `order_id`. |
| `line_number` | Line within the order. |
| `date_key` | Order date → `gold.vw_date`. |
| `store_key` | → `gold.vw_store`. |
| `product_key` | Product version valid on the order date → `gold.vw_product`. |
| `customer_key` | Customer version valid on the order date → `gold.vw_customer`; -1 for walk-in. |
| `customer_id` | The customer's business id, NULL for walk-in. Loyalty customers = distinct `customer_id`. |
| `is_walk_in` | 1 when the sale had no customer. |
| `payment_method` | Card, Cash, ... (standard spelling). |
| `quantity` | Units sold. |
| `unit_price` | Price per unit. |
| `discount_pct` | Discount as a fraction (0.10 = 10 %). |
| `gross_sales` | quantity × unit_price. |
| `discount_amount` | gross_sales − net_sales. |
| `net_sales` | Net sales of the line, rounded to the cent (half away from zero). Sum it for totals. |
| `unit_cost` | Unit cost of the product version valid on the order date. |
| `cost_of_sales` | quantity × unit_cost. |
| `gross_margin` | net_sales − cost_of_sales. |
| `is_below_cost` | 1 when net_sales < cost_of_sales. |

### gold.vw_returns

- **Grain:** one row per return line, as `gold.fact_returns`.

| Column | Meaning |
| --- | --- |
| `return_id` | Return number. |
| `order_id` | The returned sale line's order ... |
| `line_number` | ... and line. |
| `date_key` | Return date → `gold.vw_date`. |
| `order_date_key` | Order date of the returned sale line (return rate counts sales from the first return date). |
| `store_key` | Store of the sale. |
| `product_key` | Product version of the sale. |
| `customer_key` | Customer version of the sale; -1 for walk-in. |
| `is_walk_in` | 1 when the sale had no customer. |
| `reason` | Damaged, Expired, Wrong item, Changed mind, Not as described, or `Not given`. |
| `quantity` | Units returned. |
| `returned_value` | quantity × the sale line's net sales per unit, rounded to the cent. |

### gold.vw_date

- **Grain:** one row per calendar day; mark it as the date table in Power BI. Columns as `gold.dim_date`.

| Column | Meaning |
| --- | --- |
| `date_key` | yyyymmdd. |
| `calendar_date` | The date. |
| `year` | Calendar year. |
| `quarter` | 1-4. |
| `quarter_name` | Q1-Q4. |
| `year_quarter` | e.g. 2026 Q4. |
| `month` | 1-12. |
| `month_name` | January ... |
| `month_short` | Jan ... |
| `year_month` | yyyymm. |
| `year_month_name` | e.g. Nov 2026. |
| `month_start_date` | First day of the month. |
| `month_end_date` | Last day of the month. |
| `day_of_month` | 1-31. |
| `day_of_year` | 1-366. |
| `day_of_week` | ISO: Monday 1 ... Sunday 7. |
| `day_name` | Monday ... |
| `day_short` | Mon ... |
| `is_weekend` | 1 on Saturday and Sunday. |
| `iso_week` | ISO week number. |
| `iso_year` | ISO week-numbering year. |
| `week_start_date` | Monday of the week. |
| `same_weekday_last_year` | The date 364 days earlier (same weekday). |

### gold.vw_store

- **Grain:** one row per store (SCD type 1: current values).

| Column | Meaning |
| --- | --- |
| `store_key` | Surrogate key. |
| `store_code` | e.g. STR001. |
| `store_name` | Store name. |
| `city` | City; may be empty (warned in silver). |
| `state` | Two-letter state. |
| `region` | Region; row-level security filters on it. |
| `open_date` | Opening day (Denver's performance since opening, question 6). |

### gold.vw_product

- **Grain:** one row per product version (SCD type 2).

| Column | Meaning |
| --- | --- |
| `product_key` | Surrogate key of the version. |
| `sku` | Product code. |
| `version_number` | 1, 2, ... per SKU. |
| `product_name` | Name. |
| `category_code` | Category code. |
| `category_name` | Category name. |
| `department` | Department. |
| `unit_cost` | Unit cost of this version. |
| `list_price` | List price of this version. |
| `is_active` | Active in the ERP. |
| `valid_from` | First day of the version. |
| `valid_to` | Last day (9999-12-31 when current). |
| `is_current` | 1 for the current version. |

### gold.vw_customer

- **Grain:** one row per customer version (SCD type 2), plus the walk-in member (key -1). No e-mail or phone.

| Column | Meaning |
| --- | --- |
| `customer_key` | Surrogate key of the version; -1 = walk-in. |
| `customer_id` | Business id (WALK-IN for the walk-in member). |
| `version_number` | 1, 2, ... per customer. |
| `first_name` | First name. |
| `last_name` | Last name. |
| `city` | City of this version. |
| `state` | State of this version. |
| `loyalty_tier` | Bronze, Silver, Gold, Platinum (Walk-in, Unknown for a placeholder): the tier at the time of purchase. |
| `is_inferred` | 1 for a placeholder made from a sale before the CRM sent the customer. |
| `is_walk_in` | 1 for the walk-in member. |
| `valid_from` | First day of the version. |
| `valid_to` | Last day (9999-12-31 when current). |
| `is_current` | 1 for the current version. |

### gold.vw_monthly_sales

- **Grain:** one row per order month and store. The query the report's monthly figures must match (7.2), and
  the monthly sales query timed in the performance report (6.1).

| Column | Meaning |
| --- | --- |
| `year_month` | yyyymm of the order date. |
| `month_start_date` | First day of the month. |
| `region` | Region of the store. |
| `store_code` | Store code. |
| `store_name` | Store name. |
| `order_lines` | Order lines. |
| `order_count` | Distinct orders in that month and store. |
| `quantity` | Units sold. |
| `net_sales` | Sum of the lines' rounded net sales. |
| `average_order_value` | net_sales ÷ order_count, rounded to the cent. |

### gold.vw_pipeline_run

- **Grain:** one row per run: a business date (DAILY), a reprocessed file or a rebuilt month. Last load time =
  `finished_at` where `is_last_success` = 1.

| Column | Meaning |
| --- | --- |
| `run_id` | Run number. |
| `as_of_date` | Business date the run processed. |
| `trigger_type` | AGENT (the 06:15 job), MANUAL or TEST. |
| `run_type` | DAILY (a business date from Landing), REPROCESS (one file loaded again: `as_of_date` = its landing date) or REBUILD (one month of gold facts built again: `as_of_date` = the 1st of the month). |
| `status` | SUCCEEDED, FAILED or RUNNING. |
| `started_at` | Start time. |
| `finished_at` | End time. |
| `duration_s` | Seconds. |
| `due_at` | When the report must be loaded: the day after `as_of_date` at 07:00 (brief 5.1; the job starts 06:15). |
| `is_on_time` | 1 when a DAILY run SUCCEEDED and finished by `due_at`. Look at AGENT runs: a manual replay of old days is late by design. |
| `files_received` | Files found in Landing for the date. |
| `files_loaded` | Files loaded into bronze. |
| `files_skipped_duplicate` | Files skipped: the same content was already loaded. |
| `files_rejected` | Files sent to Rejected (name, unreadable, columns). |
| `files_failed` | Files that failed to load (they stay in Landing). |
| `rows_loaded` | Rows read from the loaded files. |
| `rows_rejected` | Rows rejected by a rule (a row breaking two rules counts once). |
| `rows_warned` | Rows loaded with a warning. |
| `steps` | Steps of the run. |
| `steps_failed` | Steps that failed. |
| `is_last_success` | 1 for the latest successful DAILY run. |
| `message` | The run's summary. |

### gold.vw_rejected_rows

- **Grain:** one row per run, file, table and rule. The rows themselves are in `audit.v_dq_error`.

| Column | Meaning |
| --- | --- |
| `run_id` | Run that checked the rows. |
| `landing_date` | Landing date of the file. |
| `source_name` | Source. |
| `file_name` | File. |
| `table_name` | Bronze table (the ERP file has two). |
| `severity` | REJECT (row not loaded) or WARN (loaded). |
| `rule_code` | Rule, see `Docs/dq_rules.md`. |
| `rule_description` | What the rule checks. |
| `column_name` | Column the rule reads. |
| `rows_found` | Rows that broke the rule. |
| `example_bad_value` | One of the bad values, as delivered. |

### gold.vw_dq_score

- **Grain:** one row per source per run (requirement 3.4).

| Column | Meaning |
| --- | --- |
| `run_id` | Run. |
| `as_of_date` | Business date. |
| `run_status` | Status of the run. |
| `source_name` | Source. |
| `rows_checked` | Rows received, without the rows that wait for the next run (`rows_waiting` in `gold.vw_reconciliation`). |
| `rows_rejected` | Rows rejected. |
| `rows_warned` | Rows warned. |
| `files_rejected` | Files rejected. |
| `score` | (checked − rejected − 0.5 × warned) ÷ checked, 0 to 1; 0 when every file of the source was rejected. |
| `threshold` | Score below which an alert is sent. |
| `is_below_threshold` | 1 when score < threshold. |
| `is_latest` | 1 for the source's most recent score. |

### gold.vw_file_arrival

- **Grain:** one row per file that arrived. A file is due when its source's calendar says (`due` in the
  contract, copied to `audit.expected_file`; 07:00 on D + 1 for every source today: the 06:15 job must have
  loaded it by then); processed later = late. Files that never arrived are in `gold.vw_expected_file`.

| Column | Meaning |
| --- | --- |
| `file_id` | File number. |
| `run_id` | Run that processed it. |
| `source_name` | Source. |
| `file_name` | File name as delivered. |
| `landing_date` | Business date (its Landing folder). |
| `status` | LOADED, SKIPPED_DUPLICATE, REJECTED or FAILED. |
| `rows_read` | Rows in the file. |
| `reject_reason` | Why it was rejected or failed. |
| `duplicate_of_file_id` | The file it repeats, if skipped. |
| `has_schema_drift` | 1 when it had columns the contract does not know. |
| `due_at` | When it was due: landing date + the source's `due` (D + 1, 07:00). |
| `processed_at` | When the run finished with it. |
| `is_late` | 1 when processed after `due_at`. |
| `hours_late` | Hours after `due_at` (0 when on time). |

### gold.vw_expected_file

- **Grain:** one row per business date and source whose file was expected that day by the expected-file
  calendar, or that sent a file anyway (Task 69, ADR 0037). Expected: `daily` sources every date, `weekly`
  ones on their weekdays, `on_change` ones (stores, products) until their first file is loaded. Dates run
  from the first landing date to the newest daily run. Example: pos_sales on 2026-11-28 with one file loaded.

| Column | Meaning |
| --- | --- |
| `date_key` | Business date as yyyymmdd (joins `gold.vw_date`). |
| `business_date` | Business date (the Landing folder date). |
| `source_name` | Source. |
| `arrival` | daily, weekly or on_change (from the contract). |
| `weekdays` | ISO weekdays for weekly sources, e.g. 1,4 = Monday and Thursday; empty otherwise. |
| `is_scheduled` | 1 when the calendar expected a file that day; 0 for an on_change file that came anyway. |
| `due_at` | When the file was due: business date + the source's `due` (D + 1, 07:00). |
| `files_arrived` | Files of any status for the source and date. |
| `files_loaded` | Of those, files LOADED. |
| `loaded_at` | When the first of them was loaded. |
| `status` | ON_TIME, LATE, NOT_LOADED (arrived but rejected, failed or only a re-sent copy), MISSING (no file, past due) or NOT_DUE (no file yet, not due yet). |
| `is_missing` | 1 when MISSING. |
| `is_late` | 1 when LATE. |
| `hours_late` | Hours after `due_at`: until loaded when LATE, until now when MISSING; 0 otherwise. |

### gold.vw_reconciliation

- **Grain:** one row per source per run (requirement 3.3).

| Column | Meaning |
| --- | --- |
| `run_id` | Run. |
| `as_of_date` | Business date. |
| `source_name` | Source. |
| `rows_received` | Rows received. |
| `rows_rejected` | Rows rejected. |
| `duplicates_removed` | Duplicates and outdated rows removed. |
| `rows_inserted` | New rows. |
| `rows_updated` | Updates (corrections). |
| `rows_warned` | Rows loaded with a warning (inside inserted/updated). |
| `rows_late_loaded` | Returns loaded once their sale arrived (outside the balance). |
| `rows_waiting` | Rows in bronze whose silver load was skipped or failed in this run (a step it needs failed). The next run loads them. |
| `rows_unexplained` | received − (rejected + duplicates removed + inserted + updated + waiting): must be 0. |
| `is_balanced` | 1 when nothing is unexplained. |

### gold.vw_gold_check

- **Grain:** one row per check per run (requirement 4.7, ADR 0027).

| Column | Meaning |
| --- | --- |
| `run_id` | Run. |
| `as_of_date` | Business date. |
| `check_name` | e.g. sales_net_sales, returns_returned_value. |
| `silver_value` | Value in the cleaned data. |
| `gold_value` | Value in the warehouse. |
| `difference` | gold − silver. |
| `is_balanced` | 1 when equal. |

# Silver: the cleaned data

One table per business entity, built by `sql/silver/200_silver_tables.sql` (Task 16, ADR 0009). Silver holds the
**current state only**: a correction overwrites the row, and the latest landing date wins. The history of products and
customers is kept in gold. `silver.usp_load_table` is the only way in: it checks the rules first, so a row that
breaks a REJECT rule is never here (it is in `audit.dq_error`). What every rule checks is in [dq_rules.md](dq_rules.md).

There are no foreign keys between silver tables: a row that points at an unknown store, product, category or order is
rejected by a rule instead of stopping the load (ADR 0009, ADR 0012).

## Columns every silver table has

They say where the row came from. Each table below has these seven columns too (except `silver.standard_value`).

| Column | Type | Empty? | Meaning | Example (SO00074885 line 1) |
| --- | --- | --- | --- | --- |
| `landing_date` | date | no | Landing date of the file that last wrote the row. | 2026-12-01 |
| `file_id` | int | no | That file (`audit.file_log`). | 18 |
| `source_row_num` | int | no | Its row in the file: with `file_id`, the key of the row in bronze. | 66 |
| `run_id` | int | no | The run (`audit.etl_run`) that last inserted or updated the row. Gold reads only rows of newer runs (ADR 0026). | 5 |
| `row_hash` | binary(32), computed | no | SHA-256 of the business columns: the same hash = no real change. | 0x78D4... |
| `created_at` | datetime2(3) | no | When the row was first written. | 2026-12-28 20:15:49.181 |
| `updated_at` | datetime2(3) | yes | When it was last corrected; empty if never. | 2026-12-28 20:15:50.042 |

## silver.store

The stores, from the store master (CSV).

- **Grain:** one row per store.
- **Key:** `store_code`.
- With the provided data: 13 stores. Feeds `gold.dim_store`.

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `store_code` | varchar(20) | no | Store code, trimmed and upper case. | STR005 |
| `store_name` | nvarchar(200) | no | Store name. | BrightMart Atlanta Midtown |
| `city` | nvarchar(200) | yes | City; empty when the file has none (warning `STORE_CITY_MISSING`, the store still loads). | Atlanta |
| `state` | char(2) | no | US state code, two capital letters. | GA |
| `region` | varchar(10) | no | North, South, East or West. | South |
| `open_date` | date | no | Opening day. | 2017-04-01 |

## silver.category

The product categories, from the sheet Categories of the ERP file.

- **Grain:** one row per category.
- **Key:** `category_code`.
- With the provided data: 8 categories. Gold copies name and department into `gold.dim_product`.

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `category_code` | varchar(20) | no | Category code, trimmed and upper case. | DAI |
| `category_name` | nvarchar(200) | no | Category name. | Dairy |
| `department` | nvarchar(200) | no | Department the category belongs to. | Fresh |

## silver.product

The products, from the sheet Products of the ERP file.

- **Grain:** one row per product, with its latest values.
- **Key:** `sku`.
- With the provided data: 147 products. Older prices and costs are in `gold.dim_product`.

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `sku` | varchar(20) | no | Product code, trimmed and upper case. | SKU-10038 |
| `product_name` | nvarchar(200) | no | Product name. | Silverleaf Whole Milk 2-Pack |
| `category_code` | varchar(20) | no | Category; always one that is in `silver.category`. | DAI |
| `unit_cost` | decimal(10,2) | no | Cost per unit, US dollars, 0 or more. | 4.84 |
| `list_price` | decimal(10,2) | no | List price, US dollars, 0 or more (`$3.31` in the file becomes 3.31). | 7.61 |
| `is_active` | bit | no | 1 = active, 0 = not active (TRUE, Yes, Y and 1 become 1; FALSE, No, N and 0 become 0). | 1 |

## silver.customer

The loyalty customers, from the CRM files (JSON).

- **Grain:** one row per customer, with the latest values.
- **Key:** `customer_id`.
- **Personal data:** `email` and `phone` stay in bronze and silver. Gold and the report do not have them (ADR 0022).
- With the provided data: 2,592 customers. Older tiers and cities are in `gold.dim_customer`.

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `customer_id` | varchar(20) | no | Customer id, trimmed and upper case. | C002518 |
| `first_name` | nvarchar(200) | no | First name. | Nicholas |
| `last_name` | nvarchar(200) | no | Last name. | Watts |
| `email` | nvarchar(320) | yes | E-mail address in lower case; empty when not given. | (not shown: personal data) |
| `phone` | varchar(30) | yes | Phone number as the CRM sent it, trimmed; empty when not given. | (not shown: personal data) |
| `city` | nvarchar(200) | yes | City; empty when the CRM has none (warning `CUSTOMER_CITY_MISSING`, the customer still loads). | Atlanta |
| `state` | char(2) | yes | US state code, two capital letters; empty when not given. | GA |
| `loyalty_tier` | varchar(10) | no | Bronze, Silver, Gold or Platinum. | Silver |
| `updated_at_source` | datetime2(0) | no | The CRM's own `updated_at`. It is not part of `row_hash`: a new time with the same data is no change. | 2026-11-29 09:48:53 |

## silver.sales_line

The sales, from the POS files (CSV).

- **Grain:** one row per order line, with its latest correction.
- **Key:** `order_id` + `line_number`.
- **Not rejected on purpose:** a sale without a customer (walk-in), and a sale of a customer the CRM has not sent yet.
- With the provided data: 166,865 lines, net sales 4,980,576.86. Feeds `gold.fact_sales`.

| Column | Type | Empty? | Meaning | Example (the corrected line) |
| --- | --- | --- | --- | --- |
| `order_id` | varchar(20) | no | Order number. | SO00074885 |
| `line_number` | smallint | no | Line in the order, from 1. | 1 |
| `order_date` | date | no | Order date. The file may write it as YYYY-MM-DD, DD/MM/YYYY or YYYYMMDD; any other form is rejected. | 2026-11-30 |
| `store_code` | varchar(20) | no | Store; always one that is in `silver.store`. | STR006 |
| `customer_id` | varchar(20) | yes | Customer; empty = walk-in sale. May be a customer that is not in `silver.customer` yet. | (empty) |
| `product_sku` | varchar(20) | no | Product; always one that is in `silver.product`. | SKU-10136 |
| `quantity` | int | no | Units sold, 1 or more. | 5 |
| `unit_price` | decimal(10,2) | no | Price per unit on the sale, US dollars. | 115.04 |
| `discount_pct` | decimal(5,4) | no | Discount as a fraction, 0 to 1 (0.05 = 5%); nothing in the file = 0. | 0.0000 |
| `payment_method` | varchar(20) | no | Card, Cash, Mobile Wallet or Gift Card. | Card |
| `net_sales` | decimal(12,2), computed | no | quantity × unit_price × (1 − discount_pct), rounded to the cent, half away from zero. The only place where it is worked out: gold copies it. | 575.20 |

## silver.return_line

The returns, from the returns files (JSON).

- **Grain:** one row per return line.
- **Key:** `return_id`.
- **Late sale:** a return that arrives before its sale is rejected (`RETURN_ORDER_ORPHAN`), and loaded by a later run once the sale is here.
- With the provided data: 3,277 return lines. Feeds `gold.fact_returns`.

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `return_id` | varchar(20) | no | Return number, as sent (the sources use three formats). | RT2026113000062 |
| `order_id` | varchar(20) | no | Order of the returned sale line: always in `silver.sales_line`. | SO00073271 |
| `line_number` | smallint | no | Line of that order. | 3 |
| `return_date` | date | no | Return date. | 2026-11-15 |
| `quantity` | int | no | Units returned, 1 or more. All returns of a sale line together are never more than the units sold. | 1 |
| `reason` | varchar(20) | yes | Damaged, Expired, Wrong item, Changed mind or Not as described; empty when not given (warning `RETURN_REASON_MISSING`). | Not as described |

## silver.standard_value

The list that turns the spellings in the files into one standard value (Task 17, ADR 0010). It is filled by
`sql/silver/205_cleaning_rules.sql`, not by a run: to accept a new spelling, add a line in that script.

- **Grain:** one row per spelling of a value.
- **Key:** `domain` + `source_value`.
- 25 rows: payment method 4, loyalty tier 4, region 4, return reason 5, is active 8. A value that is not in the list is rejected by a rule.

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `domain` | varchar(30) | no | What kind of value: PAYMENT_METHOD, LOYALTY_TIER, REGION, RETURN_REASON or IS_ACTIVE. | IS_ACTIVE |
| `source_value` | nvarchar(100) | no | The value in the file after trimming, in upper case. | YES |
| `standard_value` | varchar(30) | no | The value silver stores. | 1 |

# Bronze: the files as they arrived

One table per table or sheet in a source file, built by `sql/bronze/100_bronze_tables.sql` (Task 6, ADR 0005). Every
value is kept as text, exactly as delivered: not trimmed, not corrected, not converted. So a bad value can always be
looked up, and silver can be built again. A file is loaded once; only `reprocess-file` replaces the rows of a file.

- **Columns:** a source column keeps its name, in lower case with `_` (`Product Name` is `product_name`, `name.first` is
  `name_first`). All of them may be empty: NULL is a value that was not sent, `''` is a value that was sent empty.
- **"Cleaned into"** is the silver column that gets the value after the cleaning rules.
- The examples are real values from the files, also the messy ones. Quotes show spaces and empty values.
- With the provided data: 28 files, 176,954 rows.

## Columns every bronze table has

Each table below has these five columns too.

| Column | Type | Empty? | Meaning | Example (SO00074885 line 1) |
| --- | --- | --- | --- | --- |
| `run_id` | int | no | The run (`audit.etl_run`) that loaded the row. | 5 |
| `file_id` | int | no | The file it came from (`audit.file_log`). | 18 |
| `source_row_num` | int | no | Place of the row in that table of the file: 1 = the first data row, the header is not counted. | 66 |
| `extra_columns` | nvarchar(max) | yes | Columns the contract does not know (schema drift), as JSON: `{"column": "value"}`; empty when there are none. The provided files have none. | (empty) |
| `loaded_at` | datetime2(3) | no | When the row was loaded. | 2026-12-28 20:15:49.937 |

## bronze.store_master

`store_master`, `stores_yyyymmdd.csv`.

- **Grain:** one row per line of the file.
- **Key:** `file_id` + `source_row_num`.
- With the provided data: 25 rows in 2 files.

| Column | Type | In the file | Cleaned into | Example as delivered |
| --- | --- | --- | --- | --- |
| `store_code` | nvarchar(200) | `store_code` | `silver.store.store_code` | `STR005` |
| `store_name` | nvarchar(400) | `store_name` | `silver.store.store_name` | `BrightMart Atlanta Midtown` |
| `city` | nvarchar(200) | `city` | `silver.store.city` | `Atlanta` |
| `state` | nvarchar(200) | `state` | `silver.store.state` | `ny` |
| `region` | nvarchar(200) | `region` | `silver.store.region` | `' East '` |
| `open_date` | nvarchar(200) | `open_date` | `silver.store.open_date` | `19/10/2021` |

## bronze.erp_product

`erp_products`, `products_yyyymmdd.xlsx`, sheet Products.

- **Grain:** one row per row of the sheet.
- **Key:** `file_id` + `source_row_num`.
- With the provided data: 293 rows in 2 files.

| Column | Type | In the file | Cleaned into | Example as delivered |
| --- | --- | --- | --- | --- |
| `sku` | nvarchar(200) | `SKU` | `silver.product.sku` | `sku-10001` |
| `product_name` | nvarchar(400) | `Product Name` | `silver.product.product_name` | `Silverleaf Whole Milk 2-Pack` |
| `category_code` | nvarchar(200) | `Category Code` | `silver.product.category_code` | `DAI` |
| `unit_cost` | nvarchar(200) | `Unit Cost` | `silver.product.unit_cost` | `1.20` |
| `list_price` | nvarchar(200) | `List Price` | `silver.product.list_price` | `$3.31` |
| `is_active` | nvarchar(200) | `Is Active` | `silver.product.is_active` | `Yes` |

## bronze.erp_category

`erp_products`, `products_yyyymmdd.xlsx`, sheet Categories.

- **Grain:** one row per row of the sheet.
- **Key:** `file_id` + `source_row_num`.
- With the provided data: 16 rows in 2 files.

| Column | Type | In the file | Cleaned into | Example as delivered |
| --- | --- | --- | --- | --- |
| `category_code` | nvarchar(200) | `Category Code` | `silver.category.category_code` | `DAI` |
| `category_name` | nvarchar(400) | `Category Name` | `silver.category.category_name` | `Dairy` |
| `department` | nvarchar(200) | `Department` | `silver.category.department` | `Fresh` |

## bronze.crm_extract

`crm_customers`, `customers_yyyymmdd.json`: the header of the file. It is not loaded into silver. `check-counts`
compares `record_count` with the customers that were loaded.

- **Grain:** one row per file (`source_row_num` is always 1).
- **Key:** `file_id` + `source_row_num`.
- With the provided data: 8 rows in 8 files.

| Column | Type | In the file | Cleaned into | Example as delivered |
| --- | --- | --- | --- | --- |
| `extract_type` | nvarchar(200) | `extract_type` | (not loaded) | `FULL` on Day 0, then `DELTA` |
| `extract_date` | nvarchar(200) | `extract_date` | (not loaded) | `2026-11-30` |
| `record_count` | nvarchar(200) | `record_count` | (not loaded) | `44` |

## bronze.crm_customer

`crm_customers`, `customers_yyyymmdd.json`: the list `customers`.

- **Grain:** one row per customer in the file.
- **Key:** `file_id` + `source_row_num`.
- With the provided data: 2,768 rows in 8 files.

| Column | Type | In the file | Cleaned into | Example as delivered |
| --- | --- | --- | --- | --- |
| `customer_id` | nvarchar(200) | `customer_id` | `silver.customer.customer_id` | `C002518` |
| `name_first` | nvarchar(200) | `name.first` | `silver.customer.first_name` | `Nicholas` |
| `name_last` | nvarchar(200) | `name.last` | `silver.customer.last_name` | `Watts` |
| `contact_email` | nvarchar(400) | `contact.email` | `silver.customer.email` | (not shown: personal data) |
| `contact_phone` | nvarchar(200) | `contact.phone` | `silver.customer.phone` | (not shown: personal data) |
| `address_city` | nvarchar(200) | `address.city` | `silver.customer.city` | `Atlanta` |
| `address_state` | nvarchar(200) | `address.state` | `silver.customer.state` | `Mn` |
| `loyalty_tier` | nvarchar(200) | `loyalty_tier` | `silver.customer.loyalty_tier` | `' Bronze '` |
| `updated_at` | nvarchar(200) | `updated_at` | `silver.customer.updated_at_source` | `2026-11-28T16:07:55` |

## bronze.pos_sales

`pos_sales`, `sales_history_yyyymmdd_yyyymmdd.csv` on Day 0, then `sales_yyyymmdd.csv`.

- **Grain:** one row per line of the file.
- **Key:** `file_id` + `source_row_num`.
- With the provided data: 170,464 rows in 8 files.

| Column | Type | In the file | Cleaned into | Example as delivered |
| --- | --- | --- | --- | --- |
| `order_id` | nvarchar(200) | `order_id` | `silver.sales_line.order_id` | `SO00074885` |
| `line_number` | nvarchar(200) | `line_number` | `silver.sales_line.line_number` | `1` |
| `order_date` | nvarchar(200) | `order_date` | `silver.sales_line.order_date` | `28/11/2026` |
| `store_code` | nvarchar(200) | `store_code` | `silver.sales_line.store_code` | `' STR004 '` |
| `customer_id` | nvarchar(200) | `customer_id` | `silver.sales_line.customer_id` | `''` (a walk-in sale) |
| `product_sku` | nvarchar(200) | `product_sku` | `silver.sales_line.product_sku` | `SKU-10136` |
| `quantity` | nvarchar(200) | `quantity` | `silver.sales_line.quantity` | `-1` (rejected) |
| `unit_price` | nvarchar(200) | `unit_price` | `silver.sales_line.unit_price` | `$3.31` |
| `discount_pct` | nvarchar(200) | `discount_pct` | `silver.sales_line.discount_pct` | `''` (no discount) |
| `payment_method` | nvarchar(200) | `payment_method` | `silver.sales_line.payment_method` | `CARD` |

## bronze.returns

`returns`, `returns_history_yyyymmdd.json` on Day 0, then `returns_yyyymmdd.json`.

- **Grain:** one row per return in the file.
- **Key:** `file_id` + `source_row_num`.
- With the provided data: 3,380 rows in 8 files.

| Column | Type | In the file | Cleaned into | Example as delivered |
| --- | --- | --- | --- | --- |
| `return_id` | nvarchar(200) | `return_id` | `silver.return_line.return_id` | `RT2026113000062` |
| `order_id` | nvarchar(200) | `order_id` | `silver.return_line.order_id` | `SO00073271` |
| `line_number` | nvarchar(200) | `line_number` | `silver.return_line.line_number` | `3` |
| `return_date` | nvarchar(200) | `return_date` | `silver.return_line.return_date` | `yesterday` (rejected) |
| `quantity` | nvarchar(200) | `quantity` | `silver.return_line.quantity` | `1` |
| `reason` | nvarchar(400) | `reason` | `silver.return_line.reason` | `not as described` |

# Audit: what happened in every run

What ran, which files came in, which rows were rejected, and whether the numbers add up. Built by
`sql/audit/010_audit_tables.sql` (Task 5, ADR 0003). For daily use, read the views instead: `audit.v_run_log`,
`audit.v_run_summary` and `audit.v_dq_error`, with example queries in [sql/README.md](../sql/README.md). How the tables
connect is in [data_model.md](data_model.md).

The examples are from the run of 2026-12-01 (run 5), unless the table says something else.

## audit.etl_run

The runs. Written by `src/brightmart/audit.py`.

- **Grain:** one row per run: one business date, one reprocessed file or one rebuilt month.
- **Key:** `run_id`, a number given by the database.
- A run that is stopped half-way stays RUNNING; the next run marks it FAILED (ADR 0007).

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `run_id` | int | no | Number of the run. | 5 |
| `as_of_date` | date | no | Business date of the run. For REPROCESS: the landing date of the file. For REBUILD: the first day of the month. | 2026-12-01 |
| `trigger_type` | varchar(20) | no | Who started it: AGENT (the 06:15 job), MANUAL (by hand) or TEST. | MANUAL |
| `status` | varchar(20) | no | RUNNING, SUCCEEDED or FAILED. | SUCCEEDED |
| `started_at` | datetime2(3) | no | Start time. | 2026-12-28 20:15:49.878 |
| `finished_at` | datetime2(3) | yes | End time; empty while it runs. | 2026-12-28 20:15:50.924 |
| `host_name` | nvarchar(128) | no | Computer that ran it. | (the computer's name) |
| `message` | nvarchar(4000) | yes | What the run did, or why it failed. | 3 files: 3 LOADED (323 rows); silver: 3 load(s), 295 rows written; ... |
| `run_type` | varchar(20) | no | DAILY (a business date), REPROCESS (one file again) or REBUILD (one month of gold again). | DAILY |

## audit.file_log

The files. It is also what stops a file from being loaded twice (ADR 0003).

- **Grain:** one row per file each time a run finds it in Landing.
- **Key:** `file_id`, a number given by the database. A `file_hash` can be LOADED only once.
- A file that could not even be opened has no row here: see the step `bronze` in `audit.step_log`.

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `file_id` | int | no | Number of the file. Bronze and silver rows carry it. | 18 |
| `run_id` | int | no | The run that processed it. | 5 |
| `source_name` | varchar(50) | no | Source = name of its Landing folder. | pos_sales |
| `file_name` | nvarchar(260) | no | File name as delivered. | sales_20261201.csv |
| `relative_path` | nvarchar(400) | no | Path below Landing (and below Archive or Rejected later). | pos_sales\2026\12\01\sales_20261201.csv |
| `landing_date` | date | no | Business date, from the folder. | 2026-12-01 |
| `file_hash` | char(64) | no | SHA-256 of the content: the same hash = the same file, whatever its name. | 594765eb... |
| `file_size_bytes` | bigint | no | Size. | 13174 |
| `status` | varchar(20) | no | STARTED, LOADED, REJECTED (wrong name, unreadable or wrong columns), SKIPPED_DUPLICATE (content loaded before) or FAILED. | LOADED |
| `rows_read` | int | yes | Data rows in the file, all sheets or tables together; empty when it was not read. | 198 |
| `reject_reason` | nvarchar(1000) | yes | Why it was REJECTED or FAILED; empty otherwise. | (empty) |
| `schema_drift` | nvarchar(4000) | yes | Columns the contract does not know, as JSON: `{"sales":["channel"]}`; empty when there are none. | (empty) |
| `duplicate_of_file_id` | int | yes | For SKIPPED_DUPLICATE: the file with the same content that was loaded; empty otherwise. | (empty) |
| `started_at` | datetime2(3) | no | When the run started with it. | 2026-12-28 20:15:49.929 |
| `finished_at` | datetime2(3) | yes | When the run was done with it. | 2026-12-28 20:15:49.937 |

## audit.step_log

The steps inside a run (Task 65).

- **Grain:** one row per step of a run. Loading a file is one step per file.
- **Key:** `step_id`, a number given by the database.
- The order of the steps, and which step waits for which, is in [failure_containment.md](failure_containment.md).

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `step_id` | int | no | Number of the step. | 84 |
| `run_id` | int | no | The run. | 5 |
| `step_name` | varchar(100) | no | `discover`, `bronze`, `silver <bronze table>`, `gold <table>` or `check <name>`; recovery runs have a few more. | silver pos_sales |
| `source_name` | varchar(50) | yes | Source; empty for a step that is not about one source. | pos_sales |
| `file_id` | int | yes | File; empty for a step that is not about one file. | 18 |
| `status` | varchar(20) | no | RUNNING, SUCCEEDED, FAILED or SKIPPED (it waited for a step that failed, or the file was a duplicate or rejected). | SUCCEEDED |
| `rows_affected` | int | yes | Rows written. For `discover`: files found. For a `check`: differences found. | 188 |
| `started_at` | datetime2(3) | no | Start time. | 2026-12-28 20:15:49.985 |
| `finished_at` | datetime2(3) | yes | End time; empty while it runs. | 2026-12-28 20:15:50.051 |
| `error_message` | nvarchar(4000) | yes | Why it failed or was skipped; empty otherwise. | (empty) |

## audit.dq_rule

The list of row rules. Filled by `sql/silver/207_reject_rules.sql` and `208_warning_rules.sql`, not by a run.

- **Grain:** one row per rule.
- **Key:** `rule_code`.
- 71 rules: 68 reject, 3 warn. All of them are explained in [dq_rules.md](dq_rules.md).

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `rule_code` | varchar(50) | no | Name of the rule. | SALES_DATE_INVALID |
| `source_name` | varchar(50) | no | Source it belongs to. | pos_sales |
| `column_name` | varchar(128) | no | Bronze column it looks at. | order_date |
| `severity` | varchar(10) | no | REJECT: the row is not loaded. WARN: the row is loaded and reported. | REJECT |
| `description` | nvarchar(400) | no | The rule in words. | Order date is not a valid YYYY-MM-DD, DD/MM/YYYY or YYYYMMDD date |

## audit.dq_error

The rows that broke a rule (Task 21, ADR 0014).

- **Grain:** one row per rule broken by a bronze row. A row that breaks two rules is here twice.
- **Key:** `dq_error_id`, a number given by the database.
- The whole row is in `bronze.<table_name>` at `file_id` + `source_row_num`. `audit.v_dq_error` adds the file name and the rule in words.
- With the provided data: 2,101 findings: 2,040 rejects on 2,036 rows, and 61 warnings.

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `dq_error_id` | bigint | no | Number of the finding. | 2031 |
| `run_id` | int | no | The run that checked the row. | 5 |
| `file_id` | int | no | The file the row came from. | 18 |
| `table_name` | varchar(128) | no | Bronze table, without the schema. | pos_sales |
| `source_row_num` | int | no | Row in that table of the file. | 4 |
| `rule_code` | varchar(50) | no | The rule it broke (`audit.dq_rule`). | SALES_PRODUCT_ORPHAN |
| `column_name` | varchar(128) | no | Bronze column with the problem. | product_sku |
| `bad_value` | nvarchar(400) | yes | The value as delivered; empty when nothing was sent. | SKU-12345 |
| `severity` | varchar(10) | no | REJECT (not loaded) or WARN (loaded). | REJECT |
| `logged_at` | datetime2(3) | no | When it was found. | 2026-12-28 20:15:50.012 |

## audit.dq_score

The data-quality score (Task 24, ADR 0017). Written by `audit.usp_score_run`.

- **Grain:** one row per source per run, for the sources that sent something.
- **Key:** `run_id` + `source_name`.
- **Score** = (rows_checked − rows_rejected − 0.5 × rows_warned) ÷ rows_checked. 0 when every file of the source was rejected.
- A score below the threshold sends an alert. It does not fail the run.

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `run_id` | int | no | The run. | 5 |
| `source_name` | varchar(50) | no | Source. | returns |
| `rows_checked` | int | no | Rows received, without the rows that wait for the next run. | 86 |
| `rows_rejected` | int | no | Rows rejected. A row with two broken rules counts once. | 14 |
| `rows_warned` | int | no | Rows loaded with a warning. | 0 |
| `files_rejected` | int | no | Whole files rejected. | 0 |
| `score` | decimal(5,4) | no | The score, 0 to 1. | 0.8372 |
| `threshold` | decimal(5,4) | no | Alert threshold in this run (setting `DQ_SCORE_ALERT_THRESHOLD`). | 0.9500 |
| `is_below_threshold` | bit, computed | no | 1 when score < threshold. | 1 |
| `computed_at` | datetime2(3) | no | When it was worked out. | 2026-12-28 20:15:50.697 |

## audit.silver_load

The counts of every silver load (Task 23, ADR 0016). Written with the rows themselves, in one transaction.

- **Grain:** one row per run, file and bronze table.
- **Key:** `run_id` + `file_id` + `table_name`.
- **Always true** (CHECK): received = rejected + duplicate + outdated + inserted + updated.
- A loaded file without a row here still waits for silver: the next run picks it up (ADR 0029).

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `run_id` | int | no | The run that loaded the file into silver. | 5 |
| `file_id` | int | no | The file. | 18 |
| `table_name` | varchar(128) | no | Bronze table, without the schema. | pos_sales |
| `rows_received` | int | no | Rows of the file in that bronze table. | 198 |
| `rows_rejected` | int | no | Rows that broke at least one REJECT rule. | 9 |
| `rows_warned` | int | no | Rows loaded with a warning. They are also in one of the next four counts. | 0 |
| `rows_duplicate` | int | no | Rows with the same values as the row that was kept, or as the row silver already had. | 1 |
| `rows_outdated` | int | no | Rows older than what silver has: a later landing date wins. | 0 |
| `rows_inserted` | int | no | New keys. | 184 |
| `rows_updated` | int | no | Corrections of a key that was there. | 4 |
| `rows_late_loaded` | int | no | Returns of an older file, rejected then, loaded now because their sale arrived. Not part of the sum. | 0 |
| `loaded_at` | datetime2(3) | no | When the load was done. | 2026-12-28 20:15:50.051 |

## audit.reconciliation

The balance of every source (Task 23, ADR 0016). Written by `audit.usp_reconcile_run`.

- **Grain:** one row per source per run, for the sources that sent something.
- **Key:** `run_id` + `source_name`.
- **Balance:** received = rejected + duplicates removed + inserted + updated + waiting. A difference fails the run.

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `run_id` | int | no | The run. | 5 |
| `source_name` | varchar(50) | no | Source. | pos_sales |
| `files_loaded` | int | no | Files loaded. | 1 |
| `files_rejected` | int | no | Whole files rejected (their rows never reach bronze). | 0 |
| `files_skipped` | int | no | Files skipped: content loaded before. | 0 |
| `rows_received` | int | no | Rows in bronze for the files of this run. | 198 |
| `rows_rejected` | int | no | Rows rejected. | 9 |
| `rows_duplicate` | int | no | Rows with values that were there already. | 1 |
| `rows_outdated` | int | no | Rows older than what silver has. | 0 |
| `duplicates_removed` | int, computed | no | rows_duplicate + rows_outdated. | 1 |
| `rows_inserted` | int | no | New keys. | 184 |
| `rows_updated` | int | no | Corrections. | 4 |
| `rows_warned` | int | no | Rows loaded with a warning. They are also in the counts above. | 0 |
| `rows_late_loaded` | int | no | Returns rejected by an earlier run and loaded by this one. Not part of the sum. | 0 |
| `rows_waiting` | int | no | Rows in bronze whose silver load failed or was skipped. The next run loads them (ADR 0033). | 0 |
| `rows_unexplained` | int, computed | no | What is left over: must be 0. | 0 |
| `is_balanced` | bit, computed | no | 1 when nothing is left over. | 1 |
| `computed_at` | datetime2(3) | no | When it was worked out. | 2026-12-28 20:15:50.686 |

## audit.gold_reconciliation

Gold compared with silver, to the cent (Task 34, ADR 0027). Written by `audit.usp_reconcile_gold`.

- **Grain:** one row per check per run. There are 9 checks, and each compares the whole warehouse, not only the run's rows.
- **Key:** `run_id` + `check_name`.
- **Checks:** `sales_lines`, `sales_quantity`, `sales_net_sales`, `sales_walk_in_net_sales`, `sales_lines_not_matching`, `returns_lines`, `returns_quantity`, `returns_returned_value`, `returns_lines_not_matching`. A difference fails the run.

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `run_id` | int | no | The run. | 5 |
| `check_name` | varchar(50) | no | The check. | sales_net_sales |
| `silver_value` | decimal(18,2) | no | Value in silver. | 4957171.59 |
| `gold_value` | decimal(18,2) | no | Value in gold. | 4957171.59 |
| `difference` | decimal(19,2), computed | no | gold − silver. | 0.00 |
| `is_balanced` | bit, computed | no | 1 when they are equal. | 1 |
| `checked_at` | datetime2(3) | no | When it was checked. | 2026-12-28 20:15:50.916 |

## audit.watermark

How far each incremental load of gold has read (Task 33, ADR 0026).

- **Grain:** one row per incremental load: `gold.fact_sales`, `gold.fact_returns`, `gold.dim_customer`.
- **Key:** `process_name`.
- The load reads the silver rows with a `run_id` above `last_run_id`. Without a row it reads everything.

| Column | Type | Empty? | Meaning | Example (after the last run, 2026-12-04) |
| --- | --- | --- | --- | --- |
| `process_name` | varchar(100) | no | The load. | gold.fact_sales |
| `last_run_id` | int | no | The last run it has loaded. | 8 |
| `last_landing_date` | date | no | Business date of that run. | 2026-12-04 |
| `rows_read` | int | no | Silver rows the last load read. | 329 |
| `updated_at` | datetime2(3) | no | When the mark was moved. | 2026-12-28 20:15:53.189 |

## audit.alert_log

The alert e-mails (Task 37, ADR 0032). Written by `src/brightmart/alerts.py`.

- **Grain:** one row per alert of a run, sent or not.
- **Key:** `alert_id`, a number given by the database.
- A run that could not start (SQL Server down) also sends an e-mail, but it cannot write a row here.

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `alert_id` | int | no | Number of the alert. | 4 |
| `run_id` | int | no | The run it is about. | 5 |
| `as_of_date` | date | no | Business date of the run. | 2026-12-01 |
| `alert_type` | varchar(20) | no | RUN_FAILED, FILE_MISSING or DQ_SCORE_LOW. | DQ_SCORE_LOW |
| `subject` | nvarchar(400) | no | Subject of the e-mail. | Low data-quality score for 2026-12-01 (run 5): returns 0.8372 (threshold 0.95) |
| `body` | nvarchar(4000) | no | Text of the e-mail. | Business date 2026-12-01 (run 5): data-quality score below the threshold 0.95. ... |
| `recipients` | nvarchar(400) | no | Who it was for (setting `ALERT_TO`). | (the addresses in the setting) |
| `status` | varchar(20) | no | SENT, FAILED (the mail server did not take it) or NOT_SENT (`ALERT_TO` is empty). | SENT |
| `error` | nvarchar(1000) | yes | Why it was not sent; empty when SENT. | (empty) |
| `created_at` | datetime2(3) | no | When it was raised. | 2026-12-28 20:15:50.962 |

## audit.expected_file

When each source must send its file (Task 69, ADR 0037). Do not change it by hand: every run copies it again
from `config/contracts/<source>.yaml`.

- **Grain:** one row per source.
- **Key:** `source_name`.
- Today crm_customers, pos_sales and returns are `daily`; store_master and erp_products are `on_change`.

| Column | Type | Empty? | Meaning | Example |
| --- | --- | --- | --- | --- |
| `source_name` | varchar(50) | no | Source. | pos_sales |
| `arrival` | varchar(10) | no | `daily`: every date. `weekly`: on fixed weekdays. `on_change`: only when something changed. | daily |
| `weekdays` | varchar(13) | yes | Weekdays for `weekly`, 1 = Monday: `1,4` is Monday and Thursday; empty otherwise. | (empty) |
| `due_minutes` | int | no | Minutes from 00:00 of the business date until the file must be loaded: 1860 = the next day at 07:00. | 1860 |
| `changed_at` | datetime2(3) | no | When the row last changed. | 2026-12-28 20:14:17.300 |
