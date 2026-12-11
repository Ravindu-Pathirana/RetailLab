# Project Plan – BrightMart Retail Data Platform

10 working days, about 80 hours. Each **milestone** = one GitHub Milestone. Each **task** = one GitHub Issue = one branch = one pull request.
The `Req` column points to the brief's *Requirements and expected outcomes* section (e.g. `2.3` = area 2 Reliability, 3rd row).
Priority labels follow the brief: `must`, `should`, `stretch`.
Issues #1–#60 were created from this plan; #63–#70 were added later and are marked *(added)* below (#61 and #62 are pull requests).
Progress and approvals (IT / Mentor) are tracked in `Docs/BrightMart_Project_Tracker.xlsx`.

| # | Milestone | Days | Weight in brief |
|---|-----------|------|-----------------|
| M0 | Setup & data profiling | 1 | – |
| M1 | Ingestion → Bronze + Audit | 2–3 | Ingestion 10%, Reliability 15% |
| M2 | Silver + Data quality | 4–5 | Data quality 15% |
| M3 | Gold star schema | 5–6 | Data warehouse 20% |
| M4 | Orchestration, monitoring & recovery | 7 | Scheduling 10%, Reliability |
| M5 | Performance at 0.5M rows | 8 | Performance 10% |
| M6 | Power BI report | 9 | Power BI 10% |
| M7 | Documentation & demo | 10 | Engineering 10% + deliverables |

Testing is not a separate milestone: **every task ships with its tests** (Engineering practice 8.3).

---

## M0 – Setup & data profiling (Day 1)

