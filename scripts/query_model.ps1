<#
.SYNOPSIS
    Loads the Power BI model (powerbi\BrightMart.SemanticModel) from a database and runs DAX queries on it.

.DESCRIPTION
    Needs Power BI Desktop to be installed, not open: it starts a private copy of the Analysis Services
    engine that ships with Desktop, on a free local port and in its own temp folder, and stops it at the
    end. Open reports are not touched. Used by tests\e2e\test_power_bi_model.py.

    The TMDL files are read as they are. Only for this private copy, each table reads its view through a SQL
    provider instead of Power Query, because the credentials of Power Query live inside Power BI Desktop. The columns
    are the partition's own (its Table.SelectColumns / Table.RenameColumns lines).

.PARAMETER Queries
    JSON file: { "name": "EVALUATE ...", ... }. A query can also be { "dax": "EVALUATE ...", "role": "North" }: it then
    runs with that role of the model, as "View as" does in Power BI Desktop.

.PARAMETER Out
    JSON file to write: { "name": [ { "column": value, ... }, ... ], ... }.

.PARAMETER DirectQuery
    Tables to leave in SQL Server instead of loading them, separated by commas: "Sales,Returns". Only to compare the
    storage modes (scripts\measure_model.py); the report itself imports every table.

.PARAMETER Timings
    JSON file to write with what the model costs: seconds of each refresh, size of the saved model, memory of the engine,
    seconds of each run of each query. Every run starts with an empty query cache.

.PARAMETER Refreshes
    Number of full refreshes. More than 1 is only useful with -Timings.

.PARAMETER QueryRuns
    How often each query runs. More than 1 is only useful with -Timings.

.EXAMPLE
    .\scripts\query_model.ps1 -Database RetailDW_Test -Queries q.json -Out result.json
#>
[CmdletBinding()]
param(
    [string] $Server = 'localhost',
    [Parameter(Mandatory)] [string] $Database,
    [Parameter(Mandatory)] [string] $Queries,
    [Parameter(Mandatory)] [string] $Out,
    [string] $DirectQuery = '',
    [string] $Timings = '',
    [ValidateRange(1, 100)] [int] $Refreshes = 1,
    [ValidateRange(1, 100)] [int] $QueryRuns = 1,
    [string] $Provider = 'MSOLEDBSQL19',
    [string] $DesktopBin = "$env:ProgramFiles\Microsoft Power BI Desktop\bin"
)
$ErrorActionPreference = 'Stop'
$Out = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Out)  # .NET ignores Set-Location
if ($Timings) { $Timings = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Timings) }
$repo = Split-Path -Parent $PSScriptRoot
$definition = Join-Path $repo 'powerbi\BrightMart.SemanticModel\definition'
if (-not (Test-Path "$DesktopBin\msmdsrv.exe")) { throw "Power BI Desktop is not installed in $DesktopBin" }
[Reflection.Assembly]::LoadFrom("$DesktopBin\Microsoft.PowerBI.Tabular.dll") | Out-Null
[Reflection.Assembly]::LoadFrom("$DesktopBin\Microsoft.PowerBI.AdomdClient.dll") | Out-Null

# 1. The model, from the text files: a mistake in a file stops here with its name and line.
$db = [Microsoft.AnalysisServices.Tabular.TmdlSerializer]::DeserializeDatabaseFromFolder($definition)
$db.Name = 'BrightMart'
$db.ID = 'BrightMart'

$source = New-Object Microsoft.AnalysisServices.Tabular.ProviderDataSource
$source.Name = 'warehouse'
$source.ConnectionString = "Provider=$Provider;Data Source=$Server;Initial Catalog=$Database;" +
    'Integrated Security=SSPI;Use Encryption for Data=Optional;Trust Server Certificate=True'
