<#
.SYNOPSIS
    Wrapper the SQL Server Agent job calls at 06:15 (CmdExec step:
    powershell.exe -ExecutionPolicy Bypass -File C:\RetailLab\scripts\run_pipeline.ps1).
.NOTES
    Defaults --as-of to yesterday. One run does the whole day: bronze, silver, gold and the checks
    (reconciliation, DQ score, gold against silver), each a row in audit.step_log. The Agent service account needs read/write on DATA_ROOT
    and permission to run the venv's python.exe. Non-zero exit = failed job step.
    Exit codes (brightmart.pipeline): 0 ok, 1 run failed (a file or a step failed), 2 settings wrong, 3 another run was
    active so this one changed nothing (the job shows failed on purpose: a skipped scheduled run
    must be noticed).
#>
param(
    [string]$AsOf = (Get-Date).AddDays(-1).ToString("yyyy-MM-dd")
)
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repo ".venv\Scripts\python.exe"

Set-Location $repo
& $python -m brightmart run --as-of $AsOf --trigger AGENT
exit $LASTEXITCODE
