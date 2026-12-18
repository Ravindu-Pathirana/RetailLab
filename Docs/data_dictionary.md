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
| `product_key` | int | Surrogate key of the version. Fact tables store this. | 146 |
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
