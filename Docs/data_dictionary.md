# Data dictionary: gold star schema

The tables Power BI reads (through views, see `sql/gold/320_reporting_views.sql`). For each table: its grain
(what one row is), its key, and its columns. `tests/unit/test_data_dictionary.py` checks that every column
of each table below is listed here, and nothing else.

## gold.dim_date

The calendar. Built by `sql/gold/300_dim_date.sql` (Task 26, ADR 0019).

- **Grain:** one row per calendar day.
- **Key:** `date_key` = the date as `yyyymmdd` (an int, e.g. `20261127`). `calendar_date` is unique too.
- **Range:** whole calendar years, from 1 January of the year of the oldest sale or return to 31 December of
  the year after the latest one (or after the as-of date). With the provided data: 2023-01-01 to
  2027-12-31, 1,826 days. No gaps, so Power BI can mark it as the date table.
- **Load:** `gold.usp_load_dim_date [@as_of_date]` adds missing days; it never deletes or changes a day.
- Names are English, whatever the server's language. Weeks are ISO 8601 (Monday is day 1).

| Column | Type | Meaning | Example (2026-11-27) |
| --- | --- | --- | --- |
| `date_key` | int | The day as yyyymmdd. Fact tables store this. | 20261127 |
| `calendar_date` | date | The day. Mark this column as the date in Power BI. | 2026-11-27 |
| `year` | smallint | Calendar year. | 2026 |
| `quarter` | tinyint | Quarter, 1-4. | 4 |
| `quarter_name` | char(2) | Quarter label. | Q4 |
| `year_quarter` | char(7) | Year and quarter label. | 2026 Q4 |
| `month` | tinyint | Month, 1-12. | 11 |
| `month_name` | varchar(9) | Month name. Sort by `month`. | November |
| `month_short` | char(3) | Short month name. Sort by `month`. | Nov |
| `year_month` | int | Year and month as yyyymm. | 202611 |
| `year_month_name` | char(8) | Month label for a time axis. Sort by `year_month`. | Nov 2026 |
| `month_start_date` | date | First day of the month. | 2026-11-01 |
| `month_end_date` | date | Last day of the month. | 2026-11-30 |
| `day_of_month` | tinyint | Day of the month, 1-31. | 27 |
| `day_of_year` | smallint | Day of the year, 1-366. | 331 |
| `day_of_week` | tinyint | ISO weekday: 1 = Monday to 7 = Sunday. | 5 |
| `day_name` | varchar(9) | Weekday name (business question 3). Sort by `day_of_week`. | Friday |
| `day_short` | char(3) | Short weekday name. Sort by `day_of_week`. | Fri |
| `is_weekend` | bit | 1 on Saturday and Sunday. | 0 |
| `iso_week` | tinyint | ISO week number, 1-53. | 48 |
| `iso_year` | smallint | The year the ISO week belongs to (2027-01-01 is in week 53 of 2026). | 2026 |
| `week_start_date` | date | The Monday of the week. | 2026-11-23 |
| `same_weekday_last_year` | date | The day 364 days (52 weeks) before: the same weekday a year ago, for a weekly comparison with last year. | 2025-11-28 |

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

| Column | Type | Meaning | Example |
| --- | --- | --- | --- |
| `store_key` | int | Surrogate key. Fact tables store this. | 5 |
| `store_code` | varchar(20) | Business key from the store master. | STR005 |
| `store_name` | nvarchar(200) | Current store name. | BrightMart Atlanta Midtown |
| `city` | nvarchar(200) | City. Empty when the store master has none (warning `STORE_CITY_MISSING`). | Atlanta |
| `state` | char(2) | US state code. | GA |
| `region` | varchar(10) | North, South, East or West. Regional managers see only their own region. | South |
| `open_date` | date | The day the store opened (business question 6: Denver since its opening day). | 2017-04-01 |
| `source_row_hash` | binary(32) | `silver.store.row_hash` when the row was last copied; used to find changes. | 0x6A1F... |
| `inserted_run_id` | int | The run (`audit.etl_run`) that added the store. | 1 |
| `updated_run_id` | int | The run that last changed it; empty if never changed. | 4 |
| `inserted_at` | datetime2(3) | When the row was added. | 2026-12-18 10:41:07.123 |
| `updated_at` | datetime2(3) | When the row was last changed; empty if never changed. | 2026-12-18 10:41:09.456 |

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

