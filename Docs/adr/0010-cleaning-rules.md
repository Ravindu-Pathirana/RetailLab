# 0010. Cleaning rules: inline functions, a standard-value table, and one clean view per bronze table

- Status: Accepted
- Date: 2026-12-16

## Context

The brief lists messy values that must end up standardized (requirement 3.1):
"str001, ' STR001 ', ca, gold, CARD; Is Active as Y / Yes / TRUE / 1 / N / No → values standardized"
and "$12.50 price → currency parsed". `Docs/data_profile.md` found the same in the real files:

- codes with spaces and mixed case (` STR004 `, `str012`, `sku-10001`);
- 16 spellings of 4 payment methods, 16 of 4 loyalty tiers, 23 of 5 return reasons;
- regions with spaces;
- `$` in front of about 5,000 prices;
- 7 ways to write Is Active;
- upper-case e-mails;
- `discount_pct` empty on about 25% of sales lines.

The silver tables (ADR 0009) accept only the standard form, enforced by CHECK constraints. The same rules
must also work at 0.5M sales lines (requirement 6), and a value that can't be read must be rejected
with its raw value (Tasks 19 and 21), never guessed.

## Options considered

1. **Where the rules live.**
   - (a) In Python, before bronze. That breaks "bronze = exactly what arrived" (ADR 0005).
   - (b) Written out in each silver load procedure. The same `UPPER(TRIM(...))` would appear dozens of
     times, and the copies could drift apart.
   - (c) SQL functions, called from the views.
2. **Kind of SQL function** (measured on the 168,831-line sales history, by copying the whole clean
   sales view):
   - (a) scalar functions: 14.7 s. SQL Server stopped inlining them once one query held a dozen nested
     calls, and then called them row by row;
   - (b) inline table-valued functions: 4.6 s, the same as writing every expression by hand, with an
     identical checksum.
3. **Standard spellings.**
   - (a) A `CASE` expression per column.
   - (b) A table `silver.standard_value (domain, source_value, standard_value)` keyed on the cleaned
     spelling.
4. **A value that can't be read or isn't known.** (a) Guess (e.g. nearest spelling); (b) return NULL
   and let the reject rules decide.
5. **Where the cleaned rows are visible.** (a) Only inside the load procedures; (b) one view per bronze
   table with every rule applied.

## Decision

1. **Three inline table-valued functions**, used with `CROSS APPLY`:
   - `silver.fn_clean_text`: trims spaces, tabs, line breaks and non-breaking spaces; empty → NULL.
     Text keeps its case.
   - `silver.fn_clean_code`: `fn_clean_text` + upper case, for every code and state.
   - `silver.fn_clean_amount`: `fn_clean_text`, then drops one leading `$` and converts to
     `decimal(12,2)`. More than 2 decimals, a `$` anywhere else, or anything non-numeric → NULL (no
     silent rounding of a price). The sign is kept, so Task 19 can reject a negative amount as
     impossible.
2. **`silver.standard_value`** holds every accepted spelling after `fn_clean_code` (`CARD`, `MOBILE WALLET`,
   `Y`, ...) and its standard value. The values follow the most common spelling in the data:
   - payment method: `Card`, `Cash`, `Mobile Wallet`, `Gift Card`;
   - loyalty tier: `Bronze`, `Silver`, `Gold`, `Platinum`;
   - region: `North`, `South`, `East`, `West`;
   - return reason: `Damaged`, `Expired`, `Wrong item`, `Changed mind`, `Not as described`;
   - Is Active: `1` for TRUE/YES/Y/1, `0` for FALSE/NO/N/0.

   The build script fills it with a `MERGE`, so the script is the single source of truth; a new
   spelling is a new row. A unit test checks that every standard value is allowed by the silver CHECK
   constraint, and that every spelling in the brief and the data profile is mapped.
3. **Unknown or unreadable → NULL, never guessed.** The clean view keeps the row; Tasks 19/21 compare
   the clean column with the raw bronze column and write the reject to `audit.dq_error` with the raw
   value.
4. **Two business decisions:**
   - An empty `discount_pct` means no discount, so it becomes 0 (a quarter of all lines; rejecting them
     would lose real sales). A discount that is given but unreadable stays NULL.
   - E-mails are stored in lower case: they are used case-insensitively, and 158 arrive in upper case.
5. **One view per bronze table, `silver.v_clean_<bronze table>`.** Each view has every bronze row, its
   `file_id`, `source_row_num`, `run_id` and the file's `landing_date`, and the cleaned columns named
   as in silver. Dates stay text (`*_text`) until Task 18 adds the date parser.

## Consequences

- The load procedures (Tasks 18–22) read `silver.v_clean_*`, filter by `file_id`, and only add date
  parsing, reject rules, de-duplication and the `MERGE`. No cleaning code is repeated.
- Every rule can be tested on its own (`SELECT value FROM silver.fn_clean_code(' str001 ')`) and on the
  real data (the e2e test replays the dataset and finds no spelling left unmapped).
- Using a function takes a `CROSS APPLY` per column. It's more verbose than a scalar call, but it
  costs nothing at run time.
- `CREATE OR ALTER` can't change a scalar function into a table-valued one. If these functions ever
  change kind again, the old function must be dropped first.
- A new spelling from a source shows up as a reject in `audit.dq_error` until a row is added to
  `silver.standard_value`, which is a deliberate, reviewed change.

## Later changes

- [ADR 0011](0011-date-format-rule.md): The clean views now give real dates, not text.
- [ADR 0015](0015-silver-load-duplicates-and-corrections.md): The load uses `UPDATE` and `INSERT`, not `MERGE`.