$source.ImpersonationMode = 'ImpersonateServiceAccount'  # the engine runs as you: Windows authentication
$db.Model.DataSources.Add($source)
$live = @($DirectQuery -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
foreach ($name in $live) { if (-not $db.Model.Tables.Contains($name)) { throw "No table '$name' in the model" } }
foreach ($table in $db.Model.Tables) {
    foreach ($partition in $table.Partitions) {
        $m = $partition.Source.Expression
        $view = [regex]::Match($m, 'Schema = "(\w+)", Item = "(\w+)"')
        $columns = [regex]::Match($m, 'Table\.SelectColumns\(View, \{(.*?)\}\)')
        if (-not ($view.Success -and $columns.Success)) { throw "$($table.Name): the query does not follow the pattern" }
        $shown = @{}
        foreach ($pair in [regex]::Matches(($m -split 'Table\.RenameColumns')[1], '\{"(\w+)", "([^"]+)"\}')) {
            $shown[$pair.Groups[1].Value] = $pair.Groups[2].Value
        }
        $list = foreach ($column in [regex]::Matches($columns.Groups[1].Value, '"(\w+)"')) {
            $name = $column.Groups[1].Value
            if ($shown.ContainsKey($name)) { "[$name] AS [$($shown[$name])]" } else { "[$name]" }
        }
        if ($live -contains $table.Name) { $partition.Mode = 'DirectQuery' }
        $partition.Source = New-Object Microsoft.AnalysisServices.Tabular.QueryPartitionSource -Property @{
            DataSource = $source
            Query      = "SELECT $($list -join ', ') FROM [$($view.Groups[1].Value)].[$($view.Groups[2].Value)]"
        }
    }
}
# Nothing of Power Query may be left (the two parameters, the Power BI source version): the refresh would wait for
# Power BI Desktop for ever.
$db.Model.Expressions.Clear()
$db.Model.DefaultPowerBIDataSourceVersion = 'PowerBI_V1'

# 2. A private engine. PrivateProcess: it also stops by itself when this script's process ends.
$work = Join-Path ([IO.Path]::GetTempPath()) "brightmart-model-$PID"
New-Item -ItemType Directory $work | Out-Null
@"
<ConfigurationSettings>
  <DataDir>$work</DataDir><TempDir>$work</TempDir><LogDir>$work</LogDir><BackupDir>$work</BackupDir>
  <DeploymentMode>1</DeploymentMode>
  <RecoveryModel>1</RecoveryModel>
  <DisklessModeRequested>1</DisklessModeRequested>
  <Network><ListenOnlyOnLocalConnections>1</ListenOnlyOnLocalConnections></Network>
  <Port>0</Port>
  <PrivateProcess>$PID</PrivateProcess>
  <InstanceVisible>0</InstanceVisible>
  <Language>1033</Language>
  <Feature><DataSourceReferenceEnabled>2</DataSourceReferenceEnabled><EnableMDQV3>1</EnableMDQV3></Feature>
  <MDataEngine>
    <GlobalPipe>$([guid]::NewGuid())</GlobalPipe>
    <UseMicrosoftDataSqlClient>1</UseMicrosoftDataSqlClient>
  </MDataEngine>
</ConfigurationSettings>
"@ | Out-File "$work\msmdsrv.ini" -Encoding utf8
$engine = Start-Process "$DesktopBin\msmdsrv.exe" -ArgumentList "-c -n BrightMart$PID -s `"$work`"" -WindowStyle Hidden -PassThru
$tom = New-Object Microsoft.AnalysisServices.Tabular.Server
$connections = @{}  # role name -> connection; the empty name = no role, everything is visible
try {
    $portFile = "$work\msmdsrv.port.txt"
    $deadline = (Get-Date).AddSeconds(60)
    while (-not (Test-Path $portFile)) {
        if ($engine.HasExited) { throw "The Analysis Services engine stopped (exit code $($engine.ExitCode))" }
        if ((Get-Date) -gt $deadline) { throw 'The Analysis Services engine did not start in 60 s' }
        Start-Sleep -Milliseconds 200
    }
    Start-Sleep -Milliseconds 200
    $port = [Text.Encoding]::Unicode.GetString([IO.File]::ReadAllBytes($portFile)).Trim([char]0xFEFF, [char]0, ' ')

    # 3. Deploy and load the data (a full refresh, also of the calculated column).
    $tom.Connect("Data Source=localhost:$port")
    $tom.Databases.Add($db) | Out-Null
    $db.Update('ExpandFull')
    $refreshSeconds = @(foreach ($n in 1..$Refreshes) {
        $db.Model.RequestRefresh('Full')
        $watch = [Diagnostics.Stopwatch]::StartNew()
        $db.Model.SaveChanges() | Out-Null
        $watch.Elapsed.TotalSeconds
    })
    if ($Timings) {
        $engine.Refresh()
        $peak = $engine.PeakWorkingSet64
        $db.Backup("$work\model.abf", $true)  # compressed, the way Power BI Desktop saves the data
        $fileBytes = (Get-Item "$work\model.abf").Length
    }

    # 4. The queries.
    $results = [ordered]@{}
    $querySeconds = [ordered]@{}
    $clearCache = '<ClearCache xmlns="http://schemas.microsoft.com/analysisservices/2003/engine">' +
        '<Object><DatabaseID>BrightMart</DatabaseID></Object></ClearCache>'
    foreach ($query in (Get-Content $Queries -Raw -Encoding UTF8 | ConvertFrom-Json).PSObject.Properties) {
        $role = [string]$query.Value.role
        if (-not $connections.ContainsKey($role)) {
            $address = "Data Source=localhost:$port;Catalog=BrightMart"
            if ($role) { $address += ";Roles=$role" }
            $connections[$role] = New-Object Microsoft.AnalysisServices.AdomdClient.AdomdConnection $address
            $connections[$role].Open()
        }
        $command = $connections[$role].CreateCommand()
        $command.CommandText = if ($query.Value -is [string]) { $query.Value } else { $query.Value.dax }
        $querySeconds[$query.Name] = @(foreach ($n in 1..$QueryRuns) {
            if ($Timings) { $tom.Execute($clearCache) | Out-Null }
            $watch = [Diagnostics.Stopwatch]::StartNew()
            $reader = $command.ExecuteReader()
            $rows = New-Object Collections.ArrayList
            while ($reader.Read()) {
                $row = [ordered]@{}
                for ($i = 0; $i -lt $reader.FieldCount; $i++) {
                    $value = $reader.GetValue($i)
                    if ($value -is [datetime]) { $value = $value.ToString('yyyy-MM-dd') }
                    $row[$reader.GetName($i)] = $value
                }
                $rows.Add($row) | Out-Null
            }
            $reader.Close()
            $watch.Elapsed.TotalSeconds
        })
        $results[$query.Name] = $rows
    }
    [IO.File]::WriteAllText($Out, (ConvertTo-Json $results -Depth 5))
    if ($Timings) {
        $cost = [ordered]@{
            refresh_seconds = $refreshSeconds
            file_bytes = $fileBytes
            engine_peak_bytes = $peak
            query_seconds = $querySeconds
        }
        [IO.File]::WriteAllText($Timings, (ConvertTo-Json $cost -Depth 5))
    }
}
finally {
    foreach ($connection in $connections.Values) { $connection.Dispose() }
    if ($tom.Connected) { $tom.Disconnect() }
    if (-not $engine.HasExited) { Stop-Process -Id $engine.Id -Force; $engine.WaitForExit(10000) | Out-Null }
    Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
}
