# Demo script (30 minutes)

Run the pipeline, break it and recover it, then answer the seven business questions in Power BI.

The pipeline part runs on **its own database and folder** (`RetailDW_Demo`, `logs\demo`), so it can break nothing real.
The report shows `RetailDW`, which is already loaded. At the end both show the same total: that is the proof.

| Minutes | Part | What the audience sees |
| --- | --- | --- |
| 0 - 2 | [1. The problem](#1-the-problem) | Why this exists |
| 2 - 9 | [2. Run it](#2-run-it) | Three years of history and a normal day, one command each |
| 9 - 18 | [3. Break it and recover](#3-break-it-and-recover) | A locked file, a killed run, a file sent twice |
| 18 - 28 | [4. Answer the questions](#4-answer-the-questions) | Seven questions, seven pages |
| 28 - 30 | [5. Close](#5-close) | What was proved, and what is left |

## Before the audience comes

Start 20 minutes early. Close every program you do not need: the laptop is short of memory.

1. **The mail window.** In a PowerShell window of its own, and leave it open:

   ```powershell
   & "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\Rnwood.Smtp4dev_Microsoft.Winget.Source_8wekyb3d8bbwe\Rnwood.Smtp4dev.exe" --urls=http://localhost:5000 --smtpport=25
   ```

   Open <http://localhost:5000> in the browser.

2. **The report.** Open `powerbi\BrightMart.pbip`, refresh it now, not during the demo, and go to page 1. Net sales must be
   4,980,576.86 with nothing chosen in the slicers.

3. **The diagram.** Open [architecture.md](architecture.md) on GitHub.

4. **The demo window.** A new PowerShell window with a large font. All commands below go in this one window:

   ```powershell
   Set-Location C:\RetailLab
   Set-ExecutionPolicy -Scope Process Bypass
   .\.venv\Scripts\Activate.ps1
   $server = python -c "from brightmart.config import load_settings; print(load_settings().sql_server)"
   $env:SQL_DATABASE = "RetailDW_Demo"
   $env:DATA_ROOT = "C:\RetailLab\logs\demo"
   $env:LOG_LEVEL = "ERROR"                   # a quiet screen
   function Show-Sql($query) { sqlcmd -S $server -E -C -I -d $env:SQL_DATABASE -W -s "|" -Q "SET NOCOUNT ON; $query" }
   ```

5. **An empty warehouse and a full Landing folder.** This removes an earlier demo, so it also works for practising again:

   ```powershell
   sqlcmd -S $server -E -C -b -Q "DROP DATABASE IF EXISTS RetailDW_Demo"
   .\scripts\build_database.ps1 -Server $server -Database RetailDW_Demo
   if (Test-Path $env:DATA_ROOT) { Remove-Item $env:DATA_ROOT -Recurse -Force }
   New-Item -ItemType Directory -Force $env:DATA_ROOT\Archive, $env:DATA_ROOT\Rejected | Out-Null
   Copy-Item C:\RetailLab\data_original\Landing $env:DATA_ROOT\Landing -Recurse
   python -m brightmart run-all --dry-run
   ```

   The last command must list 28 files. Then type `Clear-Host`.

## 1. The problem

**Say:** "Every Monday somebody joined files from five systems by hand in Excel. Duplicates made sales look too high, dates came in
many forms, and nobody knew if yesterday was included. I built a pipeline that loads each file once, loses no row without
telling, and proves that its totals are right."

## 2. Run it

**Start the first day, then talk while it runs.** It takes half a minute to two and a half minutes on this laptop.

```powershell
python -m brightmart run --as-of 2026-11-27
"exit code $LASTEXITCODE"
```

**Show the diagram and say:** "This is one command. Files wait in Landing. Bronze keeps every row exactly as it came. Silver cleans
them, and writes down every row it rejects, with the reason. Gold is the star schema that Power BI reads. At the end the
pipeline compares its own layers."

**Then a normal day:**

```powershell
python -m brightmart run --as-of 2026-11-28
"exit code $LASTEXITCODE"
```

**Show what it wrote down**, rejected rows with the reason, and the balance of every source:

```powershell
Show-Sql "SELECT source_name, rule_code, rows_found, example_bad_value FROM gold.vw_rejected_rows WHERE landing_date = '2026-11-28' AND severity = 'REJECT' ORDER BY source_name, rows_found DESC"
Show-Sql "SELECT source_name, rows_received, rows_rejected, duplicates_removed, rows_inserted, rows_updated, is_balanced FROM audit.reconciliation WHERE run_id = (SELECT MAX(run_id) FROM audit.etl_run)"
```

**Point at:** `is_balanced` is 1 everywhere. Received = rejected + duplicates + new + updated. No row disappears silently.

**Show the e-mail** about the low score of returns: it tells the source team which rules were broken, and how often.

## 3. Break it and recover

### A file is open in Excel

**Say:** "Somebody has the sales file of 29 November open. What happens to the other files?"

```powershell
$file = "$env:DATA_ROOT\Landing\pos_sales\2026\11\29\sales_20261129.csv"
$lock = [System.IO.File]::Open($file, 'Open', 'Read', 'None')    # the same lock as Excel
python -m brightmart run --as-of 2026-11-29
"exit code $LASTEXITCODE"
```

**Point at:** the sales file FAILED (the text above it is the error log). The steps that need it are SKIPPED and say what they wait
for. The other three files are loaded, and the products go all the way to gold. Show the e-mail "Run FAILED".

**Recover:** close the file and give the same command.

```powershell
$lock.Close()
python -m brightmart run --as-of 2026-11-29
"exit code $LASTEXITCODE"
```

**Point at:** exit code 0. Only what was waiting is loaded now.

### The process is killed

**Say:** "Now the worst moment: the laptop dies while the sales table is being filled." This helper runs the real pipeline and kills
it at exactly that point, so it works every time.

```powershell
python -m tests.crash gold run --as-of 2026-11-30
"exit code $LASTEXITCODE"
Show-Sql "SELECT TOP (2) run_id, as_of_date, status FROM audit.etl_run ORDER BY run_id DESC"
```

**Point at:** the run still says RUNNING. Nobody could write that it stopped.

```powershell
python -m brightmart run --as-of 2026-11-30 --catch-up
"exit code $LASTEXITCODE"
Show-Sql "SELECT TOP (2) run_id, as_of_date, status, message FROM audit.etl_run ORDER BY run_id DESC"
```

**Point at:** the killed run is closed as FAILED, and the day is finished by the new one. The half-written table was rolled back by
SQL Server.

### The same file is sent twice

**Say:** "A source sends a file again. In the Excel days this doubled the sales."

```powershell
Copy-Item $env:DATA_ROOT\Archive\pos_sales\2026\11\30\sales_20261130.csv $env:DATA_ROOT\Landing\pos_sales\2026\11\30\
python -m brightmart run --as-of 2026-11-30
"exit code $LASTEXITCODE"
```

**Point at:** SKIPPED_DUPLICATE. The pipeline knows the content of each file, not only its name.

### Is everything still right?

Load the other days, and count every file again:

```powershell
python -m brightmart run-all
python -m brightmart check-counts
"exit code $LASTEXITCODE"
Show-Sql "SELECT COUNT(*) AS sale_lines, SUM(net_sales) AS net_sales FROM gold.fact_sales"
```

**Point at:** 166,865 lines and **4,980,576.86**. "We broke it three times. Keep this number in mind." Now go to the report.

## 4. Answer the questions

Power BI, with nothing chosen in the slicers. About one minute for each question: first the answer, then the chart.

| Page | Question | Answer |
| --- | --- | --- |
| 1 Sales trend | How are net sales trending, compared with last year? | **4,980,576.86** in total, the number from the demo. **+13.7 %** on last year. Every region grows: West the most (+17.4 %), North the least (+11.7 %). Best store: Sacramento (+20.5 %) |
| 2 Products and margin | What drives revenue and margin? Anything below cost? | Small Electronics brings 3,029,009.49, about 61 % of sales. Gross margin is 1,683,215.66 (33.8 %). Lines sold below cost: 0 |
| 3 Orders | What is the average order value? | **66.37** over 75,045 orders. Monday is highest (67.88), Tuesday lowest (64.54). Gift cards 68.06, mobile wallets 65.40. The differences are small |
| 4 Customers | Revenue by loyalty tier? Share of walk-in? | Bronze brings the most, 2,311,692.05, and Platinum the least, 180,319.62. 1,535 loyalty customers bought in November 2026. Walk-in sales are **14.5 %** |
| 5 Returns | What is the return rate, and why? | **4.06 %**: 4,411 of 108,643 units. No single cause: "Wrong item" leads with 904 units, "Changed mind" is last with 854. Boston is highest (4.49 %), and Snacks (4.16 %) among the categories |
| 6 Denver store | How is the new store doing? | Opened 30 November 2026. In 5 days 2,272.99 from 33 orders: place 7 of 13 stores over the same days. Five days is too short for a conclusion |
| 7 Data trust | Can we trust the numbers? | Loaded up to 4 December 2026, files not loaded: 0. Four of five sources are above the limit of 0.95. Returns scored 0.82 on the last day: 15 of 85 rows rejected, and the page shows why |

**One click to show it is live:** on page 1 choose the region West. Then clear it.

**If there is time:** page 9 (Pipeline health), or **Modeling > View as > West**: a regional manager sees only their own stores.

**Expect this question:** "Page 9 says 28 files are late?" Yes. They are files of November and December that were loaded on a later day.
The report compares with the time they were due.

## 5. Close

**Say:** "One command loads a day. A failure stops only what depends on it, and the same command repairs it. After three failures the
total is equal to the cent. And each of the seven questions has its own page, with the trust page next to it."

**Be honest about the limits:** it runs on one laptop, the e-mails go to a local test mailbox, and a broken Python
installation sends no e-mail. See the [runbook](runbook.md).

## If something goes wrong

| What happens | Do |
| --- | --- |
| The first day takes minutes | Keep talking: explain the diagram and the rejected rows. It finishes |
| A command gives another result than here | Give it again with `--catch-up`. It is always safe |
| `exit code 3` | Another run is active. Wait for it |
| No e-mails arrive | The mail window is closed. The alerts are also printed by the command and kept in `audit.alert_log` |
| Power BI does not open or refresh | Do not refresh during the demo. Answer from the table above |
| Nothing works | Stay with the report and the real warehouse `RetailDW`: the demo does not touch it |

## Afterwards

Close the demo window, so the next command goes to the real database again. To remove the demo:

```powershell
Remove-Item C:\RetailLab\logs\demo -Recurse -Force
sqlcmd -S localhost -E -C -Q "DROP DATABASE IF EXISTS RetailDW_Demo"
```
