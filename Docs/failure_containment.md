# Containing failures

Brief 5.4: "If one step fails, steps that don't depend on it still run, and the run is marked as failed."
Design: [ADR 0029](adr/0029-pipeline-wiring.md) (the steps) and [ADR 0033](adr/0033-failure-containment.md)
(what a failure holds back). Code: `src/brightmart/transform.py` (`NEEDS`) and `src/brightmart/pipeline.py`.

## What each step needs

A step runs unless a step it needs FAILED or was skipped in the same run. Then it is SKIPPED with the
reason ("waits for silver pos_sales (FAILED)"), and its work waits for the next run. A file that FAILED in
bronze counts as a failed silver load of its tables. Steps not listed here need nothing, so they always run.
`tests/unit/test_failure_containment_doc.py` keeps this table equal to `transform.NEEDS`.

| Step | Needs |
| --- | --- |
| `silver erp_product` | `silver erp_category` |
| `silver pos_sales` | `silver store_master`, `silver erp_product` |
| `silver recheck_late_returns` | `silver pos_sales` |
| `silver returns` | `silver pos_sales`, `silver recheck_late_returns` |
| `gold dim_store` | `silver store_master` |
| `gold dim_product` | `silver erp_category`, `silver erp_product` |
| `gold dim_customer` | `silver crm_customer`, `silver pos_sales` |
| `gold fact_sales` | `silver pos_sales`, `gold dim_date`, `gold dim_store`, `gold dim_product`, `gold dim_customer` |
| `gold fact_returns` | `silver returns`, `gold fact_sales` |
| `check dq_score` | `check reconcile_run` |

Two more rules:

- A silver load also waits for an **earlier file of the same table** that FAILED or was skipped in the run.
  Files of one table load in landing-date order.
- A **check that finds a difference** (a source unbalanced, gold not equal to silver) fails the run but
  holds nothing back. Only a check that breaks does.

## What happens when something fails

| What fails | What still runs | What waits | Run | Next run |
| --- | --- | --- | --- | --- |
| One file cannot be loaded (held open by another program, bronze insert fails) | every other file, and their silver and gold | the silver loads of that source and what needs them; the file stays in Landing | FAILED, RUN_FAILED mail | loads the file, then everything that waited |
| A whole file is rejected (wrong name, columns, unreadable) | everything; it is moved to Rejected | nothing | SUCCEEDED (it is the pipeline working); score 0, DQ mail | nothing to do; a corrected file is loaded when it arrives |
| A silver load fails | the other tables; earlier dates | what needs that table, and later files of the same table | FAILED | loads the waiting files in date order |
| A gold step fails | the other dimensions, the checks | the facts that need it; `check reconcile_gold` FAILS (gold is behind silver) | FAILED | loads gold; every check passes |
| `check reconcile_run` breaks | `check reconcile_gold` | `check dq_score` | FAILED | runs both |
| A check finds a difference | the other checks | nothing | FAILED | (the cause must be found: a real difference) |
| The files waiting for silver cannot be listed | `gold dim_date`, the checks | every silver load and the gold steps that need silver | FAILED (step `silver plan`) | loads everything waiting |
| An alert cannot be sent | everything | nothing | unchanged; alert_log FAILED | — |
| A day fails in `run-all` / `--catch-up` | the days before it | the days after it (their deltas must land after it) | FAILED | starts again at that day |
| The process is killed, SQL Server stops | nothing more (the open transaction is rolled back, the lock released) | everything after that point | closed as FAILED "Abandoned" by the next run | runs that date again before any later date, even with its files already in Archive, then goes on (ADR 0035) |

Rows that wait are counted in `audit.reconciliation.rows_waiting` (`gold.vw_reconciliation`), not as
unexplained, and they are not scored until a run checks them.

## Showing it (the demo)

Hold one of the day's files open in another program, run the day, then close the file and run it again.
Excel does this for a workbook, or from PowerShell:

```powershell
$file = "C:\RetailLab\data\Landing\pos_sales\2026\11\28\sales_20261128.csv"
$handle = [System.IO.File]::Open($file, 'Open', 'Read', 'None')    # no sharing, like Excel
python -m brightmart run --as-of 2026-11-28                         # exit code 1: the run is FAILED
$handle.Close()
python -m brightmart run --as-of 2026-11-28                         # exit code 0: what waited is loaded
```

The first run prints the FAILED file, the steps SKIPPED with "waits for ...", and the RUN_FAILED alert.
Look at it with:

```sql
SELECT step_name, status, error_message FROM audit.step_log WHERE run_id = <run> ORDER BY step_id;
SELECT source_name, rows_received, rows_waiting, is_balanced FROM audit.reconciliation WHERE run_id = <run>;
```
