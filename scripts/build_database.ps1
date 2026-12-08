<#
.SYNOPSIS
    Rebuilds the BrightMart database from the scripts in sql\, in order.
.EXAMPLE
    .\scripts\build_database.ps1 -Server localhost -Database RetailDW
.NOTES
    Needs sqlcmd (installed with SQL Server, or `winget install Microsoft.Sqlcmd`).
    Uses Windows authentication (-E) and QUOTED_IDENTIFIER ON (-I, needed for filtered indexes).
    Every script must be safe to run twice.
#>
param(
    [string]$Server = "localhost",
    [string]$Database = "RetailDW"
)
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$sqlDir = Join-Path $repo "sql"

Write-Host "Creating database $Database on $Server (if missing)..."
sqlcmd -S $Server -E -C -I -b -d master -v DatabaseName=$Database `
    -i (Join-Path $sqlDir "00_setup\000_create_database.sql")
if ($LASTEXITCODE -ne 0) { throw "Database creation failed" }

$folders = @("00_setup", "audit", "bronze", "silver", "gold")
foreach ($folder in $folders) {
    Get-ChildItem (Join-Path $sqlDir $folder) -Filter *.sql |
        Where-Object { $_.Name -ne "000_create_database.sql" } |
        Sort-Object Name |
        ForEach-Object {
            Write-Host "  $folder\$($_.Name)"
            sqlcmd -S $Server -E -C -I -b -d $Database -i $_.FullName
            if ($LASTEXITCODE -ne 0) { throw "Failed: $($_.FullName)" }
        }
}
Write-Host "Done."
