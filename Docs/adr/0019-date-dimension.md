# 0019. Date dimension: whole years sized from the data, yyyymmdd key, settings-independent values

- Status: Proposed
- Date: 2026-12-18

## Context

Requirement 4.1: "Sales (one row per order line) and returns facts, with date, store, product and customer
dimensions". The date dimension also carries two other requirements:

- business question 3, "how does [average order value] vary by weekday": the weekday must be a column;
- requirement 7.3, "Year-over-year, month-to-date and year-to-date figures work for any period selected":
  Power BI's time-intelligence functions (`TOTALYTD`, `SAMEPERIODLASTYEAR`, `DATESMTD`) only work on a table
  marked as the date table, which needs one row per day, no gaps, and every date the facts use. They also
  give wrong results at the edges when the first or last year is not complete.

Dana Ortiz (COO) wants "one trusted weekly view of sales against last year": a week compared with the same
week a year ago, not with the same calendar dates (those fall on other weekdays).

The data: sales history from 2023-11-29 (three years before Day 0, 2026-11-27), daily sales to 2026-12-04,
returns from 2025-11-29. The 0.5M-row performance test (M5) generates its own history, possibly older. Store
open dates go back to 2016, but they are an attribute of the store, not a fact date.

## Options considered

1. **Key.**
   - (a) A surrogate IDENTITY int.
   - (b) A "smart" int `yyyymmdd` (20261127).
   - (c) The `date` itself.
2. **Range.**
   - (a) Fixed in the script (for example 2020-2030).
   - (b) A setting in `.env`.
   - (c) Sized from the data: the oldest and newest sale or return in silver, and the run's as-of date,
     rounded out to whole calendar years, plus the next year.
3. **Names (month, weekday).**
   - (a) `DATENAME` / `FORMAT`: follow the session language (`vendredi` on a French login).
   - (b) Fixed English lists with `CHOOSE`.
4. **Week.**
   - (a) `DATEPART(weekday)`: follows `SET DATEFIRST` (Sunday = 1 in us_english).
   - (b) ISO 8601: Monday = 1, ISO week and ISO year.
5. **An "unknown date" member** (key -1 or 19000101) for facts without a date.
6. **Holidays and a fiscal calendar.**

## Decision

- **Key: 1(b), `date_key` = `yyyymmdd`.** The usual choice for a date dimension: it is stable across
  rebuilds (an IDENTITY would number days differently if the calendar is filled in another order), it
  sorts in date order, and a fact's date can be read without a join. `calendar_date` is unique too, and is
  the column Power BI marks as the date. A CHECK constraint keeps the two in step.
- **Range: 2(c), sized from the data, whole years, rows only ever added.**
  `gold.usp_load_dim_date @as_of_date` takes 1 January of the year of the oldest silver sale or return to
  31 December of the year after the newest one (or after the as-of date) and calls
  `gold.usp_fill_dim_date`, which also covers any years between the new range and the days already there,
  so there is never a gap. Existing days are never changed or deleted (a fact may point at them). The build
  calls the load, so a fresh database has a calendar (the current and next year); each run's gold load
  (Task 67) calls it again before the facts. With the provided data: 2023-01-01 to 2027-12-31, 1,826 days.
  A fixed range (2a) would silently miss older history from the performance generator; a setting (2b) is
  one more thing to keep right by hand.
- **Names: 3(b)** and **week: 4(b).** Every column is computed from the date alone: the ISO weekday as
  `DATEDIFF(DAY, '19000101', d) % 7 + 1` (1 January 1900 was a Monday), `DATEPART(ISO_WEEK)`, the ISO year
  as the year of the week's Thursday. So the same build gives the same calendar on any server and login.
  `day_of_week` and `month` are the sort keys for the names in Power BI.
- **Last year's week:** `same_weekday_last_year` = the date 364 days (52 weeks) earlier, always the same
  weekday. Calendar YoY uses Power BI's `SAMEPERIODLASTYEAR` on `calendar_date`.
- **No unknown member (5).** Silver rejects every row without a valid date (ADR 0011), so every fact has a
  date. The facts will reference `dim_date` with a foreign key, which catches a missing day at once.
- **No holidays or fiscal calendar (6).** The brief does not ask for them; columns can be added later
  without changing the key.

## Consequences

- `gold.usp_load_dim_date` must run before the facts are loaded in every run (pipeline wiring, Task 67).
- The calendar can only grow. Removing years by hand needs the facts that use them gone first.
- The calendar's length depends on the date the build runs (the current and next year when silver is
  empty); tests compare against relative values.
- Documented in `Docs/data_dictionary.md`; `tests/unit/test_data_dictionary.py` keeps it in step with the
  `CREATE TABLE`, `tests/unit/test_dim_date.py` blocks `DATENAME`, `FORMAT` and `DATEPART(weekday)`, and
  `tests/e2e/test_dim_date.py` checks every column of 2023-2028 against Python's calendar under
  `SET LANGUAGE French; SET DATEFIRST 7`.
