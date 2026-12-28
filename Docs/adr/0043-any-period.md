# 0043. Month to date and year to date end on the last chosen day with sales

- Status: Proposed
- Date: 2026-12-27

## Context

Brief 7.3: "Year-over-year, month-to-date and year-to-date figures work for any period selected." Year-over-year
exists since [ADR 0042](0042-report-pages.md). "To date" needs an end day, and two things make it hard to find:

- The calendar goes on to the end of next year. The standard `TOTALMTD` with nothing chosen looks at December 2027
  and shows blank.
- A reader can choose anything: a year, a quarter, a few weeks, only Mondays, a future year.

## Options considered

1. **Today's date as the end.** Wrong for every past period, and blank when a load is late.
2. **The last day the chosen store sold something.** Stores would then be compared up to different days.
3. **The last chosen day that has sales anywhere in the company.**

For the measures:

1. **A calculation group**: one "MTD" item that works on every measure. Less text, but it is one more thing to choose
   in each visual, and it switches off quick sums in the report.
2. **Six plain measures** for net sales, the figure the COO asks about.

## Decision

Option 3 and six plain measures. The calculated column `'Date'[In sales period]` marks the days from the first to the
last sale of the company. It is worked out at refresh, so a slicer or a region role cannot move it.

- `Figures up to`: the last chosen day in that period. The page shows it, so the reader knows where "to date" ends.
- `Net sales MTD` / `Net sales YTD`: from the 1st of that day's month, or 1 January, up to that day. Days before the
  chosen period count too: 10 February to 20 May gives 1 to 20 May, and 1 January to 20 May.
- `... last year` and `... YoY %`: the measures of ADR 0042 on the same days, so they are like for like as well.

## Consequences

- A future period, or one before the history, shows blank and not a wrong number.
- 28 February 2025 is a month end, so it is compared with all of February 2024, 29 days. The monthly figures of page 1
  do the same.
- Year to date 2024 is compared from 29 November only: the history starts on 29 November 2023.
- "Last year" means the same dates. With only Mondays chosen, YoY compares them with Sundays or Tuesdays of the year
  before, so a weekday is not a good choice for YoY. MTD and YTD always count every day.
- Gross margin or orders to date need their own measures. If many are asked for, a calculation group is the better way.
- Tests: on the real data all six figures equal a day-by-day sum of the SQL figures, for each of the 1,102 days with
  sales, for the company and for each region.
