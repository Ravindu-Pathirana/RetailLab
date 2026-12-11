# Data Profile – Landing Zone

Source folder: `data/Landing/` · Profiled on 2026-12-08 · Files cover 2026-11-27 → 2026-12-04

> **Note on opening CSVs in Excel:** Excel re-formats dates when it opens a CSV (e.g. `2017-04-01` is shown as `4/1/2017`) and shows `#####` when a column is too narrow. These are **display effects, not problems in the data**. All findings below were taken from the raw file text.

---

## store_master (.csv)

Files: `stores_20261127.csv` (12 rows), `stores_20261130.csv` (13 rows). Each file is a full snapshot of all stores.

| Column     | What it means            | Problems I found |
|------------|--------------------------|------------------|
| store_code | Unique ID of the store (`STR001`) | none – all `STR` + 3 digits, no duplicates |
| store_name | Display name of the store | none in format, but the name can change between files: STR005 `BrightMart Atlanta` → `BrightMart Atlanta Midtown` (30 Nov) |
| city       | US city of the store     | none |
| state      | US state, 2 letters      | mixed case (`ny`, `Wa`, `Or`, `fl`); spaces around values (` MN `, ` CO `) |
| region     | Sales region (North / South / East / West) | spaces around values (` East `, ` West `) |
| open_date  | Date the store opened    | two formats: `2016-03-11` (YYYY-MM-DD) and `19/10/2021` (DD/MM/YYYY). The same store can use a different format in each file (STR003, STR007, STR009) |

Special notes:
- **New store:** STR013 Denver (CO, West) appears only in the 30 Nov file, open_date `2026-11-30`. But **62 sales rows for STR013** exist, so the sales data refers to a store the 27 Nov master doesn't have yet.
- Problems change from file to file (e.g. `ny` is fixed on 30 Nov but `FL` becomes `fl`), so cleaning rules must be applied to every file, not fixed once.

---

## erp_products (.xlsx)

Files: `products_20261127.xlsx`, `products_20261129.xlsx`. Each has two sheets: **Products** and **Categories**. Every cell is stored as text, numbers included.

### Products sheet (146 rows on 27 Nov, 147 rows on 29 Nov)

| Column        | What it means                 | Problems I found |
|---------------|-------------------------------|------------------|
| SKU           | Product code (`SKU-10001`)    | mixed case (`sku-…`, `Sku-…`); spaces around values (` SKU-… `); **SKU-10001 appears twice** (an exact duplicate row) in the 27 Nov file |
| Product Name  | Name of the product           | not unique: some names are shared by different SKUs (e.g. `Northfield Popcorn Small`, `Kiwa Bananas Small`) |
| Category Code | Code that links to the Categories sheet | `XXX` (1 row, 27 Nov) is not in the Categories sheet, so it is an unknown or missing category |
| Unit Cost     | What the product costs the business | stored as text, not a number |
| List Price    | Selling price                 | some values start with `$` (`$3.31`); stored as text |
| Is Active     | Is the product still sold?    | many ways to say "yes": `TRUE`, `1`, `Yes`, `Y`, `y`. 29 Nov file adds "no" values: `0`, `N` |

### Categories sheet (8 rows)

| Column        | What it means                        | Problems I found |
|---------------|--------------------------------------|------------------|
| Category Code | Category code used in the Products sheet | none – 8 unique codes (BEV, SNK, DAI, BAK, PRD, HHC, PCR, ELE) |
| Category Name | Name of the category                 | none |
| Department    | Department the category belongs to   | none (5 departments; several categories share one) |

---

## pos_sales (.csv)

Files: one history file `sales_history_20231129_20261127.csv` (168,831 rows, 29 Nov 2023 → 27 Nov 2026) plus 7 daily files (28 Nov → 4 Dec, ~150–320 rows each). One row = one line of an order.

| Column         | What it means                     | Problems I found |
|----------------|-----------------------------------|------------------|
| order_id       | ID of the order (`SO00074722`)    | not unique by itself, since one order has many lines (expected) |
| line_number    | Line within the order (1–5)       | `order_id` + `line_number` should be unique, but there are **1,683 exact duplicate rows** (1,671 in history, 2 in 28 Nov, …) |
| order_date     | Date of the sale                  | many formats: `2026-11-28`, `20261128`, `28/11/2026` (DD/MM/YYYY), `12-03-26` (2-digit year, unclear order); text `N/A` (134 rows); empty (133 rows); impossible dates `2026-02-30`, `31/31/2026`. 434 slash dates like `05/06/2025` could be read as either DD/MM or MM/DD. Day > 12 in 647 of them confirms DD/MM |
| store_code     | Store where the sale happened     | spaces (` STR004 `), mixed case (`str012`, `Str010`); `STR099` (2 rows) does not exist in store_master |
| customer_id    | Customer who bought (`C000769`)   | empty in ~15% of rows (25,013 in history), probably walk-in / non-loyalty customers; 17 IDs are not in the 27 Nov customer full load (they arrive later in a delta file) |
| product_sku    | Product sold                      | `SKU-99999`, `SKU-12345`, `SKU-00000` (4 rows) don't exist in erp_products |
| quantity       | Number of units sold              | empty in 576 rows; **negative values `-1` in 318 rows** (refunds recorded as sales?) |
| unit_price     | Price per unit at the time of sale | some values start with `$` (~5,000 rows); empty in 351 rows |
| discount_pct   | Discount as a fraction (0.05 = 5%) | empty in ~25% of rows (probably means "no discount"); `0` and `0.00` both used |
| payment_method | How the customer paid (Card, Cash, Mobile Wallet, Gift Card) | same value written many ways: `Card` / `card` / `CARD` / ` Card `. 16 spellings for 4 real values |

