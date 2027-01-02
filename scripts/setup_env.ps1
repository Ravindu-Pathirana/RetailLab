<#
.SYNOPSIS
    Checks and sets up the Windows dev environment for BrightMart. Safe to re-run.

.DESCRIPTION
    1. Checks SQL Server (Developer edition), SQL Server Agent, ODBC Driver 18, sqlcmd,
       Python 3.12, Git, Power BI Desktop and SSMS, printing OK / MISSING with versions.
    2. Installs only what is MISSING with winget. Never installs or reinstalls SQL Server.
    3. Creates .venv with Python 3.12, installs requirements.txt, creates .env from
       .env.example if absent and sets DATA_ROOT.
    4. Tests a pyodbc connection and creates the database if it does not exist.
    5. Confirms data/ and .env are git-ignored.

.PARAMETER CheckOnly
    Only report; install and change nothing.

.EXAMPLE
    .\scripts\setup_env.ps1
    .\scripts\setup_env.ps1 -CheckOnly
#>
[CmdletBinding()]
param(
    [switch]$CheckOnly,
    [string]$SqlServer = 'localhost',
    [string]$Database  = 'RetailDW',
    [string]$DataRoot  = 'C:\RetailLab\data'
)

# 'Continue': in Windows PowerShell 5.1, 'Stop' turns any stderr line from a native exe
# (pip warnings, sqlcmd usage text) into a terminating error. Failures are checked
# explicitly via $LASTEXITCODE and try/catch instead.
$ErrorActionPreference = 'Continue'
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$script:Problems = New-Object System.Collections.Generic.List[string]

# ---------------------------------------------------------------- helpers
function Write-Section([string]$Title) {
    Write-Host ''
    Write-Host "=== $Title ===" -ForegroundColor Cyan
}

function Write-Status([string]$Name, [string]$Status, [string]$Detail = '') {
    $color = switch ($Status) {
        'OK'      { 'Green' }
        'MISSING' { 'Red' }
        'FAIL'    { 'Red' }
        'WARN'    { 'Yellow' }
        default   { 'Gray' }
    }
    Write-Host ('  {0,-28} ' -f $Name) -NoNewline
    Write-Host ('{0,-8}' -f $Status) -ForegroundColor $color -NoNewline
    Write-Host " $Detail"
    if ($Status -in 'MISSING', 'FAIL', 'WARN') { $script:Problems.Add("$Name : $Status $Detail") }
}

function Update-SessionPath {
    # Pick up PATH changes made by installers without opening a new shell.
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user    = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = "$machine;$user"
}

function Get-UninstallEntry([string]$Pattern) {
    $keys = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
            'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*',
            'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*'
    Get-ItemProperty $keys -ErrorAction SilentlyContinue |
        Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -like $Pattern } |
        Sort-Object { try { [version]$_.DisplayVersion } catch { [version]'0.0' } } -Descending |
        Select-Object -First 1
}

function Test-IsAdmin {
    $p = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# ---------------------------------------------------------------- detectors
function Find-Sqlcmd {
    $cmd = Get-Command sqlcmd -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { return $cmd.Source }
    $candidates = @("$env:ProgramFiles\SqlCmd\sqlcmd.exe") +
        @(Get-ChildItem "$env:ProgramFiles\Microsoft SQL Server\Client SDK\ODBC\*\Tools\Binn\SQLCMD.EXE" -ErrorAction SilentlyContinue |
          Sort-Object FullName -Descending | ForEach-Object FullName)
    $candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
}

function Find-Python312 {
    # Registry (PEP 514) first, then common install paths, then the py launcher's list.
    # Deliberately avoid `py -3.12 ...`: the new Python install manager may try to
    # auto-install a missing runtime.
    # All-users (HKLM) first: the SQL Server Agent account cannot read a per-user install.
    foreach ($root in 'HKLM:\Software\Python\PythonCore\3.12\InstallPath',
                      'HKLM:\Software\WOW6432Node\Python\PythonCore\3.12\InstallPath',
                      'HKCU:\Software\Python\PythonCore\3.12\InstallPath') {
        $ip = Get-ItemProperty $root -ErrorAction SilentlyContinue
        if ($ip) {
            $exe = if ($ip.PSObject.Properties['ExecutablePath']) { $ip.ExecutablePath } else { Join-Path $ip.'(default)' 'python.exe' }
            if ($exe -and (Test-Path $exe)) { return $exe }
        }
    }
    foreach ($p in "$env:ProgramFiles\Python312\python.exe",
                   "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
                   "$env:LOCALAPPDATA\Python\pythoncore-3.12-64\python.exe") {
        if (Test-Path $p) { return $p }
    }
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $line = (& py -0p 2>$null) | Where-Object { $_ -match '3\.12' } | Select-Object -First 1
        if ($line -and $line -match '([A-Za-z]:\\.+python\.exe)') { return $Matches[1].Trim() }
    }
    $null
}

