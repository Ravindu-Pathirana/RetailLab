<#
.SYNOPSIS
    Puts the data folder back to its starting state: Landing restored from the untouched copy,
    Archive and Rejected emptied. For development and demos only.
.DESCRIPTION
    The pipeline itself never deletes files (it moves them to Archive or Rejected). This script is
    the one exception: it deletes the contents of Landing, Archive and Rejected under DATA_ROOT and
    copies Landing back from the untouched copy, then checks every file against MANIFEST.sha256.
    It does not touch the database. To start empty: drop it, then run scripts\build_database.ps1
    (that script only adds what is missing).

    DATA_ROOT comes from the environment or the repo's .env (same rule as the pipeline).
    The untouched copy defaults to the folder next to it: <DATA_ROOT>_original
    (e.g. C:\RetailLab\data -> C:\RetailLab\data_original). Create it once with:
        Copy-Item <DATA_ROOT>\Landing <DATA_ROOT>_original\Landing -Recurse
    and a MANIFEST.sha256 (see README, "Reset the data").
.EXAMPLE
    .\scripts\reset_data.ps1            # asks before deleting anything
.EXAMPLE
    .\scripts\reset_data.ps1 -Force     # no prompt (e.g. before an end-to-end test)
#>
[CmdletBinding()]
param(
    [string]$DataRoot,
    [string]$PristineRoot,
    [switch]$Force
)
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot

if (-not $DataRoot) { $DataRoot = $env:DATA_ROOT }
if (-not $DataRoot) {
    $envFile = Join-Path $repo ".env"
    if (Test-Path $envFile) {
        $line = Get-Content $envFile | Where-Object { $_ -match '^\s*DATA_ROOT\s*=' } | Select-Object -First 1
        if ($line) { $DataRoot = ($line -split '=', 2)[1].Trim().Trim('"') }
    }
}
if (-not $DataRoot) { throw "DATA_ROOT is not set (environment or .env)." }
$DataRoot = $DataRoot.TrimEnd('\')
if (-not $PristineRoot) { $PristineRoot = "${DataRoot}_original" }

$pristineLanding = Join-Path $PristineRoot "Landing"
$manifest = Join-Path $PristineRoot "MANIFEST.sha256"
if (-not (Test-Path $pristineLanding)) { throw "Untouched copy not found: $pristineLanding" }
if (-not (Test-Path $manifest)) { throw "Checksum list not found: $manifest" }
if ((Resolve-Path $PristineRoot).Path -eq (Resolve-Path $DataRoot -ErrorAction SilentlyContinue).Path) {
    throw "DATA_ROOT and the untouched copy are the same folder; refusing."
}

$zones = "Landing", "Archive", "Rejected"
Write-Host "Data root      : $DataRoot"
Write-Host "Untouched copy : $PristineRoot"
foreach ($z in $zones) {
    $p = Join-Path $DataRoot $z
    $n = if (Test-Path $p) { @(Get-ChildItem $p -Recurse -File).Count } else { 0 }
    Write-Host ("  {0,-9} {1} file(s) will be deleted" -f $z, $n)
}
if (-not $Force) {
    $answer = Read-Host "Delete those files and restore Landing from the untouched copy? Type YES to continue"
    if ($answer -ne "YES") { Write-Host "Cancelled. Nothing changed."; exit 1 }
}

foreach ($z in $zones) {
    $p = Join-Path $DataRoot $z
    if (Test-Path $p) { Get-ChildItem $p -Force | Remove-Item -Recurse -Force }
    else { New-Item -ItemType Directory -Path $p | Out-Null }
}
Copy-Item -Path (Join-Path $pristineLanding "*") -Destination (Join-Path $DataRoot "Landing") -Recurse

# Verify every file against the checksum list (lines: "<sha256> *Landing/<path>" or "<sha256>  Landing/<path>")
$bad = 0; $count = 0
foreach ($line in Get-Content $manifest) {
    if ($line -notmatch '^([0-9a-fA-F]{64})\s+\*?(.+)$') { continue }
    $count++
    $file = Join-Path $DataRoot ($Matches[2] -replace '/', '\')
    if (-not (Test-Path $file) -or (Get-FileHash $file -Algorithm SHA256).Hash -ne $Matches[1].ToUpper()) {
        Write-Warning "Mismatch: $file"; $bad++
    }
}
if ($bad -gt 0) { throw "$bad of $count file(s) do not match the checksum list." }
Write-Host "Done: Landing restored ($count files verified), Archive and Rejected empty."
