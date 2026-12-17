# 0011. Dates: exactly three formats, day first, everything else rejected

- Status: Proposed
- Date: 2026-12-16

## Context

The brief defines what a valid date is (metric definitions and data-quality table, requirement 3.1):
"The three valid formats (YYYY-MM-DD, DD/MM/YYYY and YYYYMMDD, so 03/11/2026 is 3 November) read
correctly; the rest rejected", with `2026-02-30` and `N/A` as examples. The real data (`Docs/data_profile.md`,
checked again for this task over all 28 files):

| Column | Valid | Rejected |
| --- | --- | --- |
| `pos_sales.order_date` | 161,299 `YYYY-MM-DD`, 5,178 `DD/MM/YYYY`, 3,309 `YYYYMMDD` | 678: `12-03-26` ×140, `2026-02-30` ×139, `N/A` ×134, empty ×133, `31/31/2026` ×132 |
| `returns.return_date` | 3,373 `YYYY-MM-DD` | 7: `yesterday` |
| `store_master.open_date` | 20 `YYYY-MM-DD`, 5 `DD/MM/YYYY` | none |
| `crm_customers.updated_at` | 2,768 `YYYY-MM-DDTHH:MM:SS` | none |

434 slash dates such as `05/06/2025` could be read either way; in 647 others the day is above 12, which
confirms day first.

The parser must also give the same answer on every machine. `CONVERT(date, '03/11/2026')` without a style
follows the session's `SET DATEFORMAT` / `SET LANGUAGE`, so a SQL Agent job and an SSMS session could read
the same text as 3 November and as 11 March.

## Options considered

1. **How lenient.**
   - (a) Accept anything SQL Server can convert (`TRY_CAST`).
   - (b) Also accept near misses: one-digit day/month (`3/11/2026`), `2026/11/03`, 2-digit years.
   - (c) Exactly the three formats, digit for digit.
2. **Slash dates with day ≤ 12.** (a) Guess from other rows of the same file; (b) always day first, as
   the brief says.
3. **How to convert.** (a) Split into parts and use `DATEFROMPARTS`; (b) check the shape with `LIKE`, then
   `TRY_CONVERT` with an explicit style (23, 103, 112).
4. **Where.** (a) In each load procedure; (b) one function used by the clean views (as in ADR 0010).

## Decision

1. **Exactly three formats** (option 1c): `YYYY-MM-DD`, `DD/MM/YYYY`, `YYYYMMDD`, with two-digit day and
   month and a four-digit year. Spaces around the value are removed first (`fn_clean_text`). Everything
   else is NULL, so the row can be rejected:
   - `N/A`, `yesterday`, empty;
   - `12-03-26` (2-digit year, order unknown);
   - `3/11/2026`, `2026/11/03`;
   - a timestamp where a date is expected;
   - impossible days (`2026-02-30`, `31/31/2026`, 29 February in a non-leap year).
2. **Slash dates are always day first** (2b). The brief says so, and the data confirms it.
3. **`LIKE` shape check + `TRY_CONVERT` with an explicit style** (3b), in `silver.fn_parse_date`.
   - The shape check uses a binary collation, so `[0-9]` means the ASCII digits only (full-width digits
     are not dates).
   - The style makes the result independent of `SET DATEFORMAT` and `SET LANGUAGE`.
   - `TRY_CONVERT` returns NULL for an impossible day instead of failing the load.
4. **CRM `updated_at`** is a timestamp, not a business date: one format only, ISO 8601 to the second
   (`silver.fn_parse_timestamp`, style 126).
5. **One inline table-valued function each, used by the clean views** (4b). `order_date`, `return_date`,
   `open_date` and `updated_at_source` are now typed columns there, with the same names as in the silver
   tables.

## Consequences

- A date is read the same way on every machine and session; an e2e test runs the parser under
  `SET DATEFORMAT mdy`, `ydm`, `us_english` and `British`.
- The 685 bad dates in the data come out as NULL and are rejected (with the raw value) by Tasks 19/21;
  the rest of the file still loads.
- A sender that switches to another format (for example `11/03/2026` meant as March 11, or one-digit
  days) sees those rows rejected rather than misread. That is deliberate: a wrong date in a report is
  worse than a visible reject.
- The parser checks that a date exists, not that it is plausible (an order dated 2099 parses). Whether
  such dates are rejected is a separate business rule, not a format rule.
