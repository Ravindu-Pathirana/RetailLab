-- gold.dim_date: the calendar of the star schema (Task 26, requirement 4.1, ADR 0019).
--
-- Grain: one row per calendar day. Key: date_key = yyyymmdd as an int (20261127), so a fact row's date key
-- can be read without a join and sorts in date order.
--
-- Range: whole calendar years, from 1 January of the year of the earliest sale or return in silver to
-- 31 December of the year after the latest one (or after the as-of date, if that is later). With the provided
-- data that is 2023-01-01 .. 2027-12-31 (1,826 days). Whole years and no gaps, because Power BI's
-- time-intelligence functions (year-to-date, same period last year) need a date table that is "marked" as one:
-- one row per day, no gaps, covering every date in the facts.
--
-- Rows are only ever added: gold.usp_load_dim_date (called by the build, and by the gold load of each run)
-- extends the calendar when older history or a new year arrives; it never deletes or changes a day.
--
-- Every value is computed from the date alone, without DATENAME, FORMAT or DATEPART(weekday): those depend on
-- the session's language and SET DATEFIRST, so the same build could give 'lundi' or Sunday = 1.
-- Weeks are ISO 8601: Monday is day 1, week 1 is the week with the year's first Thursday.

IF OBJECT_ID(N'gold.dim_date') IS NULL
CREATE TABLE gold.dim_date (
    date_key               int         NOT NULL,  -- yyyymmdd, e.g. 20261127
    calendar_date          date        NOT NULL,
    year                   smallint    NOT NULL,  -- 2026
    quarter                tinyint     NOT NULL,  -- 1-4
    quarter_name           char(2)     NOT NULL,  -- Q4
    year_quarter           char(7)     NOT NULL,  -- 2026 Q4
    month                  tinyint     NOT NULL,  -- 1-12
    month_name             varchar(9)  NOT NULL,  -- November
    month_short            char(3)     NOT NULL,  -- Nov
    year_month             int         NOT NULL,  -- 202611 (sort key for year_month_name)
    year_month_name        char(8)     NOT NULL,  -- Nov 2026
    month_start_date       date        NOT NULL,
    month_end_date         date        NOT NULL,
    day_of_month           tinyint     NOT NULL,  -- 1-31
    day_of_year            smallint    NOT NULL,  -- 1-366
    day_of_week            tinyint     NOT NULL,  -- ISO: 1 = Monday .. 7 = Sunday (sort key for day_name)
    day_name               varchar(9)  NOT NULL,  -- Friday
    day_short              char(3)     NOT NULL,  -- Fri
    is_weekend             bit         NOT NULL,  -- Saturday or Sunday
    iso_week               tinyint     NOT NULL,  -- 1-53
    iso_year               smallint    NOT NULL,  -- the year the ISO week belongs to (2027-01-01 is 2026 W53)
    week_start_date        date        NOT NULL,  -- the Monday of the week
    same_weekday_last_year date        NOT NULL,  -- 364 days (52 weeks) back: the same weekday a year ago
    CONSTRAINT PK_gold_dim_date PRIMARY KEY CLUSTERED (date_key),
    CONSTRAINT UQ_gold_dim_date_calendar_date UNIQUE (calendar_date),
    CONSTRAINT CK_gold_dim_date_key CHECK (
        date_key = YEAR(calendar_date) * 10000 + MONTH(calendar_date) * 100 + DAY(calendar_date))
);
GO