---

## returns (.json)

Files: `returns_history_20261127.json` (2,786 rows) plus 7 daily files. Each file is a list of flat records (no nesting).

| Column      | What it means                          | Problems I found |
|-------------|----------------------------------------|------------------|
| return_id   | Unique ID of the return                | no duplicates, but **3 ID formats**: `RTH00001` (history), `RT2026112800001` (daily), `RT202611289001` (21 rows, one digit shorter) |
| order_id    | The sale order being returned          | `SO99999999` (7 rows) is not in pos_sales, so these are orphan returns |
| line_number | The order line being returned          | stored as a number (OK); 65 sale lines are returned more than once |
| return_date | Date of the return                     | text `yesterday` instead of a date (7 rows) |
| quantity    | Units returned                         | stored as a number (OK); 14 returns have **more units than were sold** on that line |
| reason      | Why the customer returned the item     | 5 real reasons written 23 ways: case (`damaged`, `DAMAGED`, `Wrong Item`) and spaces (` Damaged `); `null` in 7 rows |

---

## crm_customers (.json)

Files: `customers_20261127.json` is a **FULL** load (2,501 records). The other 7 files are **DELTA** loads (only new or changed customers, 32–44 each). The JSON is nested: each file has a header (`extract_type`, `extract_date`, `record_count`) and a `customers` list, and each customer has boxes inside it (`name`, `contact`, `address`).

| Column        | What it means                      | Problems I found |
|---------------|------------------------------------|------------------|
| customer_id   | Unique ID of the customer (`C000001`) | 1 duplicate inside the FULL file. Across files the same ID repeats because deltas update existing customers (175 updates, 92 new customers), which is expected but means the latest record must win |
| name.first    | First name                         | none |
| name.last     | Last name                          | none |
| contact.email | Email address                      | 158 emails are all UPPER CASE (`LINDSEY.LEE877@GMAIL.COM`); 1 email shared by two customers in the FULL file |
| contact.phone | Phone number `(350) 534-9419`      | none in format (all one pattern) |
| address.city  | City of the customer               | `null` in 61 records |
| address.state | US state, 2 letters                | mixed case (`or`, `Mn`, `fl`) and spaces (` OR `) in ~200 records |
| loyalty_tier  | Bronze / Silver / Gold / Platinum  | case and spaces: `BRONZE`, `bronze`, ` Bronze `. 16 spellings for 4 real values |
| updated_at    | When the record last changed (`2026-11-28T16:07:55`) | none – one consistent format |

The header `record_count` matches the actual number of records in every file ✅

---

## Cross-file checks (IDs that should match)

| Check | Result |
|-------|--------|
| Sales store_code → store_master | `STR099` not found (2 rows). STR013 only exists from the 30 Nov store file |
| Sales product_sku → erp_products | `SKU-99999`, `SKU-12345`, `SKU-00000` not found (4 rows) |
| Products Category Code → Categories | `XXX` not found (1 row) |
| Sales customer_id → crm_customers | all found once delta files are included |
| Returns order_id + line_number → pos_sales | `SO99999999` not found (7 rows) |
| Returns quantity ≤ sold quantity | 14 returns exceed the quantity sold |

## Contracts vs. the real files (issue #4)

Checked on 2026-12-11 against `README_DATA.md` and `config/contracts/*.yaml`: all **28 files** match their
contract — file name pattern, required columns (CRM nested fields `name{first,last}`, `contact{email,phone}`,
`address{city,state}`), and the row counts listed in `README_DATA.md`. No extra columns, no missing ones,
`record_count` in every CRM file equals the number of customers. The automated version is
`tests/unit/test_contracts_match_data.py` (runs locally against `DATA_ROOT`, skipped in CI where there is no data).

## Common cleaning rules this suggests

1. **Trim spaces** and **make upper case** on codes: store_code, state, SKU, category code.
2. **Standardise text categories** (payment_method, reason, loyalty_tier, region) to one spelling.
3. **Convert dates** to one format (YYYY-MM-DD); treat `/` dates as DD/MM/YYYY; send `N/A`, `yesterday`, empty and impossible dates to a reject / quarantine table.
4. **Strip `$`** from prices and convert to numbers.
5. **Map Is Active** values: `TRUE/1/Yes/Y/y` → true, `0/N` → false.
6. **Remove exact duplicate rows**; for customers keep the latest `updated_at`.
7. **Flag orphan IDs** (unknown store / SKU / order / category) instead of silently dropping them.
8. Decide with the business what **negative quantities**, **empty discount** and **empty customer_id** mean.