function Find-Git {
    $cmd = Get-Command git -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { return $cmd.Source }
    "$env:ProgramFiles\Git\cmd\git.exe", "$env:LOCALAPPDATA\Programs\Git\cmd\git.exe" |
        Where-Object { Test-Path $_ } | Select-Object -First 1
}

function Get-OdbcDriver18 {
    $d = Get-OdbcDriver -Name 'ODBC Driver 18 for SQL Server' -Platform '64-bit' -ErrorAction SilentlyContinue
    if (-not $d) { return $null }
    $ver = ''
    try { $ver = (Get-Item $d.Attribute['Driver']).VersionInfo.FileVersion } catch { }
    [pscustomobject]@{ Name = $d.Name; Version = $ver }
}

function Get-PowerBI {
    $appx = Get-AppxPackage -Name '*PowerBIDesktop*' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($appx) { return "Store app $($appx.Version)" }
    $u = Get-UninstallEntry 'Microsoft Power BI Desktop*'
    if ($u) { return $u.DisplayVersion }
    $null
}

function Get-Ssms {
    $u = Get-UninstallEntry '*SQL Server Management Studio*'
    if ($u) { return "$($u.DisplayName) $($u.DisplayVersion)" }
    $exe = Get-ChildItem "$env:ProgramFiles\Microsoft SQL Server Management Studio *\Release\Common7\IDE\Ssms.exe",
                         "${env:ProgramFiles(x86)}\Microsoft SQL Server Management Studio *\Common7\IDE\Ssms.exe" -ErrorAction SilentlyContinue |
           Select-Object -First 1
    if ($exe) { return $exe.VersionInfo.ProductVersion }
    $null
}

function Get-MailTestServer {
    $u = Get-UninstallEntry '*smtp4dev*'
    if (-not $u) { $u = Get-UninstallEntry 'Papercut*' }
    if ($u) { return "$($u.DisplayName) $($u.DisplayVersion)" }
    # winget installs smtp4dev as a portable package (no uninstall entry of its own)
    $exe = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\Rnwood.Smtp4dev*\*\Rnwood.Smtp4dev.exe",
                         "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\Rnwood.Smtp4dev*\Rnwood.Smtp4dev.exe" -ErrorAction SilentlyContinue |
           Select-Object -First 1
    if ($exe) { return "smtp4dev $($exe.VersionInfo.ProductVersion) ($($exe.FullName))" }
    $null
}

function Invoke-SqlScalarQuery([string]$Query) {
    # sqlcmd (Windows auth, trust cert) -> Invoke-Sqlcmd -> .NET SqlClient fallback.
    $sqlcmd = Find-Sqlcmd
    if ($sqlcmd) {
        $out = & $sqlcmd -S $SqlServer -E -C -h -1 -W -b -Q "SET NOCOUNT ON; $Query"
        if ($LASTEXITCODE -ne 0) { throw "sqlcmd exited $LASTEXITCODE : $out" }
        return [pscustomobject]@{ Via = 'sqlcmd'; Rows = @($out | Where-Object { $_ -ne '' }) }
    }
    if (Get-Command Invoke-Sqlcmd -ErrorAction SilentlyContinue) {
        $r = Invoke-Sqlcmd -ServerInstance $SqlServer -TrustServerCertificate -Query $Query
        return [pscustomobject]@{ Via = 'Invoke-Sqlcmd'; Rows = @($r | ForEach-Object { ($_.ItemArray) -join '|' }) }
    }
    $cn = New-Object System.Data.SqlClient.SqlConnection "Server=$SqlServer;Database=master;Integrated Security=True;TrustServerCertificate=True"
    try {
        $cn.Open(); $cmd = $cn.CreateCommand(); $cmd.CommandText = $Query; $rd = $cmd.ExecuteReader()
        $rows = while ($rd.Read()) { (0..($rd.FieldCount - 1) | ForEach-Object { $rd.GetValue($_) }) -join '|' }
        return [pscustomobject]@{ Via = '.NET SqlClient'; Rows = @($rows) }
    } finally { $cn.Dispose() }
}

