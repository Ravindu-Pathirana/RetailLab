<#
.SYNOPSIS
    Builds the BrightMart database from the scripts in sql\, in order. Works on an empty server.
.DESCRIPTION
    Creates the database if it is missing, then runs every script. Safe to run again: it adds what is missing
    and changes no data. It never empties an existing database: drop the database first for a clean rebuild.
.PARAMETER User
    SQL Server login, for a server without Windows sign-in. Empty (the default) means Windows sign-in.
    The password is read from the environment variable SQLCMDPASSWORD, or asked for once. It is never a
    parameter, because a command line is visible to others and is kept in the history.
.EXAMPLE
    .\scripts\build_database.ps1 -Server localhost -Database RetailDW
.EXAMPLE
    .\scripts\build_database.ps1 -Server sql01 -Database RetailDW -User brightmart
.NOTES
    Needs sqlcmd (installed with SQL Server, or `winget install Microsoft.Sqlcmd`), and the right to create a
    database. QUOTED_IDENTIFIER is ON (-I, needed for filtered indexes).
#>
param(
    [string]$Server = "localhost",
    [string]$Database = "RetailDW",
    [string]$User = ""
)
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$sqlDir = Join-Path $repo "sql"

if (-not (Get-Command sqlcmd -ErrorAction SilentlyContinue)) {
    throw "sqlcmd was not found. Install it with: winget install Microsoft.Sqlcmd, then open a new window."
}

$signIn = @("-E")
$askedPassword = $false
if ($User) {
    $signIn = @("-U", $User)
    if (-not $env:SQLCMDPASSWORD) {
        $secure = Read-Host "Password for $User on $Server" -AsSecureString
        $env:SQLCMDPASSWORD = (New-Object System.Net.NetworkCredential("", $secure)).Password
        $askedPassword = $true
    }
}

try {
    Write-Host "Creating database $Database on $Server (if missing)..."
    sqlcmd -S $Server @signIn -C -I -b -d master -v DatabaseName=$Database `
        -i (Join-Path $sqlDir "00_setup\000_create_database.sql")
    if ($LASTEXITCODE -ne 0) {
        throw "Could not create $Database on $Server. Check the server name, the sign-in and the right to create a database."
    }

    $folders = @("00_setup", "audit", "bronze", "silver", "gold")
    foreach ($folder in $folders) {
        Get-ChildItem (Join-Path $sqlDir $folder) -Filter *.sql |
            Where-Object { $_.Name -ne "000_create_database.sql" } |
            Sort-Object Name |
            ForEach-Object {
                Write-Host "  $folder\$($_.Name)"
                sqlcmd -S $Server @signIn -C -I -b -d $Database -i $_.FullName
                if ($LASTEXITCODE -ne 0) { throw "Failed: $($_.FullName)" }
            }
    }
    Write-Host "Done."
}
finally {
    if ($askedPassword) { Remove-Item Env:SQLCMDPASSWORD -ErrorAction SilentlyContinue }
}
