# 0007. One run at a time: a SQL Server application lock

- Status: Accepted
- Date: 2026-12-15

## Context

The brief (Reliability, "Prevent overlapping runs") expects a second run started while one is active
to exit **without changing anything**. Two runs at once could both pass the content-hash check
(ADR 0003) and race to load the same file, move the same file, or rebuild the same gold rows. Runs
start from the SQL Server Agent job at 06:15 and by hand from a terminal, possibly from more than
one place. A run can also die halfway (process killed, laptop asleep, SQL Server stopped), and that
must never block the next day's run.

## Options considered

1. **Lock file in a folder** (create it exclusively, delete it at the end). Simple, but a killed
   process leaves the file behind, so every crash needs a person to delete it, or a guess at
   "stale after N minutes" that is wrong for a slow 0.5M-row run.
2. **A RUNNING row in `audit.etl_run`** (refuse to start if one exists). It has the same stale-row
   problem as a lock file, and two runs can both read "none running" and both insert one, unless
   that is locked too.
3. **SQL Server application lock** (`sp_getapplock`): an exclusive lock on a name
   (`brightmart:pipeline`), owned by a session, asked for with no wait. SQL Server releases it
   when the session ends, however it ends.

## Decision

Option 3. `brightmart.lock.pipeline_lock` takes the lock on a connection used for nothing else
(autocommit, `@LockOwner = 'Session'`, `@LockTimeout = 0`) before the run writes anything, and
holds it until the run ends. If it is not granted, the run raises `RunAlreadyActiveError` and exits
with **code 3**, having written nothing: no `etl_run` row, no file moved. The message names the
latest RUNNING run as a hint.

Once a run holds the lock, any `etl_run` row still RUNNING cannot be active, so it belongs to a run
that died. `close_abandoned_runs` marks it FAILED ("Abandoned: …"). Its finished files stay loaded,
and the file it was loading was already rolled back (ADR 0003).

## Consequences

- No stale locks: a killed process frees the lock within moments (tested by killing a real
  process that held it). SQL Server stopped means no run can work anyway, and the lock goes with it.
- The lock lives in the pipeline's database: runs against `RetailDW` and `RetailDW_Test` do not
  block each other, which keeps the e2e tests independent of a real run.
- Every command that changes data (run, run-all, reprocess a file, rebuild a month) must take the
  same lock. `--dry-run` only reads files and does not.
- The Agent job shows a refused run as a failed step (exit code 3). That is on purpose: a scheduled
  run that did nothing must be noticed, and the next run picks up the files that are still in Landing.
- One extra connection per run, idle for the whole run.