# ---------------------------------------------------------------- 1. checks
function Invoke-ToolChecks {
    $missing = @{}   # winget id -> display name

    Write-Section 'SQL Server'
    try {
        $r = Invoke-SqlScalarQuery "SELECT CAST(SERVERPROPERTY('Edition') AS nvarchar(128)) + '|' + CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(32)) + '|' + REPLACE(REPLACE(@@VERSION, CHAR(10), ' '), CHAR(13), ' ');"
        $parts = ($r.Rows -join ' ') -split '\|', 3
        $edition, $ver, $full = $parts[0].Trim(), $parts[1].Trim(), $parts[2].Trim()
        # 2022: 'Developer Edition'; 2025: 'Standard Developer' / 'Enterprise Developer Edition'
        if ($edition -like '*Developer*') { Write-Status 'SQL Server edition' 'OK' "$edition, $ver (via $($r.Via))" }
        else { Write-Status 'SQL Server edition' 'WARN' "$edition, $ver - expected Developer Edition (not reinstalling SQL Server)" }
        Write-Host "    @@VERSION: $(($full -replace '\s+', ' ').Substring(0, [Math]::Min(110, $full.Length)))..." -ForegroundColor DarkGray
    } catch {
        Write-Status 'SQL Server' 'FAIL' "cannot query $SqlServer : $($_.Exception.Message)"
    }

    $agent = Get-Service -Name 'SQLSERVERAGENT', 'SQLAgent$*' -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $agent) {
        Write-Status 'SQL Server Agent' 'MISSING' 'service not found (part of SQL Server setup; not installing)'
    } elseif ($agent.StartType -eq 'Automatic' -and $agent.Status -eq 'Running') {
        Write-Status 'SQL Server Agent' 'OK' "$($agent.Name): Automatic, Running"
    } elseif ($CheckOnly) {
        Write-Status 'SQL Server Agent' 'WARN' "$($agent.Name): $($agent.StartType), $($agent.Status) (CheckOnly - not changing)"
    } elseif (-not (Test-IsAdmin)) {
        Write-Status 'SQL Server Agent' 'WARN' "$($agent.Name): $($agent.StartType), $($agent.Status) - rerun elevated to set Automatic + start"
    } else {
        Set-Service -Name $agent.Name -StartupType Automatic
        if ($agent.Status -ne 'Running') { Start-Service -Name $agent.Name }
        $agent = Get-Service -Name $agent.Name
        Write-Status 'SQL Server Agent' 'OK' "$($agent.Name): set to $($agent.StartType), $($agent.Status)"
    }

    Write-Section 'Drivers and tools'
    $odbc = Get-OdbcDriver18
    if ($odbc) { Write-Status 'ODBC Driver 18' 'OK' $odbc.Version }
    else { Write-Status 'ODBC Driver 18' 'MISSING'; $missing['Microsoft.msodbcsql.18'] = 'ODBC Driver 18' }

    $sqlcmd = Find-Sqlcmd
    if ($sqlcmd) {
        # Legacy ODBC sqlcmd has no --version flag; the file version works for both builds.
        $vi = (Get-Item $sqlcmd).VersionInfo
        $v = if ($vi.FileVersion) { $vi.FileVersion } else { $vi.ProductVersion }
        Write-Status 'sqlcmd' 'OK' "$v ($sqlcmd)"
    } else { Write-Status 'sqlcmd' 'MISSING'; $missing['Microsoft.Sqlcmd'] = 'sqlcmd' }

    $py = Find-Python312
    if ($py) { Write-Status 'Python 3.12' 'OK' "$((& $py --version) -join '') ($py)" }
    else {
        $other = if (Get-Command py -ErrorAction SilentlyContinue) { ((& py -0p 2>$null) -join '; ') -replace '\s+', ' ' } else { 'none' }
        Write-Status 'Python 3.12' 'MISSING' "found: $other"
        $missing['Python.Python.3.12'] = 'Python 3.12'
    }

    $git = Find-Git
    if ($git) { Write-Status 'Git' 'OK' "$(& $git --version) ($git)" }
    else { Write-Status 'Git' 'MISSING'; $missing['Git.Git'] = 'Git' }

    $pbi = Get-PowerBI
    if ($pbi) { Write-Status 'Power BI Desktop' 'OK' $pbi }
    else { Write-Status 'Power BI Desktop' 'MISSING'; $missing['Microsoft.PowerBI'] = 'Power BI Desktop' }

    $ssms = Get-Ssms
    if ($ssms) { Write-Status 'SSMS' 'OK' $ssms }
    else { Write-Status 'SSMS' 'MISSING'; $missing['Microsoft.SQLServerManagementStudio'] = 'SSMS' }

    # Brief, "Send alerts": local test mail server (smtp4dev or Papercut) on localhost:25.
    $mail = Get-MailTestServer
    if ($mail) { Write-Status 'Test mail server' 'OK' $mail }
    else { Write-Status 'Test mail server' 'MISSING' 'smtp4dev / Papercut'; $missing['Rnwood.Smtp4dev'] = 'Test mail server' }

    return $missing
}

