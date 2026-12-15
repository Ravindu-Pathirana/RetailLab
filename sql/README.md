# SQL scripts

Run in file-name order to rebuild `RetailDW` on an empty server:

```powershell
.\scripts\build_database.ps1 -Server localhost -Database RetailDW
```

| Folder | What lives here |
| --- | --- |
| `00_setup` | Database and schemas |
| `audit` | `etl_run`, `file_log`, `step_log`, `dq_error`, `dq_score`, `watermark`, `reconciliation` (`010`); views such as `v_schema_drift` (`020`) |
| `bronze` | One table per source, every column NVARCHAR, exactly as delivered |
| `silver` | Typed, standardized, de-duplicated tables + load procedures |
| `gold` | Star schema: dimensions (SCD2 for product/customer), facts, views for Power BI |

Rules of thumb:

- Every script must be **re-runnable** (`IF OBJECT_ID(...) IS NULL`, `CREATE OR ALTER`).
  `tests/unit/test_sql_scripts.py` checks this in CI, plus that every folder here is in the build.
- Number files so the build order is obvious (`100_`, `110_`, ...).
- Files marked `TODO` are placeholders for you to design.
