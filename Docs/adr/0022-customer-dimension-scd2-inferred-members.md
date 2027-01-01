# 0022. Customer dimension: SCD Type 2 for tier and address, inferred members for late-arriving customers

- Status: Accepted
- Date: 2026-12-18

## Context

Two requirements meet in the customer dimension:

- 4.2, "Keep history for products and customers": "sales by loyalty tier show the tier at the time of
  purchase". Aisha Khan (CRM and loyalty lead) asks for "sales by loyalty tier as it was at the time of
  purchase".
- 4.4, "Handle late and corrected data": "Once all days are loaded, no sale points to an unknown customer".
  The data problems table: "A customer appears in sales before the CRM sends them: Sale kept, then linked to
  the right customer once they arrive."

ADR 0004 chose Type 2 for customers. It left open the tracked attributes ("email/phone changes probably
Type 1; decide after profiling") and the late-arriving customer ("an inferred member that gets filled in
later, or an 'unknown' key that is re-pointed. See a future ADR"). This is that ADR.

Profiling the 7 CRM deltas (175 records for known customers): 89 change the tier only, 63 city and state,
10 tier and state or city (after cleaning: 98 tier, 63 city and state, 1 tier and city), 13 only have a new
`updated_at`. Names, e-mail and phone never change. `updated_at` falls on the landing date, except 5 records
in the 30 Nov file dated 29 Nov: 5 new customers who already bought on 29 Nov. Silver keeps sales whose
customer is not known yet (no orphan rule for customers, ADR 0012) and walk-in sales (no `customer_id`).

## Options considered

1. **Tracked attributes (Type 2).**
   - (a) All of them.
   - (b) Loyalty tier, city and state; names Type 1.
2. **E-mail and phone.** (a) Copy them to gold, Type 1. (b) Leave them in silver.
3. **When a version starts.**
   - (a) On the landing date of the change, as for products (ADR 0021).
   - (b) On the date of the CRM's `updated_at`.
4. **Late-arriving customer.**
   - (a) One "unknown customer" member (key -1); the fact is re-pointed when the customer arrives.
   - (b) An inferred member per missing `customer_id`, filled in place when the CRM sends it.
   - (c) Reject or hold back the sale until the customer arrives.

## Decision

- **1(b).** The tier is the brief's case; city and state are where a customer lives at the time of purchase
  (customers "moving"). Names have no history to keep: a new spelling is a correction, so it overwrites every
  version (case counts).
- **2(b).** No report question needs e-mail or phone. Keeping personal contact data out of the warehouse that
  Power BI reads means less of it to protect. A change of e-mail or phone alone changes nothing in gold.
- **3(a), the landing date.** The same rule as products. A new version never starts before the day it
  arrives, so a fact row already loaded never needs to move to another version. `updated_at` is kept on the
  version (`source_updated_at`) for tracing. In the data, both dates are the same except for 5 records, and
  those are new customers (option 4), not changes.
- **4(b), inferred members.** The classic answer to late-arriving dimension rows. The sale gets a real key
  the day it loads: a placeholder version 1 (`is_inferred = 1`, name and tier `Unknown`, valid from
  1900-01-01). When the CRM sends the customer, the placeholder is filled in place with the CRM's values and
  becomes a normal version 1 with the same key. So the sale "is linked to the right customer" without
  touching any fact row, and its tier at purchase is the first tier the CRM reports. 4(a) needs an update of
  the fact table and makes "Unknown" sales of different customers look like one customer. 4(c) loses or
  delays sales, against "Sale kept".
- As for products, the first version of every customer is valid from 1900-01-01, so the three years of
  sales before Day 0 find the Day 0 version and a customer first seen in a delta covers its earlier sales.
- Walk-in sales (no `customer_id`) are not late customers and get no placeholder. Task 32 adds their member.
- Integrity: unique `(customer_id, version_number)` and `(customer_id, valid_from)`, one current version per
  customer, `is_current` matches `valid_to`, and a placeholder can only be version 1 from 1900-01-01 with tier
  `Unknown` (CHECK `CK_gold_dim_customer_inferred`).

## Consequences

- The gold load must run every day after silver (Task 67): placeholders are made from the silver sales, and
  skipped days would merge changes, as for products.
- A placeholder that is never filled (a customer the CRM never sends) stays `Unknown`; the report can count
  `is_inferred = 1` as a data-quality signal. With the real data none is left after 30 Nov.
- `usp_load_dim_customer` reads all distinct `customer_id` of silver sales each run (about 0.1 s now). If it
  gets slow at 0.5 million lines (M5), limit it to the run's sales or add an index on
  `silver.sales_line (customer_id)`.
- Real data: 2,500 customers on Day 0; 162 new versions and 92 new customers from the deltas; 5 placeholders
  on 29 Nov filled on 30 Nov with the same keys; 2,754 rows, 2,592 current; every one of the 142,190 sales
  with a customer finds exactly one version.

## Later changes

- [ADR 0025](0025-walk-in-member.md): Walk-in sales have their own member, with key -1.
- [ADR 0026](0026-incremental-watermarks.md): The load reads only the sale lines written since its last run, not
  all of them.