# ---------------------------------------------------------------- 2. install
function Install-Missing([hashtable]$Missing) {
    Write-Section 'Install missing tools (winget)'
    if ($Missing.Count -eq 0) { Write-Host '  Nothing to install.'; return }
    if ($CheckOnly) { Write-Host "  CheckOnly: would install $($Missing.Keys -join ', ')"; return }
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) { Write-Status 'winget' 'FAIL' 'not found - install App Installer'; return }

    foreach ($id in $Missing.Keys) {
        Write-Host "  Installing $id ..." -ForegroundColor Yellow
        & winget install --id $id --exact --source winget --silent `
            --accept-source-agreements --accept-package-agreements --disable-interactivity | Out-Host
        # 0 = installed; -1978335189 (0x8A15002B) = already installed / no applicable upgrade
        if ($LASTEXITCODE -in 0, -1978335189) { Write-Status $Missing[$id] 'OK' "winget install $id (exit $LASTEXITCODE)" }
        else { Write-Status $Missing[$id] 'FAIL' ("winget install $id exit code 0x{0:X8}" -f $LASTEXITCODE) }
    }
    Update-SessionPath
}

# ---------------------------------------------------------------- 3. venv + .env
function Initialize-PythonEnv {
    Write-Section 'Python virtual environment'
    $venvPy = Join-Path $RepoRoot '.venv\Scripts\python.exe'

    if (Test-Path $venvPy) {
        $v = (& $venvPy -c "import sys; print('%d.%d.%d' % sys.version_info[:3])")
        if ($v -notlike '3.12.*') {
            Write-Status '.venv' 'WARN' "exists with Python $v, not 3.12 - left untouched; delete .venv and re-run to rebuild"
        } else { Write-Status '.venv' 'OK' "exists, Python $v" }
    } elseif ($CheckOnly) {
        Write-Status '.venv' 'MISSING' '(CheckOnly - not creating)'
        return
    } else {
        $py = Find-Python312
        if (-not $py) { Write-Status '.venv' 'FAIL' 'Python 3.12 not found - cannot create'; return }
        & $py -m venv (Join-Path $RepoRoot '.venv')
        if ($LASTEXITCODE -ne 0) { Write-Status '.venv' 'FAIL' "venv creation exit $LASTEXITCODE"; return }
        Write-Status '.venv' 'OK' "created with $py"
    }

    if (-not $CheckOnly -and (Test-Path $venvPy)) {
        & $venvPy -m pip install --quiet --disable-pip-version-check --upgrade pip | Out-Host
        # requirements-dev.txt includes requirements.txt plus pytest and ruff (brief: "Test automatically").
        & $venvPy -m pip install --quiet --disable-pip-version-check -r (Join-Path $RepoRoot 'requirements-dev.txt') | Out-Host
        if ($LASTEXITCODE -eq 0) {
            $pkgs = & $venvPy -c "import importlib.metadata as m; print(', '.join(f'{p} {m.version(p)}' for p in ['pandas','openpyxl','pyodbc','python-dotenv','PyYAML','pytest','ruff']))"
            Write-Status 'requirements-dev.txt' 'OK' $pkgs
        } else { Write-Status 'requirements-dev.txt' 'FAIL' "pip exit $LASTEXITCODE" }
        # Editable install so `python -m brightmart` works (README step 1).
        & $venvPy -m pip install --quiet --disable-pip-version-check -e $RepoRoot | Out-Host
        if ($LASTEXITCODE -eq 0) { Write-Status 'brightmart package' 'OK' 'pip install -e .' }
        else { Write-Status 'brightmart package' 'FAIL' "pip -e exit $LASTEXITCODE" }
    }

    # Brief, "Before day 1": the SQL Server Agent service account must be able to run Python.
    # A venv's python.exe loads the base interpreter, so the base must be outside any user profile.
    $cfg = Join-Path $RepoRoot '.venv\pyvenv.cfg'
    if (Test-Path $cfg) {
        $venvHome = ((Get-Content $cfg | Where-Object { $_ -like 'home*' }) -split '=', 2)[1].Trim()
        if ($venvHome -like "$env:SystemDrive\Users\*") {
            Write-Status 'Agent can run Python' 'WARN' "venv base $venvHome is in a user profile, unreadable by NT Service\SQLSERVERAGENT - install Python 3.12 for all users and rebuild .venv"
        } else { Write-Status 'Agent can run Python' 'OK' "venv base $venvHome" }
    }

    Write-Section '.env'
    $envFile = Join-Path $RepoRoot '.env'
    if (-not (Test-Path $envFile)) {
        if ($CheckOnly) { Write-Status '.env' 'MISSING' '(CheckOnly - not creating)'; return }
        Copy-Item (Join-Path $RepoRoot '.env.example') $envFile
        Write-Status '.env' 'OK' 'created from .env.example'
    } else { Write-Status '.env' 'OK' 'already exists (kept)' }

    $text = [IO.File]::ReadAllText($envFile)
    $want = "DATA_ROOT=$DataRoot"
    if ($text -match '(?m)^DATA_ROOT=(.*?)\r?$') {
        if ($Matches[1].Trim() -eq $DataRoot) { Write-Status 'DATA_ROOT' 'OK' $DataRoot }
        elseif ($CheckOnly) { Write-Status 'DATA_ROOT' 'WARN' "is '$($Matches[1])' (CheckOnly)" }
        else {
            $text = [regex]::Replace($text, '(?m)^DATA_ROOT=.*?(\r?)$', { param($m) $want + $m.Groups[1].Value })
            [IO.File]::WriteAllText($envFile, $text, (New-Object Text.UTF8Encoding($false)))
            Write-Status 'DATA_ROOT' 'OK' "updated to $DataRoot"
        }
    } elseif (-not $CheckOnly) {
        [IO.File]::AppendAllText($envFile, "`r`n$want`r`n", (New-Object Text.UTF8Encoding($false)))
        Write-Status 'DATA_ROOT' 'OK' "added $DataRoot"
    }
    if (-not (Test-Path $DataRoot)) { Write-Status 'DATA_ROOT folder' 'WARN' "$DataRoot does not exist yet" }
}

# ---------------------------------------------------------------- 4. pyodbc + database
function Test-DatabaseConnection {
    Write-Section "pyodbc connection and database $Database"
    $venvPy = Join-Path $RepoRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path $venvPy)) { Write-Status 'pyodbc' 'FAIL' '.venv missing'; return }

    $create = if ($CheckOnly) { 'False' } else { 'True' }
    $code = @"
import sys, pyodbc
server, db, create = sys.argv[1], sys.argv[2], sys.argv[3] == 'True'
cs = ('DRIVER={ODBC Driver 18 for SQL Server};SERVER=%s;DATABASE=master;'
      'Trusted_Connection=yes;TrustServerCertificate=yes;Encrypt=yes' % server)
with pyodbc.connect(cs, autocommit=True, timeout=10) as cn:
    cur = cn.cursor()
    print('CONNECT|pyodbc %s, server %s' % (pyodbc.version, cur.execute('SELECT @@SERVERNAME').fetchval()))
    exists = cur.execute('SELECT DB_ID(?)', db).fetchval() is not None
    if exists:
        print('DB|exists')
    elif create:
        cur.execute('CREATE DATABASE ' + '[' + db.replace(']', ']]') + '] COLLATE SQL_Latin1_General_CP1_CI_AS')
        print('DB|created')
    else:
        print('DB|missing')
"@
    $tmp = Join-Path ([IO.Path]::GetTempPath()) "brightmart_dbcheck_$PID.py"
    try {
        [IO.File]::WriteAllText($tmp, $code)
        $out = & $venvPy -I $tmp $SqlServer $Database $create 2>&1
        $ok = $LASTEXITCODE -eq 0
    } finally { Remove-Item $tmp -ErrorAction SilentlyContinue }

    if (-not $ok) { Write-Status 'pyodbc connection' 'FAIL' (($out | Out-String).Trim()); return }
    foreach ($line in $out) {
        $k, $v = "$line" -split '\|', 2
        switch ($k) {
            'CONNECT' { Write-Status 'pyodbc connection' 'OK' $v }
            'DB' {
                if ($v -eq 'missing') { Write-Status "Database $Database" 'MISSING' '(CheckOnly - not creating)' }
                else { Write-Status "Database $Database" 'OK' $v }
            }
        }
    }
}

# ---------------------------------------------------------------- 5. .gitignore
function Test-GitIgnore {
    Write-Section '.gitignore'
    $git = Find-Git
    foreach ($p in 'data/', '.env') {
        $probe = if ($p -eq 'data/') { 'data/probe.csv' } else { '.env' }
        $ignored = $false
        if ($git) {
            & $git -C $RepoRoot check-ignore -q $probe
            $ignored = ($LASTEXITCODE -eq 0)
            $how = 'git check-ignore'
        } else {
            $lines = Get-Content (Join-Path $RepoRoot '.gitignore') | ForEach-Object { $_.Trim() }
            $ignored = $lines -contains $p -or $lines -contains $p.TrimEnd('/') -or $lines -contains "/$p"
            $how = '.gitignore text'
        }
        if ($ignored) { Write-Status "ignored: $p" 'OK' "($how)" }
        else { Write-Status "ignored: $p" 'MISSING' "add '$p' to .gitignore" }
    }
    if ($git) {
        $tracked = & $git -C $RepoRoot ls-files -- .env data
        if ($tracked) { Write-Status 'tracked secrets/data' 'WARN' "already committed: $($tracked -join ', ') (git rm --cached)" }
    }
}

# ---------------------------------------------------------------- main
Write-Host "BrightMart environment setup  (repo: $RepoRoot, admin: $(Test-IsAdmin), CheckOnly: $CheckOnly)"
$missing = Invoke-ToolChecks
Install-Missing $missing
if ($missing.Count -gt 0 -and -not $CheckOnly) {
    Write-Section 'Re-check after install'
    $script:Problems.Clear()
    $null = Invoke-ToolChecks
}
Initialize-PythonEnv
Test-DatabaseConnection
Test-GitIgnore

Write-Section 'Summary'
if ($script:Problems.Count -eq 0) { Write-Host '  All checks passed.' -ForegroundColor Green }
else { $script:Problems | ForEach-Object { Write-Host "  - $_" -ForegroundColor Yellow } }
