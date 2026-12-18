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
