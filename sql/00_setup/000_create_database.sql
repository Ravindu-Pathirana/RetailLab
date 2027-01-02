-- Creates the database if it does not exist, and sets how it stores data. Run against master.
-- sqlcmd variable: $(DatabaseName), default RetailDW (set by build_database.ps1)
--
-- Task 44 (ADR 0040):
--   * SIMPLE recovery: the warehouse is rebuilt from the archived files (reprocess-file, rebuild-month, a
--     replay from Day 0), never restored to a point in time, and there are no log backups; the log only has
--     to hold the biggest open transaction (the 0.5M-row history file).
--   * Files sized for the 0.5M-row data set (the benchmark's database ends at about 850 MB) and grown in
--     256 MB steps, instead of starting at 8 MB and growing 64 MB at a time: fewer growths during a load.
-- Task 58 (ADR 0048): the collation (how text is compared and sorted) is fixed here. Without it the database
-- takes the server's default, and the same scripts could give another warehouse on another server.
-- Re-runnable: an existing database keeps its collation and gets the recovery model and the growth steps;
-- files are only made bigger, never smaller.
IF DB_ID(N'$(DatabaseName)') IS NULL
BEGIN
    DECLARE @sql nvarchar(max) = N'CREATE DATABASE ' + QUOTENAME(N'$(DatabaseName)')
                               + N' COLLATE SQL_Latin1_General_CP1_CI_AS;';
    EXEC (@sql);
END
GO

DECLARE @db sysname = N'$(DatabaseName)', @sql nvarchar(max) = N'';
SET @sql = N'ALTER DATABASE ' + QUOTENAME(@db) + N' SET RECOVERY SIMPLE;';
SELECT @sql += N' ALTER DATABASE ' + QUOTENAME(@db) + N' MODIFY FILE (NAME = ' + QUOTENAME(f.name)
             + IIF(f.size < 1024 * 128, N', SIZE = 1024MB', N'')   -- size is in 8 KB pages: 1 GB each file
             + N', FILEGROWTH = 256MB);'
FROM sys.master_files AS f
WHERE f.database_id = DB_ID(@db) AND f.type_desc IN ('ROWS', 'LOG');
EXEC (@sql);
GO