| Task | Req | Label |
|------|-----|-------|
| Environment check: SQL Server 2025 Developer Edition + Agent, Power BI, ODBC 18, Python 3.11 or 3.12; grant Agent account `NT Service\SQLSERVERAGENT` Modify on `C:\RetailLab\data` (needs IT) | Before day 1 | `setup`, `must` |
| Repo setup: branch protection on `main`, labels, milestones, PR template | 8.1 | `setup`, `must` |
| Data profile of all 5 sources (`Docs/data_profile.md`) | 3.1 | `docs`, `must` |
| Read `README_DATA.md`; confirm the 5 contracts in `config/contracts/` match the real columns | 1.2 | `ingestion`, `must` |
| *(added #63)* Settings and secrets: `.env` from `.env.example` (DATA_ROOT, SQL, e-mail); `.env` git-ignored; nothing hard-coded | 8.1, 8.2 | `setup`, `must` |
| *(added #64)* Set up the data folder: dataset in `C:\RetailLab\data\Landing`, empty Archive and Rejected, plus an untouched copy for resets | 1.4, 1.5 | `setup`, `must` |

## M1 – Ingestion → Bronze + Audit (Days 2–3)

| Task | Req | Label |
|------|-----|-------|
| Audit tables: `etl_run`, `file_log`, `step_log`, `dq_error`, `dq_score`, `watermark` | 5.2 | `sql`, `must` |
| Bronze tables `stg.raw_*` (text columns + run_id, file_id, row_number) | – | `sql`, `must` |
| Readers for CSV, XLSX (2 sheets), nested JSON (flatten), JSON array | 1.1 | `ingestion`, `must` |
| Contract validation from YAML: file name, readable, required columns → Rejected with reason | 1.2 | `ingestion`, `must` |
| Schema drift: extra column loads, change is logged | 1.3 | `ingestion`, `should` |
| File mover: Landing → Archive / Rejected, same sub-path, never overwrite | 1.4 | `ingestion`, `must` |
| Bulk insert to bronze, rows + file status in **one transaction** | 2.3 | `ingestion`, `must` |
| Content hash: skip already-loaded and re-sent files (new name, same content) | 2.1, 2.2 | `reliability`, `must`/`should` |
| Run lock: second run exits without changes | 2.4 | `reliability`, `must` |
| CLI: `python -m brightmart run --as-of YYYY-MM-DD` (one day) plus a run-all command (Day 0 then each daily drop in date order) | 1.1, 1.5 | `ingestion`, `must` |
| Test: row counts in bronze = row counts in files | 1.1 | `test`, `must` |
| *(added #65)* Write audit rows from every step: run, file, step, row counts, errors | 5.2 | `ingestion`, `must` |
| *(added #66)* Unit tests (ruff + pytest) pass in CI on every push and PR | 8.3 | `ci`, `must` |

## M2 – Silver + Data quality (Days 4–5)

| Task | Req | Label |
|------|-----|-------|
| Silver tables `stg.clean_*`, typed, one row per business key | – | `sql`, `must` |
| Cleaning rules: trim/upper codes, standard payment/reason/tier, `$` prices, Is Active mapping | 3.1 | `dq`, `must` |
| Date parser: `YYYY-MM-DD`, `DD/MM/YYYY`, `YYYYMMDD` only; reject `N/A`, `yesterday`, `2026-02-30`, `12-03-26` | 3.1 | `dq`, `must` |
| Reject rules: missing qty/price, negative qty, orphan store/SKU/category/order, return qty > sold | 3.1 | `dq`, `must` |
| Warnings (load but flag): missing city | 3.1 | `dq`, `must` |
| Write every rejected row to `dq_error` (rule, column, bad value, source file) | 3.2 | `dq`, `must` |
| De-duplicate exact rows; corrections: latest landing date wins | 3.1 | `dq`, `must` |
| Reconciliation: received = rejected + duplicates + new + updates, per source per run | 3.3 | `dq`, `must` |
| DQ score per source per run in `dq_score` | 3.4 | `dq`, `must` |
| Unit tests for every cleaning and reject rule (use cases from `data_profile.md`) | 8.3 | `test`, `must` |

## M3 – Gold star schema (Days 5–6)

| Task | Req | Label |
|------|-----|-------|
| `dim_date` | 4.1 | `sql`, `must` |
| `dim_store`, SCD Type 1 (rename overwrites) | 4.3 | `sql`, `must` |
| `dim_product`, SCD Type 2 (price change, category move, inactive); Day 0 = first version | 4.2 | `sql`, `must` |
| `dim_customer`, SCD Type 2 (tier, city); unknown/inferred member for late-arriving customers | 4.2, 4.4 | `sql`, `must` |
| `fact_sales` (grain: one order line), net sales rounded half away from zero, cost from product version on order date | 4.1, 4.7 | `sql`, `must` |
| `fact_returns` (grain: one return line), returned value | 4.1 | `sql`, `must` |
| Walk-in sales kept (customer key = walk-in member) | 4.5 | `sql`, `must` |
| Incremental load with watermarks; corrected lines update in place | 4.4, 4.6 | `sql`, `must` |
| Reconciliation query: gold net sales = silver net sales to the cent | 4.7 | `test`, `must` |
| End-to-end test: load Day 0 + one daily drop into a test DB | 8.3 | `test`, `must` |
| *(added #67)* Wire the pipeline: one run does bronze, then silver, then gold through `scripts/run_pipeline.ps1` | 1.1, 5.1 | `ops`, `must` |
| *(added #68)* Reporting views in `sql/gold/320_reporting_views.sql` for Power BI | 7.1, 7.4 | `sql`, `must` |

## M4 – Orchestration, monitoring & recovery (Day 7)

| Task | Req | Label |
|------|-----|-------|
| SQL Server Agent job at 06:15 (`scripts/create_agent_job.sql`) | 5.1 | `ops`, `must` |
| E-mail alerts: failed run, missing expected file, low DQ score (smtp4dev/Papercut) | 5.3 | `ops`, `must`/`should` |
| Failure containment: independent steps still run, run marked failed | 5.4 | `ops`, `must` |
| Reprocess a single file; rebuild a single month, totals unchanged | 2.5 | `reliability`, `must`/`should` |
| Recovery: kill process / stop SQL Server mid-run, rerun is clean | 2.3 | `reliability`, `stretch` |
| Replay the 7 daily drops day by day and verify | 1.5 | `test`, `must` |
| *(added #69)* Expected-file calendar in config: which sources arrive each day (stores and products are not daily) | 5.3, 7.4 | `ops`, `must` |

## M5 – Performance at 0.5M rows (Day 8)

| Task | Req | Label |
|------|-----|-------|
| Large-data generator: deterministic (seed), same 5 sources, same DQ problem mix | Dataset | `perf`, `must` |
| Baseline timings: history load, daily run, monthly sales query | 6.1 | `perf`, `must` |
| Tuning (indexes / columnstore, batch size, `fast_executemany`) | 6.2 | `perf`, `must` |
| Performance report with laptop CPU / RAM / disk, before vs after | 6.1, 6.2 | `docs`, `must` |

## M6 – Power BI report (Day 9)

| Task | Req | Label |
|------|-----|-------|
| Model on reporting views + DAX measures (net sales, margin, AOV, return rate, walk-in share) | 7.1 | `powerbi`, `must` |
| Pages answering the 7 business questions | 7.1 | `powerbi`, `must` |
| YoY, MTD, YTD time intelligence | 7.3 | `powerbi`, `must` |
| Pipeline-health page (last load, failed runs, rejects by rule, late files, DQ scores) | 7.4 | `powerbi`, `must` |
| Row-level security per region, tested with "View as" | 7.5 | `powerbi`, `must` |
| Check report numbers against SQL queries | 7.2 | `test`, `must` |
| Storage mode decision with model size + refresh time at 0.5M | 7.6 | `docs`, `must` |

## M7 – Documentation & demo (Day 10)

| Task | Req | Label |
|------|-----|-------|
| README: setup, how to run, design summary | Deliverables | `docs`, `must` |
| Architecture diagram + ERD | Deliverables | `docs`, `must` |
| At least 5 ADRs (4 exist, e.g. add: date-format rule, late-arriving customers, storage mode) | Deliverables | `docs`, `must` |
| Data dictionary for warehouse tables | Deliverables | `docs`, `must` |
| Runbook: rerun, reprocess a file, rebuild a month, meaning of each alert | Deliverables | `docs`, `must` |
| Rebuild DB from scripts on an empty server (`scripts/build_database.ps1`) | 8.4 | `sql`, `must` |
| Demo script: run, break and recover, answer business questions | Deliverables | `docs`, `must` |
| Stretch: e2e test in CI (SQL Server service container) | 8.3 | `ci`, `stretch` |
| *(added #70)* Upload documents and .pbix to SharePoint 04-Intern-Deliverables | Deliverables | `docs`, `must` |