| Column | Type | Meaning | Example (SKU-10038, version 2) |
| --- | --- | --- | --- |
| `product_key` | int | Surrogate key of the version. Fact tables store this. | (a number given by the load) |
| `sku` | varchar(20) | Business key from the ERP. | SKU-10038 |
| `version_number` | int | 1 for the first known version, then 2, 3, ... | 2 |
| `product_name` | nvarchar(200) | Product name (not unique across SKUs). | Silverleaf Whole Milk 2-Pack |
| `category_code` | varchar(20) | Category of this version. | DAI |
| `category_name` | nvarchar(200) | Category name, current (Type 1). | Dairy |
| `department` | nvarchar(200) | Department of the category, current (Type 1). | Fresh |
| `unit_cost` | decimal(10,2) | Cost per unit in this version: cost of sales = quantity × unit cost. | 4.84 |
| `list_price` | decimal(10,2) | List price in this version (sales carry their own unit price). | 7.61 |
| `is_active` | bit | 0 once the ERP marks the product inactive. | 1 |
| `valid_from` | date | First day of this version; 1900-01-01 for version 1. | 2026-11-29 |
| `valid_to` | date | Last day of this version; 9999-12-31 while current. | 9999-12-31 |
| `is_current` | bit | 1 for the version in force now. | 1 |
| `source_row_hash` | binary(32) | `silver.product.row_hash` of this version; used to find changes. | 0x9C04... |
| `inserted_run_id` | int | The run (`audit.etl_run`) that created this version. | 3 |
| `updated_run_id` | int | The run that last changed this row (closed it, or a Type 1 change); empty if never. | |
| `inserted_at` | datetime2(3) | When the row was created. | 2026-12-18 11:02:15.310 |
| `updated_at` | datetime2(3) | When the row was last changed; empty if never. | |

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

| Column | Type | Meaning | Example (C002518) |
| --- | --- | --- | --- |
| `customer_key` | int | Surrogate key of the version. Fact tables store this. -1 = the walk-in member. | (a number given by the load) |
| `customer_id` | varchar(20) | Business key from the CRM. | C002518 |
| `version_number` | int | 1 for the first known version (or the placeholder), then 2, 3, ... | 1 |
| `first_name` | nvarchar(200) | First name, current (Type 1); `Unknown` while inferred. | Nicholas |
| `last_name` | nvarchar(200) | Last name, current (Type 1); `Unknown` while inferred. | Watts |
| `city` | nvarchar(200) | City in this version; empty if the CRM has none (warning `CUSTOMER_CITY_MISSING`) or while inferred. | Atlanta |
| `state` | char(2) | State in this version; empty while inferred. | GA |
| `loyalty_tier` | varchar(10) | Bronze, Silver, Gold or Platinum in this version; `Unknown` while inferred; `Walk-in` for the walk-in member. | Silver |
| `is_inferred` | bit | 1 = seen in a sale, not sent by the CRM yet (placeholder). | 0 (1 on 29 Nov) |
| `valid_from` | date | First day of this version; 1900-01-01 for version 1. | 1900-01-01 |
| `valid_to` | date | Last day of this version; 9999-12-31 while current. | 9999-12-31 |
| `is_current` | bit | 1 for the version in force now. | 1 |
| `source_updated_at` | datetime2(0) | The CRM's `updated_at` of these values; empty while inferred. | 2026-11-29 09:48:53 |
| `inserted_run_id` | int | The run (`audit.etl_run`) that created this row. | 3 |
| `updated_run_id` | int | The run that last changed this row (filled in, closed, renamed); empty if never. | 4 |
| `inserted_at` | datetime2(3) | When the row was created. | 2026-12-18 12:05:41.207 |
| `updated_at` | datetime2(3) | When the row was last changed; empty if never. | 2026-12-18 12:05:43.882 |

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