-- Adds every missing day of the whole calendar years from @date_from to @date_to, and of any years between
-- them and the days already in the table, so the calendar never has a gap. Existing days are not touched.
CREATE OR ALTER PROCEDURE gold.usp_fill_dim_date
    @date_from  date,
    @date_to    date,
    @rows_added int = NULL OUTPUT
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    IF @date_from IS NULL OR @date_to IS NULL OR @date_from > @date_to
        THROW 50061, N'gold.usp_fill_dim_date: @date_from and @date_to must be dates, @date_from first.', 1;

    -- widen to the days already there (no gap), then to whole years
    SELECT @date_from = DATEFROMPARTS(YEAR(CASE WHEN MIN(calendar_date) < @date_from
                                               THEN MIN(calendar_date) ELSE @date_from END), 1, 1),
           @date_to   = DATEFROMPARTS(YEAR(CASE WHEN MAX(calendar_date) > @date_to
                                               THEN MAX(calendar_date) ELSE @date_to END), 12, 31)
    FROM gold.dim_date;

    IF DATEDIFF(DAY, @date_from, @date_to) >= 100000  -- the number generator below makes 100,000 days
        THROW 50062, N'gold.usp_fill_dim_date: more than 100,000 days (about 270 years) asked for.', 1;

    WITH digit AS (SELECT n FROM (VALUES (0), (1), (2), (3), (4), (5), (6), (7), (8), (9)) AS v (n)),
    number AS (
        SELECT a.n + 10 * b.n + 100 * c.n + 1000 * d.n + 10000 * e.n AS n
        FROM digit AS a CROSS JOIN digit AS b CROSS JOIN digit AS c CROSS JOIN digit AS d CROSS JOIN digit AS e
    ),
    days AS (
        SELECT DATEADD(DAY, n, @date_from) AS d
        FROM number
        WHERE n <= DATEDIFF(DAY, @date_from, @date_to)
    ),
    parts AS (
        SELECT d, YEAR(d) AS y, MONTH(d) AS m, DAY(d) AS dd, DATEPART(QUARTER, d) AS q,
               -- 1 January 1900 was a Monday, so this is the ISO weekday whatever SET DATEFIRST says
               DATEDIFF(DAY, CAST('19000101' AS date), d) % 7 + 1 AS dow
        FROM days
    )
    INSERT gold.dim_date (
        date_key, calendar_date, year, quarter, quarter_name, year_quarter, month, month_name, month_short,
        year_month, year_month_name, month_start_date, month_end_date, day_of_month, day_of_year,
        day_of_week, day_name, day_short, is_weekend, iso_week, iso_year, week_start_date,
        same_weekday_last_year)
    SELECT
        y * 10000 + m * 100 + dd,
        d,
        y,
        q,
        CONCAT('Q', q),
        CONCAT(y, ' Q', q),
        m,
        CHOOSE(m, 'January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September',
               'October', 'November', 'December'),
        CHOOSE(m, 'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'),
        y * 100 + m,
        CONCAT(CHOOSE(m, 'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'),
               ' ', y),
        DATEFROMPARTS(y, m, 1),
        EOMONTH(d),
        dd,
        DATEPART(DAYOFYEAR, d),
        dow,
        CHOOSE(dow, 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'),
        CHOOSE(dow, 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'),
        CASE WHEN dow >= 6 THEN 1 ELSE 0 END,
        DATEPART(ISO_WEEK, d),                -- ISO_WEEK does not depend on SET DATEFIRST
        YEAR(DATEADD(DAY, 4 - dow, d)),       -- the year of the week's Thursday
        DATEADD(DAY, 1 - dow, d),
        DATEADD(DAY, -364, d)
    FROM parts
    WHERE NOT EXISTS (SELECT 1 FROM gold.dim_date AS x WHERE x.calendar_date = parts.d);

    SET @rows_added = @@ROWCOUNT;
END;
GO

-- Makes the calendar cover every sale and return in silver and the as-of date (default: today), from 1 January
-- of the earliest to 31 December of the year after the latest. Called by the build and by each run's gold load
-- before the facts, so a fact never meets a date the calendar does not have.
CREATE OR ALTER PROCEDURE gold.usp_load_dim_date
    @as_of_date date = NULL,
    @rows_added int  = NULL OUTPUT
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    DECLARE @as_of date = ISNULL(@as_of_date, CAST(SYSDATETIME() AS date));
    DECLARE @first date, @last date;

    SELECT @first = MIN(v.first_date), @last = MAX(v.last_date)
    FROM (
        SELECT MIN(order_date), MAX(order_date) FROM silver.sales_line
        UNION ALL
        SELECT MIN(return_date), MAX(return_date) FROM silver.return_line
        UNION ALL
        SELECT @as_of, @as_of
    ) AS v (first_date, last_date)
    WHERE v.first_date IS NOT NULL;  -- an empty silver table gives NULL: skip it (no ANSI warning)

    DECLARE @to date = DATEFROMPARTS(YEAR(@last) + 1, 12, 31);  -- the rest of this year and all of next
    EXEC gold.usp_fill_dim_date @date_from = @first, @date_to = @to, @rows_added = @rows_added OUTPUT;
END;
GO

EXEC gold.usp_load_dim_date;
GO
