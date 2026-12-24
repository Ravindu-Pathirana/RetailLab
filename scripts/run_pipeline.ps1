<#
.SYNOPSIS
    Wrapper the SQL Server Agent job "BrightMart daily pipeline" calls at 06:15 (Task 36, ADR 0031).
    Created by scripts\create_agent_job.sql as a CmdExec step:
    powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File C:\RetailLab\scripts\run_pipeline.ps1
.DESCRIPTION
    Runs  python -m brightmart run --as-of <yesterday> --catch-up --trigger AGENT  with the venv's python.
    --catch-up first runs every earlier date still waiting in Landing (oldest first), so a morning the laptop
    was off is caught up the next morning. One run does the whole day: bronze, silver, gold and the checks,
    each a row in audit.step_log.
    Python's log lines (stderr) are written to stdout too, so the Agent job's step log shows them.
.PARAMETER AsOf
    Business date to process, yyyy-MM-dd. Default: yesterday (the job runs the morning after).
.PARAMETER DataRoot
    Optional: overrides DATA_ROOT from .env for this run only (demo, e2e test).
.PARAMETER Database
    Optional: overrides SQL_DATABASE from .env for this run only (e2e test uses RetailDW_Test).
.NOTES
    The Agent service account (NT Service\SQLSERVERAGENT) needs read/write on DATA_ROOT and permission to run
    the venv's python.exe (verified 2026-12-11). Exit code = the job step's result (non-zero = failed step):
    0 ok, 1 run failed (a file or a step failed), 2 settings wrong or python missing, 3 another run was active
    so this one changed nothing (the job shows failed on purpose: a skipped scheduled run must be noticed).
#>
param(
    [string]$AsOf = (Get-Date).AddDays(-1).ToString("yyyy-MM-dd"),
    [string]$DataRoot = "",
    [string]$Database = ""
)
$repo = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repo ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Output "run_pipeline: python not found at $python"
    exit 2
}
# Real environment variables win over .env (config.load_settings), so these override it for this run only.
if ($DataRoot) { $env:DATA_ROOT = $DataRoot }
if ($Database) { $env:SQL_DATABASE = $Database }

Set-Location $repo
Write-Output "run_pipeline: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') as-of $AsOf, catching up earlier days"
# 'Continue': in Windows PowerShell 5.1 every stderr line of a native program is an error record, and
# 'Stop' would end the script at Python's first log line.
$ErrorActionPreference = "Continue"
& $python -m brightmart run --as-of $AsOf --catch-up --trigger AGENT 2>&1 | ForEach-Object { "$_" }
$code = $LASTEXITCODE
Write-Output "run_pipeline: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') exit code $code"
exit $code