| Column | Type | Meaning | Example (SO00074885 line 1: a walk-in sale, corrected on 1 Dec) |
| --- | --- | --- | --- |
| `order_id` | varchar(20) | The order (degenerate dimension). Order count = distinct `order_id`. | SO00074885 |
| `line_number` | smallint | Line of the order. | 1 |
| `date_key` | int | Order date → `gold.dim_date`. | 20261130 |
| `store_key` | int | Store → `gold.dim_store`. | the key of STR006 |
| `product_key` | int | Product version valid on the order date → `gold.dim_product`. | the key of SKU-10136 version 2 |
| `customer_key` | int | Customer version valid on the order date → `gold.dim_customer`; -1 (the walk-in member) for walk-in sales. | -1 |
| `is_walk_in` | bit | 1 when the sale has no customer, and then `customer_key` = -1 (walk-in share = walk-in net sales / total). | 1 |
| `payment_method` | varchar(20) | Card, Cash, Mobile Wallet or Gift Card (business question 3). | Card |
| `quantity` | int | Units sold (latest correction). | 5 (4 before the correction) |
| `unit_price` | decimal(10,2) | Price per unit on the sale. | 115.04 |
| `discount_pct` | decimal(5,4) | Discount as a fraction: 0.05 = 5%. | 0.0000 |
| `gross_sales` | decimal(12,2) | quantity × unit_price. | 575.20 |
| `discount_amount` | decimal(12,2) | gross_sales − net_sales. | 0.00 |
| `net_sales` | decimal(12,2) | quantity × unit_price × (1 − discount_pct), rounded to the cent per line, half away from zero. | 575.20 |
| `unit_cost` | decimal(10,2) | Unit cost of the product version valid on the order date. | 81.84 |
| `cost_of_sales` | decimal(12,2) | quantity × unit_cost. | 409.20 |
| `gross_margin` | decimal(12,2) | net_sales − cost_of_sales (gross margin % = gross_margin / net_sales). | 166.00 |
| `is_below_cost` | bit | 1 when net_sales < cost_of_sales ("sold below cost"). | 0 |
| `landing_date` | date | Landing date of the line's latest version in silver. | 2026-12-01 |
| `source_row_hash` | binary(32) | `silver.sales_line.row_hash` when copied; a difference = a correction. | 0x51D2... |
| `inserted_run_id` | int | The run (`audit.etl_run`) that added the line. | 4 |
| `updated_run_id` | int | The run that last corrected it; empty if never. | 5 |
| `inserted_at` | datetime2(3) | When the line was added. | 2026-12-18 13:20:04.117 |
| `updated_at` | datetime2(3) | When the line was last corrected; empty if never. | 2026-12-18 13:20:06.540 |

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

| Column | Type | Meaning | Example (RT2026113000062: 1 of the 2 units of SO00073271 line 3) |
| --- | --- | --- | --- |
| `return_id` | varchar(20) | The return (degenerate dimension). | RT2026113000062 |
| `order_id` | varchar(20) | Order of the returned sale line → `gold.fact_sales`. | SO00073271 |
| `line_number` | smallint | Line of the returned sale. | 3 |
| `date_key` | int | Return date → `gold.dim_date`. | 20261115 |
| `store_key` | int | Store of the sale → `gold.dim_store`. | the key of STR007 |
| `product_key` | int | Product version valid on the order date → `gold.dim_product`. | the key of SKU-10107 |
| `customer_key` | int | Customer version valid on the order date → `gold.dim_customer`; -1 (the walk-in member) for walk-in sales. | the key of C000055 |
| `is_walk_in` | bit | 1 when the returned sale had no customer. | 0 |
| `reason` | varchar(20) | Damaged, Expired, Wrong item, Changed mind or Not as described; empty if not given. | Not as described |
| `quantity` | int | Units returned. | 1 |
| `returned_value` | decimal(12,2) | quantity × the sale line's net sales / its quantity, rounded to the cent, half away from zero. | 19.11 (1 × 38.21 / 2 = 19.105) |
| `landing_date` | date | Landing date of the return's latest version in silver. | 2026-11-30 |
| `source_row_hash` | binary(32) | `silver.return_line.row_hash` when copied; a difference = a correction. | (a SHA-256 hash) |
| `sale_row_hash` | binary(32) | `gold.fact_sales.source_row_hash` of the sale line when copied; a difference = the sale was corrected. | (a SHA-256 hash) |
| `inserted_run_id` | int | The run (`audit.etl_run`) that added the return. | the run of 30 Nov |
| `updated_run_id` | int | The run that last corrected it; empty if never. | (empty) |
| `inserted_at` | datetime2(3) | When the return was added. | the time of that run |
| `updated_at` | datetime2(3) | When the return was last corrected; empty if never. | (empty) |
