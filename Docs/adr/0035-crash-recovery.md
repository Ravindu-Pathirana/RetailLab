# 0035. After a crash, the next run finds the unfinished dates and runs them again in order

- Status: Proposed
- Date: 2026-12-25

## Context

Brief 2.3: "If SQL Server is stopped mid-run or the process is killed, a rerun finishes with no lost or
duplicated data." It is in the brief's Stretch list.

What already protects a run:

- A file's bronze rows and its LOADED row commit in one transaction. The file moves to Archive only after
  that commit (ADR 0003). A killed process leaves an open transaction, and SQL Server rolls it back.
- The run lock is owned by the session (ADR 0007). When the process dies, the lock goes with it.
- The next run closes the RUNNING `etl_run` and `step_log` rows it finds as FAILED, "Abandoned"
  (`close_abandoned_runs`, under the lock).
- Every silver, gold and check step is one transaction, and each is idempotent. Silver catches up any
  LOADED file without a `silver_load` row (ADR 0029).

What a test of every crash point showed (`tests/e2e/test_crash_recovery.py`, before this change):

- A crash **during the bronze insert** or **before the move to Archive** recovered cleanly. The insert was
  rolled back, or the file was recognised by its hash, SKIPPED and archived.
- A crash **after the files were archived** (in silver, gold or the checks, or SQL Server gone) left Day 0
  with no file in Landing. `run-all` and `--catch-up` only looked at Landing, so they ran Day 1 next. Day
  0's waiting rows were then loaded by Day 1's run, in **one gold load over two days**. Customer C002
  changed tier on Day 1, so its Day 0 version was overwritten instead of kept: SCD2 history was lost.

There was one more question: how to test "SQL Server is stopped" on the laptop. The user has no rights on
the SQL Server service (the service ACL gives interactive users no start/stop right), and stopping it
would also stop the other test sessions.

## Options considered

1. **Leave it to the operator**: after a crash, run the unfinished date by hand with `run --as-of`. That is
   easy to forget, and the Agent job's `--catch-up` would still go on to the next date and collapse the
   history.
2. **Move the files back to Landing** after a crash. Archive must never be changed by hand (ADR 0006), and
   the hash check would skip them anyway.
3. **Mark the date "to do" in a new table**, cleared at the end of a successful run. This is a second
   record of what `audit.file_log`, `audit.etl_run` and `audit.silver_load` already say.
4. **Derive the unfinished dates from the audit tables** and add them to the dates `run-all` and
   `--catch-up` run.

For the test of a stopped server:

- (a) Stop the service: not possible without admin rights.
- (b) Kill the process from a test: this covers "the process is killed", but not a server that goes away
  while the process lives on.
- (c) Kill the process's sessions on the server (`KILL`, found by `host_process_id`): the client sees
  exactly what a stopped server does to it ("Communication link failure"), and the server rolls back the
  open transactions and drops the session lock.

## Decision

- **A date is unfinished** (`pipeline.unfinished_dates`) when it has a LOADED file and either:
  - no SUCCEEDED DAILY run of that date since the file was loaded (`run_id >= file_log.run_id`; an older
    run of the date proves nothing), or
  - a file with no `audit.silver_load` row (it never reached silver).
- **`run-all` and `run --catch-up` run the dates waiting in Landing and the unfinished dates**
  (`pipeline.dates_to_run`), oldest first, and still stop at the first FAILED day. The unfinished date is
  run again with no files in Landing: silver catches up its waiting files, then its gold and checks run on
  its own day, before any later date.
- **A `--bronze-only` run** leaves silver out on purpose, so for it only the run status counts.
- **`--dry-run` lists only the Landing dates**: it does not connect to the database.
- **The crash test** (`tests/crash.py`, `python -m tests.crash <point> <cli args>`) runs the real CLI in a
  child process and ends it with `os._exit` at a chosen point: during the bronze insert, before the move,
  after the silver, gold or check procedure has run but before its step commits. For `server_gone` it KILLs
  every session of the process on the server (option c) and lets the process go on.

## Consequences

- One `run-all` (or the next morning's Agent job) after a crash gives the same warehouse as a run with no
  crash. The e2e test compares every layer after each of the 6 crash points with a run that did not crash.
  The layers compared are bronze rows per file, `file_log`, silver checksums, findings, every
  dimension version, facts, and the files on disk.
- The crashed run stays in `audit.etl_run` as FAILED "Abandoned". The date then has a second, SUCCEEDED
  run: the history shows what happened.
- A date that keeps failing (for example a gold step that always breaks) is run again by every `run-all`,
  and later dates wait behind it. This is on purpose: a later day must never be loaded before an earlier
  one is complete. The FAILED run and its RUN_FAILED mail show it.
- When SQL Server goes away, the process cannot write its FAILED row either. It logs "Run stopped" and
  exits 1, and the RUN_FAILED mail is tried. Its run row is closed by the next run, as for a killed
  process.
- Stopping the real service is not tested, only its effect on the client. A real stop can also lose the
  transactions in flight on other sessions. SQL Server's own recovery handles those at start-up, and every
  write of the pipeline is in a transaction.
- Real data: three crashes in a row were run, then one `run-all`. The crashes were during the 168,831-row
  history insert, at Day 0's fact load, and the server sessions killed during 28 Nov. That `run-all` ran 28
  Nov again, then the 6 later days, all SUCCEEDED, in 5.7 s. Gold came out equal to a clean replay
  (166,865 lines / 4,980,576.86, 3,277 returns / 73,810.68, 2,754 customer rows with 162 versions), and
  `check-counts` passed.
