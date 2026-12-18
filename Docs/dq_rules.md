# Data-quality rules catalogue

What happens to a bad value or a bad row, for every source (brief 3.1 and 3.2: "every bad row is either
corrected by a documented rule or rejected; no row disappears silently").

There are three outcomes:

| Outcome | What happens | Where it is recorded |
| --- | --- | --- |
| **Corrected** | A messy but readable value is cleaned to the standard form, and the row loads | The cleaning rules below (ADR 0010, 0011) |
| **Warning** (`WARN`) | The row loads, flagged: a value the brief lets it miss is empty | `audit.dq_error`, severity `WARN` (ADR 0013) |
| **Rejected** (`REJECT`) | The row does not load; the rest of the file still does | `audit.dq_error`, severity `REJECT` (ADR 0012) |

Every rule a row breaks is logged in `audit.dq_error` by `silver.usp_log_row_rules`, one row per rule broken.
Each finding has the rule, the bronze column, the raw value as delivered, the source file, the bronze table
and the row number (ADR 0014). The whole row stays in `bronze.<table_name>`. To read the findings, query
`audit.v_dq_error` (examples in [`sql/README.md`](../sql/README.md)).

## Corrected by cleaning (row loads)

- **Spaces:** spaces, tabs, line breaks and non-breaking spaces around a value are removed. A value that is
  only spaces counts as empty.
- **Codes and states** are put in upper case: `str001`, `" STR001 "` → `STR001`; `ca` → `CA`.
- **Standard values:** every known spelling is mapped to one standard value (`silver.standard_value`):
  - payment method: `Card`, `Cash`, `Mobile Wallet`, `Gift Card`;
  - loyalty tier: `Bronze`, `Silver`, `Gold`, `Platinum`;
  - region: `North`, `South`, `East`, `West`;
  - return reason: `Damaged`, `Expired`, `Wrong item`, `Changed mind`, `Not as described`;
  - Is Active: `TRUE/YES/Y/1` → 1, `FALSE/NO/N/0` → 0.
- **Amounts:** one leading `$` is dropped (`$12.50` → 12.50). More than 2 decimals, or anything else that is
  not a number, is not guessed: it is rejected.
- **Dates:** exactly three formats are read: `YYYY-MM-DD`, `DD/MM/YYYY` (slash dates are always day first)
  and `YYYYMMDD`. CRM `updated_at` must be ISO `YYYY-MM-DDTHH:MM:SS`. Anything else is rejected.
- **Empty discount** means no discount: it becomes 0.
- **E-mails** are stored in lower case.
- **Kept on purpose, not flagged:**
  - an empty `customer_id` on a sale (a walk-in sale);
  - a `customer_id` the CRM hasn't sent yet (a late-arriving customer, linked in gold when it arrives).

## Rules

Rule families are the same for every column:
- `_MISSING`: nothing was sent;
- `_INVALID` / `_UNKNOWN`: something was sent, but it can't be read, is out of range, is too long, or isn't a
  known code;
- `_NOT_POSITIVE`: quantity is zero or negative;
- `_ORPHAN`: the store, product, category or sale line it points at doesn't exist;
- `_EXCEEDS_SOLD`: the accepted returns of a sale line together are more than was sold.

The tables below are the seed of `audit.dq_rule` (`sql/silver/207_reject_rules.sql` and
`208_warning_rules.sql`); `tests/unit/test_dq_error.py` keeps them in step.

### store_master

| Rule | Bronze column | Severity | Meaning |
| --- | --- | --- | --- |
| `STORE_CODE_MISSING` | `store_code` | REJECT | Store code is empty |
| `STORE_CODE_INVALID` | `store_code` | REJECT | Store code is longer than 20 characters |
| `STORE_NAME_MISSING` | `store_name` | REJECT | Store name is empty |
| `STORE_NAME_INVALID` | `store_name` | REJECT | Store name is longer than 200 characters |
| `STORE_STATE_MISSING` | `state` | REJECT | Store state is empty |
| `STORE_STATE_INVALID` | `state` | REJECT | Store state is not two letters |
| `STORE_REGION_MISSING` | `region` | REJECT | Store region is empty |
| `STORE_REGION_UNKNOWN` | `region` | REJECT | Store region is not North, South, East or West |
| `STORE_OPEN_DATE_MISSING` | `open_date` | REJECT | Store open date is empty |
| `STORE_OPEN_DATE_INVALID` | `open_date` | REJECT | Store open date is not a valid YYYY-MM-DD, DD/MM/YYYY or YYYYMMDD date |
| `STORE_CITY_MISSING` | `city` | WARN | Store city is empty; the store is loaded without a city |

### erp_products

| Rule | Bronze column | Severity | Meaning |
| --- | --- | --- | --- |
| `CATEGORY_CODE_MISSING` | `category_code` | REJECT | Category code is empty |
| `CATEGORY_CODE_INVALID` | `category_code` | REJECT | Category code is longer than 20 characters |
| `CATEGORY_NAME_MISSING` | `category_name` | REJECT | Category name is empty |
| `CATEGORY_NAME_INVALID` | `category_name` | REJECT | Category name is longer than 200 characters |
| `CATEGORY_DEPARTMENT_MISSING` | `department` | REJECT | Category department is empty |
| `PRODUCT_SKU_MISSING` | `sku` | REJECT | SKU is empty |
| `PRODUCT_SKU_INVALID` | `sku` | REJECT | SKU is longer than 20 characters |
| `PRODUCT_NAME_MISSING` | `product_name` | REJECT | Product name is empty |
| `PRODUCT_NAME_INVALID` | `product_name` | REJECT | Product name is longer than 200 characters |
| `PRODUCT_CATEGORY_MISSING` | `category_code` | REJECT | Product category code is empty |
| `PRODUCT_CATEGORY_ORPHAN` | `category_code` | REJECT | Product category code is not a known category |
| `PRODUCT_COST_MISSING` | `unit_cost` | REJECT | Unit cost is empty |
| `PRODUCT_COST_INVALID` | `unit_cost` | REJECT | Unit cost is not an amount (number, optional leading $, at most 2 decimals, not negative) |
| `PRODUCT_PRICE_MISSING` | `list_price` | REJECT | List price is empty |
| `PRODUCT_PRICE_INVALID` | `list_price` | REJECT | List price is not an amount (number, optional leading $, at most 2 decimals, not negative) |
| `PRODUCT_ACTIVE_MISSING` | `is_active` | REJECT | Is Active is empty |
| `PRODUCT_ACTIVE_UNKNOWN` | `is_active` | REJECT | Is Active is not one of TRUE/YES/Y/1 or FALSE/NO/N/0 |

### crm_customers

| Rule | Bronze column | Severity | Meaning |
| --- | --- | --- | --- |
| `CUSTOMER_ID_MISSING` | `customer_id` | REJECT | Customer id is empty |
| `CUSTOMER_ID_INVALID` | `customer_id` | REJECT | Customer id is longer than 20 characters |
| `CUSTOMER_FIRST_NAME_MISSING` | `name_first` | REJECT | First name is empty |
| `CUSTOMER_LAST_NAME_MISSING` | `name_last` | REJECT | Last name is empty |
| `CUSTOMER_EMAIL_INVALID` | `contact_email` | REJECT | E-mail is longer than 320 characters |
| `CUSTOMER_PHONE_INVALID` | `contact_phone` | REJECT | Phone is longer than 30 characters |
| `CUSTOMER_STATE_INVALID` | `address_state` | REJECT | State is given but is not two letters |
| `CUSTOMER_TIER_MISSING` | `loyalty_tier` | REJECT | Loyalty tier is empty |
| `CUSTOMER_TIER_UNKNOWN` | `loyalty_tier` | REJECT | Loyalty tier is not Bronze, Silver, Gold or Platinum |
| `CUSTOMER_UPDATED_AT_MISSING` | `updated_at` | REJECT | updated_at is empty |
| `CUSTOMER_UPDATED_AT_INVALID` | `updated_at` | REJECT | updated_at is not a YYYY-MM-DDTHH:MM:SS timestamp |
| `CUSTOMER_CITY_MISSING` | `address_city` | WARN | Customer city is empty; the customer is loaded without a city |

### pos_sales

| Rule | Bronze column | Severity | Meaning |
| --- | --- | --- | --- |
| `SALES_ORDER_ID_MISSING` | `order_id` | REJECT | Order id is empty |
| `SALES_ORDER_ID_INVALID` | `order_id` | REJECT | Order id is longer than 20 characters |
| `SALES_LINE_NUMBER_INVALID` | `line_number` | REJECT | Line number is empty, not a whole number, or not positive |
| `SALES_DATE_MISSING` | `order_date` | REJECT | Order date is empty |
| `SALES_DATE_INVALID` | `order_date` | REJECT | Order date is not a valid YYYY-MM-DD, DD/MM/YYYY or YYYYMMDD date |
| `SALES_STORE_MISSING` | `store_code` | REJECT | Store code is empty |
| `SALES_STORE_ORPHAN` | `store_code` | REJECT | Store code is not a known store |
| `SALES_CUSTOMER_INVALID` | `customer_id` | REJECT | Customer id is longer than 20 characters (an empty one is a walk-in sale and is kept) |
| `SALES_PRODUCT_MISSING` | `product_sku` | REJECT | Product SKU is empty |
| `SALES_PRODUCT_ORPHAN` | `product_sku` | REJECT | Product SKU is not a known product |
| `SALES_QTY_MISSING` | `quantity` | REJECT | Quantity is empty |
| `SALES_QTY_INVALID` | `quantity` | REJECT | Quantity is not a whole number |
| `SALES_QTY_NOT_POSITIVE` | `quantity` | REJECT | Quantity is zero or negative |
| `SALES_PRICE_MISSING` | `unit_price` | REJECT | Unit price is empty |
| `SALES_PRICE_INVALID` | `unit_price` | REJECT | Unit price is not an amount (number, optional leading $, at most 2 decimals, not negative) |
| `SALES_DISCOUNT_INVALID` | `discount_pct` | REJECT | Discount is not a number between 0 and 1 (an empty one means no discount) |
| `SALES_PAYMENT_MISSING` | `payment_method` | REJECT | Payment method is empty |
| `SALES_PAYMENT_UNKNOWN` | `payment_method` | REJECT | Payment method is not Card, Cash, Mobile Wallet or Gift Card |

### returns

| Rule | Bronze column | Severity | Meaning |
| --- | --- | --- | --- |
| `RETURN_ID_MISSING` | `return_id` | REJECT | Return id is empty |
| `RETURN_ID_INVALID` | `return_id` | REJECT | Return id is longer than 20 characters |
| `RETURN_ORDER_MISSING` | `order_id` | REJECT | Order id of the returned sale is empty |
| `RETURN_LINE_NUMBER_INVALID` | `line_number` | REJECT | Line number of the returned sale is empty, not a whole number, or not positive |
| `RETURN_ORDER_ORPHAN` | `order_id` | REJECT | The returned sale line (order id + line number) is not a known sale |
| `RETURN_DATE_MISSING` | `return_date` | REJECT | Return date is empty |
| `RETURN_DATE_INVALID` | `return_date` | REJECT | Return date is not a valid YYYY-MM-DD, DD/MM/YYYY or YYYYMMDD date |
| `RETURN_QTY_MISSING` | `quantity` | REJECT | Returned quantity is empty |
| `RETURN_QTY_INVALID` | `quantity` | REJECT | Returned quantity is not a whole number |
| `RETURN_QTY_NOT_POSITIVE` | `quantity` | REJECT | Returned quantity is zero or negative |
| `RETURN_QTY_EXCEEDS_SOLD` | `quantity` | REJECT | This return and the accepted returns of the same sale line together are more than was sold |
| `RETURN_REASON_UNKNOWN` | `reason` | REJECT | Reason is given but is not one of the five standard reasons |
| `RETURN_REASON_MISSING` | `reason` | WARN | Return reason is empty; the return is loaded without a reason |

## How the rules are tested

| Test file | What it proves | Runs |
| --- | --- | --- |
| `tests/unit/test_cleaning_rules.py`, `test_date_parser.py`, `test_reject_rules.py`, `test_warning_rules.py`, `test_dq_error.py` | The SQL is written as designed: every standard value is allowed by silver, every rule is in the catalogue and applied exactly once, the three date formats with explicit styles | CI, every push |
| `tests/unit/test_rule_coverage.py` | Every rule of the catalogue has a behaviour case, and every value in the table below is tested | CI, every push |
| `tests/e2e/test_cleaning_rules.py`, `test_date_parser.py` | Each cleaning function and each date format, value by value | locally, `pytest -m e2e` |
| `tests/e2e/test_reject_rules.py`, `test_warning_rules.py` | Each of the 68 reject rules and 3 warnings: a row that breaks it, and rows that must not | locally |
| `tests/e2e/test_data_profile_cases.py` | Each messy value of the data profile, through the real silver load (below) | locally |
| `tests/e2e/test_silver_load.py` | Duplicates removed, corrections, latest landing date wins | locally |
| `tests/e2e/test_row_rules_real_data.py` | The 28 real files: every count of rejects, warnings and loaded rows | locally, with the dataset |

### Messy values from the data profile

Each value below was found in the real files (`Docs/data_profile.md`). It is one case in
`tests/e2e/test_data_profile_cases.py`: one bronze row, loaded by `silver.usp_load_table`, then silver and
`audit.dq_error` are checked.

| Source | Finding | Values from the profile | Outcome |
| --- | --- | --- | --- |
| store_master | state mixed case or spaces | `ny`, `Wa`, `Or`, `fl`, ` MN `, ` CO ` | loads, upper case and trimmed |
| store_master | region spaces | ` East `, ` West ` | loads as `East`, `West` |
| store_master | open_date in two formats | `2016-03-11`, `19/10/2021` | loads as a date (19 Oct 2021) |
| store_master | store renamed | `BrightMart Atlanta Midtown` | loads; the latest file wins (`test_silver_load.py`) |
| erp_products | SKU mixed case or spaces | `sku-10001`, `Sku-10001`, ` SKU-10001 ` | loads as `SKU-10001` |
| erp_products | unknown category | `XXX` | rejected: `PRODUCT_CATEGORY_ORPHAN` |
| erp_products | price with `$`, cost as text | `$3.31`, `1.20` | loads as numbers |
| erp_products | Is Active spellings | `TRUE`, `1`, `Yes`, `Y`, `y`, `0`, `N` | loads as 1 or 0 |
| crm_customers | e-mail upper case | `LINDSEY.LEE877@GMAIL.COM` | loads in lower case |
| crm_customers | city null | `None` | loads, warning `CUSTOMER_CITY_MISSING` |
| crm_customers | state mixed case or spaces | `or`, `Mn`, `fl`, ` OR ` | loads, upper case and trimmed |
| crm_customers | loyalty tier spellings | `BRONZE`, `bronze`, ` Bronze ` | loads as `Bronze` |
| crm_customers | updated_at | `2026-11-28T16:07:55` | loads as a timestamp |
| pos_sales | order_date formats | `2026-11-28`, `20261128`, `28/11/2026`, `05/06/2025` | loads as a date; a slash date is day first (5 June) |
| pos_sales | bad order_date | `12-03-26`, `N/A`, `2026-02-30`, `31/31/2026` | rejected: `SALES_DATE_INVALID` |
| pos_sales | empty order_date | `""` | rejected: `SALES_DATE_MISSING` |
| pos_sales | store_code spaces or case | ` STR004 `, `str012`, `Str010` | loads, upper case and trimmed |
| pos_sales | unknown store | `STR099` | rejected: `SALES_STORE_ORPHAN` |
| pos_sales | walk-in sale, customer not sent yet | `""`, `C000769` | loads (kept on purpose) |
| pos_sales | unknown product | `SKU-99999`, `SKU-12345`, `SKU-00000` | rejected: `SALES_PRODUCT_ORPHAN` |
| pos_sales | quantity empty or negative | `""`, `-1` | rejected: `SALES_QTY_MISSING`, `SALES_QTY_NOT_POSITIVE` |
| pos_sales | unit price with `$` | `$3.31` | loads as 3.31 |
| pos_sales | unit price empty | `""` | rejected: `SALES_PRICE_MISSING` |
| pos_sales | discount empty, `0`, `0.00` | `""`, `0`, `0.00` | loads as 0 |
| pos_sales | payment spellings | `card`, `CARD`, ` Card ` | loads as `Card` |
| returns | three return_id formats | `RTH00001`, `RT2026112800001`, `RT202611289001` | loads, id kept as sent |
| returns | unknown order | `SO99999999` | rejected: `RETURN_ORDER_ORPHAN` |
| returns | date `yesterday` | `yesterday` | rejected: `RETURN_DATE_INVALID` |
| returns | more units than sold | `2` | rejected: `RETURN_QTY_EXCEEDS_SOLD` |
| returns | reason spellings | `damaged`, `DAMAGED`, ` Damaged `, `Wrong Item` | loads as `Damaged`, `Wrong item` |
| returns | reason null | `None` | loads, warning `RETURN_REASON_MISSING` |

Exact duplicate rows (SKU-10001 twice, 1,683 sales rows) and a customer sent twice are in
`tests/e2e/test_silver_load.py` (one row kept, the rest counted as duplicates).
