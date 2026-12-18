# 0021. Product dimension: SCD Type 2 versions from the landing date, first version open to the past

- Status: Proposed
- Date: 2026-12-18

## Context

Requirement 4.2, "Keep history for products and customers": "Sales before and after a product's price or
category change point to different product versions." The metric definitions add: "Cost of sales = quantity
× Unit Cost of the product version valid on the order date". Priya Raman (category manager) wants margin
by category "including products that moved category".

ADR 0004 chose Type 2 for products and left open: when a version starts, how the first version covers older
sales, and what to do with category attributes.

The brief: "History starts at Day 0: the Day 0 extracts are the first known version of each product and
customer, so sales dated before Day 0 link to that version. Do not invent earlier history."

The data: the ERP sends a full product list on 27 Nov (144 valid products) and 29 Nov. On 29 Nov: 10 list
price changes, 2 products moved from SNK (Snacks) to BAK (Bakery), 2 deactivated, 3 new products. The
source has no "effective from" date, only the file's landing date. Silver keeps the current state per SKU,
with `landing_date` = the landing date of the file that last changed it and a `row_hash` over name, category,
unit cost, list price and active flag (ADR 0009, 0015).

## Options considered

1. **When a new version starts.**
   - (a) On the landing date of the file that brought the change.
   - (b) On the day after it.
   - (c) On the run's date (when the gold load happened).
2. **Which attributes make a version.**
   - (a) All attributes in silver's `row_hash` (name, category, unit cost, list price, active).
   - (b) Only price, cost and category; name and active flag overwrite (Type 1).
3. **The first version of a product.**
   - (a) Valid from its landing date (Day 0 for the first extract).
   - (b) Valid from 1900-01-01, for Day 0 products only.
   - (c) Valid from 1900-01-01 for every product's first version.
4. **Category name and department.**
   - (a) A separate `dim_category` (snowflake).
   - (b) Copied onto each product version, Type 2 with it.
   - (c) Copied onto each product version, Type 1 (overwritten on every version).
5. **Two changes on the same landing date** (a file reprocessed on the same day). (a) Two versions, the
   first valid for zero days. (b) Overwrite the version that started that day.

## Decision

- **1(a), the landing date.** The folder date is the business date (brief), and the extract shows the
  product as it is on that day. Sales of 29 Nov find the 29 Nov price. The old version ends the day before
  (`valid_to = landing_date - 1`), so versions follow each other with no gap and no overlap, and
  `order_date BETWEEN valid_from AND valid_to` finds exactly one. 1(c) would depend on when the job ran.
- **2(a), every attribute silver hashes.** One rule, the same columns as silver's change detection, and the
  name and active flag are history too ("Is this product still sold?" changes what a sale means).
- **3(c), 1900-01-01 for every first version.** Day 0 products cover the three years of history, as the brief
  asks. A product first seen later behaves the same way: a late sale dated before its first file still finds
  it. No version is invented; the first known one is simply open to the past. 3(a) would leave three years
  of sales without a product.
- **4(c), copied and Type 1.** A star (one join from the fact) is simpler for Power BI. A category move is a
  change of `category_code`, so it is Type 2 (option 2a). A category renamed in the ERP is a correction of
  the name, not a move, so it overwrites every version.
- **5(b), overwrite.** Counted as "updated in place".
- **No "unknown product" member.** Silver rejects a sale of an unknown SKU (`SALES_PRODUCT_ORPHAN`) and a
  product of an unknown category (`PRODUCT_CATEGORY_ORPHAN`), and each day's products load before its sales.
- **Incremental and never deleting**, as for stores (ADR 0020): only products whose silver `row_hash`
  differs from the current version's `source_row_hash` are written. A product missing from a later file
  stays (SKU-77777 of 27 Nov was rejected and never sent again; it never reaches gold).
- Integrity in the table: a unique `(sku, version_number)`, a unique `(sku, valid_from)`, at most one current
  version per SKU (filtered unique index), and a CHECK that `is_current` matches `valid_to = 9999-12-31`.

## Consequences

- The gold load must run after each day's silver load (pipeline, Task 67). If it skipped days, two changes
  of one product would collapse into one version dated at the later landing date: silver only keeps the
  latest state. Replays (`run-all`) load day by day, so they are not affected.
- A change of a product's name creates a version; reports that group by name still work, because the name
  is on every version.
- Fact loads must look up the version by order date, never by SKU alone.
- Real data: 144 versions on 27 Nov; on 29 Nov 3 new products and 14 new versions; 161 rows, 147 current.
  Every one of the 166,865 silver sales finds exactly one version (16,197 sales of the 14 changed products
  find version 1, 89 find version 2).
