-- Creates the database if it does not exist. Run against master.
-- sqlcmd variable: $(DatabaseName), default RetailDW (set by build_database.ps1)
IF DB_ID(N'$(DatabaseName)') IS NULL
BEGIN
    DECLARE @sql nvarchar(max) = N'CREATE DATABASE ' + QUOTENAME(N'$(DatabaseName)') + N';';
    EXEC (@sql);
END
GO

-- TODO(you): decide on recovery model (SIMPLE is usual for a laptop DW) and file sizes.
