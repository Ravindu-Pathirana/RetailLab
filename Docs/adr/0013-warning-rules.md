# 0013. Warning rules: the row loads, flagged; only rows that load are warned

- Status: Accepted
- Date: 2026-12-17

## Context

The brief's data-quality table (requirement 3.1) asks for a third outcome, besides "loaded" and
"rejected": a **missing city is flagged as a warning**, and the row still loads. Its reconciliation rule
says "rows loaded with a warning count as loaded", and the DQ score (3.4) stores `rows_warned` next to
`rows_rejected` (`audit.dq_score`).

The provided data has only two kinds of empty value that a row can survive:

- `address.city` is `null` in 61 customer records;
- `reason` is `null` in 7 returns.

Every other empty value is already a reject (ADR 0012).

The store file has a `city` column too. Task 19 made an empty store city a reject (`STORE_CITY_MISSING`),
and `silver.store.city` was `NOT NULL`.

## Options considered

1. **Where the warnings live.**
   - (a) In the reject functions, with a severity column on every rule line.
   - (b) Their own functions, `silver.fn_warn_<bronze table>(@file_id)`, with the same columns as the
     reject functions.
2. **Which rows are warned.**
   - (a) Every row with an empty city or reason.
   - (b) Only rows that load, meaning rows that break no reject rule.
3. **Store city.**
   - (a) Keep it a reject.
   - (b) Make it a warning, like customer city.
4. **Which values.**
   - (a) City only.
   - (b) City and return reason.
   - (c) Every optional field (e-mail, phone, state, ...).

## Decision

1. **Separate warning functions** (1b), in `sql/silver/208_warning_rules.sql`, for the three bronze tables
   that have warnings: `store_master`, `crm_customer` and `returns`.
   - The rule codes sit in the same catalogue, `audit.dq_rule`, with severity `WARN`.
   - The load (Task 22) asks for the rejects to decide what loads, and for the warnings to flag it. Both
     have the same shape, so Task 21 can write them to `audit.dq_error` with one `UNION ALL`.
   - The reject functions stay unchanged: "a row with any reject is not loaded" stays true without a
     severity filter.
2. **Only rows that load are warned** (2b). Each warning function leaves out the rows its source's reject
   function reports.
   - A rejected row's rejects already say why it isn't in silver.
   - "Warned" always means "loaded, but flagged", so `rows_warned` and the reconciliation count each row
     once.
   - In the data this matters: the 7 returns without a reason are the 7 dated `yesterday`, which are
     rejected, so they don't also show up as warnings.
3. **Store city becomes a warning** (3b), so "missing city" means the same for every source.
   - Rejecting a store would make every sale of that store an orphan, so a missing address detail would
     throw away a store's whole day of sales.
   - `silver.store.city` now allows NULL, and its `row_hash` spells a missing city `~`, as
     `silver.customer` does. An upgrade block in `200_silver_tables.sql` changes existing databases.
   - The rule code `STORE_CITY_MISSING` is kept; the 208 MERGE changes its severity from REJECT to WARN.
4. **City and return reason** (4b).
   - An empty return reason doesn't make the return wrong; the report shows it as "no reason".
   - A reason that is given but unknown is still a reject (`RETURN_REASON_UNKNOWN`).
   - Other optional fields (e-mail, phone, customer state) are never empty in the data, and the brief
     doesn't mention them, so they stay plain optional columns with no warning.

| Rule | Source | Column |
| --- | --- | --- |
| `STORE_CITY_MISSING` | store_master | city |
| `CUSTOMER_CITY_MISSING` | crm_customers | address_city |
| `RETURN_REASON_MISSING` | returns | reason |

## Consequences

Real data, all 28 files checked day by day:

| Rule | Rows |
| --- | --- |
| `CUSTOMER_CITY_MISSING` | 61 |
| `STORE_CITY_MISSING` | 0 |
| `RETURN_REASON_MISSING` | 0 (the 7 are rejected for their date) |

The reject counts of ADR 0012 don't change (no store lacks a city).

- Like the reject functions, the warning functions read silver as it is when they run: the
  "is this row rejected?" check includes the orphan lookups. So the load must ask for a file's rejects and
  warnings **before** it writes that file to silver. After the write, a return would count its own
  quantity as an earlier return.
- A warning costs a little: each warning function runs its source's reject function once more.
  Customer, store and return files are small (the biggest is the 2,500-customer full load).
- A new warning means one line in a warning function and one row in the 208 seed. The unit test checks
  that every warned column allows NULL in silver.

## Later changes

- [ADR 0014](0014-dq-error-logging.md): Rejects and warnings are written per table, not with one `UNION ALL`: that
  was 4 times slower.
