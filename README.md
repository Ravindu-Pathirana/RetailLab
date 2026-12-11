# BrightMart Retail Data Platform

Files dropped in a landing folder are validated, loaded once into SQL Server, cleaned through
bronze, silver and gold layers, and served to a Power BI report every morning by 07:00.

> Status: **starter scaffold.** Folder layout, settings, file contracts, audit and bronze DDL,
> and a CLI with `--dry-run` work. Loading, silver, gold, alerts and the generator are stubs
> marked `TODO(you)`.

```text
Landing folder ──► bronze (as delivered) ──► silver (typed, clean) ──► gold (star schema) ──► Power BI
      │                                                                                   ▲
      └──────────────────────────── audit (runs, files, steps, rejects, DQ) ───────────────┘
```

## Repository layout

```text
RetailLab\
├── src\brightmart\          Python package: CLI, settings, contracts, ingestion
│   └── ingest\              validate, read, load bronze, move files
├── config\contracts\        one YAML contract per source (file pattern, required columns, keys)
├── sql\                     database build scripts: 00_setup, audit, bronze, silver, gold
├── scripts\                 build_database.ps1, run_pipeline.ps1 (Agent job), data generator
├── tests\                   unit tests (run in CI) and e2e tests (need a test database)
├── docs\                    ADRs and the other written deliverables
├── powerbi\                 the .pbix report
├── data\                    local data root, git-ignored (Landing, Archive, Rejected)
└── .github\workflows\       CI: lint + unit tests on every push
```

## Setup on Windows

Prerequisites: Python 3.11 or 3.12, Git, SQL Server 2025 Developer Edition (with SQL Server
Agent), [ODBC Driver 18 for SQL Server](https://learn.microsoft.com/sql/connect/odbc/download-odbc-driver-for-sql-server),
`sqlcmd`, and Power BI Desktop.

In PowerShell, from the repo folder (`C:\RetailLab`):

```powershell
# 1. Virtual environment and dependencies
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
pip install -e .

# 2. Settings: copy the example and edit DATA_ROOT, SQL_SERVER, etc.
Copy-Item .env.example .env
notepad .env

# 3. Data: extract BrightMart_dataset.zip so that you have
#    C:\RetailLab\data\Landing\..., Archive\ and Rejected\   (data\ is git-ignored)
#    then keep an untouched copy for resets (see "Reset the data" below)

# 4. Database
.\scripts\build_database.ps1 -Server localhost -Database RetailDW

# 5. Check everything is wired up
pytest
python -m brightmart run --as-of 2026-11-27 --dry-run
```

If `Activate.ps1` is blocked, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.

## Running the pipeline

```powershell
python -m brightmart run --as-of 2026-11-27            # Day 0: initial load
python -m brightmart run --as-of 2026-11-28            # then one day at a time
python -m brightmart run --as-of 2026-11-28 --source pos_sales
python -m brightmart run --as-of 2026-11-28 --dry-run  # list files, change nothing
```

The SQL Server Agent job runs `scripts\run_pipeline.ps1` at 06:15 (see `scripts\create_agent_job.sql`).

## Reset the data

Runs move files out of `Landing`, so to replay from Day 0 you need the untouched copy. Make it once,
right after extracting the dataset (`data_original\` is git-ignored):

```powershell
Copy-Item C:\RetailLab\data\Landing C:\RetailLab\data_original\Landing -Recurse
Copy-Item C:\RetailLab\data\README_DATA.md C:\RetailLab\data_original\
Get-ChildItem C:\RetailLab\data_original\Landing -Recurse -File | ForEach-Object {
    "{0} *{1}" -f (Get-FileHash $_.FullName).Hash.ToLower(),
        $_.FullName.Substring("C:\RetailLab\data_original\".Length).Replace('\', '/')
} | Set-Content C:\RetailLab\data_original\MANIFEST.sha256
```

Then, whenever you want to start again:

```powershell
.\scripts\reset_data.ps1          # asks first; -Force skips the question
```

It empties `Landing`, `Archive` and `Rejected` under `DATA_ROOT`, copies `Landing` back from
`<DATA_ROOT>_original`, and checks every file against `MANIFEST.sha256`. It does not touch the database
(rebuild that with `build_database.ps1`). This is the only script that deletes data files; the pipeline
itself only moves them.

## Configuration

All settings come from environment variables, loaded from `.env` (see `.env.example`).
File contracts live in `config\contracts\`. Nothing environment-specific is hard-coded.
See [ADR 0002](docs/adr/0002-data-root-as-setting.md).

## Design summary

See the decision notes in [`docs/adr/`](docs/adr/). TODO: summarise the final design here,
including the Power BI storage mode choice with model size and refresh time at 0.5M rows.

## Testing

```powershell
pytest              # unit tests (also run in GitHub Actions)
pytest -m e2e       # end-to-end against TEST_SQL_DATABASE
ruff check . ; ruff format --check .
```
