# 0033. A failure stops only what depends on it; the work left waits for the next run

- Status: Accepted
- Date: 2026-12-24

## Context

Brief 5.4: "If one step fails, steps that don't depend on it still run, and the run is marked as failed."

Most of this has been built already, task by task:

- **Files** (Task 11, 14): each file is its own bronze step and transaction. A file that fails stays in
  Landing, and the other files go on.
- **Steps** (Task 67, ADR 0029): `transform.NEEDS` lists what each silver, gold and check step needs. A
  step whose dependency failed is SKIPPED with the reason, and everything else runs. The checks always
  run, and any FAILED step makes the run FAILED.
- **Days** (Task 14, 36): `run-all` and `--catch-up` stop at the first FAILED day.
- **Runs** (Task 13, 37): a run killed half-way is closed as FAILED by the next run (lock.py), and its
  files wait. An alert that fails never changes the run.

Task 38 tried each of these with a real failure: a sales file held open by another program, as Excel
holds a workbook. That showed four gaps:

1. **A skipped silver load looked like lost rows.** Reconciliation counts the rows received in bronze. The
   returns that waited for the sales therefore came out as `rows_unexplained` > 0, so `check
   reconcile_run` failed with "does not balance". The DQ score also counted those rows as fit to use
   (score 1.0) before any rule had checked them.
2. **The DQ score could run after its reconciliation broke.** It is made from the run's reconciliation
   rows. With none, it scores nothing and alerts nothing, and nothing says why.
3. **A later file of a table could load before an earlier one that failed.** For example, Day 1's
   customer delta could load while Day 0's waits. Silver keeps the latest landing date either way, but
   the earlier file's changes then count as "outdated", and the history order is lost.
4. **An unreadable file was reported as missing.** A file that cannot be opened has no hash, so it has no
   `audit.file_log` row. The missing-file alert reads `file_log`, so it sent FILE_MISSING for a file
   that was sitting in Landing.

Two smaller points: if the list of files waiting for silver could not be read, the run stopped before
gold and the checks. And "a check failed" mixed up a check that *found a difference* with a check that
*broke*.

## Options considered

1. **Stop the run at the first failure.** Simple, and nothing runs on half the input. But this is what
   the brief rules out: a broken stores file would also stop customers, products and the checks.
2. **Run every step whatever fails.** The most steps run. But the facts would be built without their
   dimensions (THROW 50102, or worse, rows keyed to old versions), and the returns would be checked
   without their sales (every return an orphan, rejected for good).
3. **A dependency list per step; dependants wait, and their work stays for the next run** (Task 67's
   design), with the four gaps closed. Steps that wait are not lost: their files stay "waiting for
   silver" (LOADED in bronze, no `audit.silver_load` row), which the next run picks up first.

## Decision

Option 3. On top of ADR 0029:

- **Waiting rows are counted, not unexplained.** `audit.reconciliation.rows_waiting` holds the bronze
  rows of the run's files that have no silver load yet. This uses the same test as
  `transform.waiting_for_silver`. The balance is now received = rejected + duplicates removed + new +
  updates + **waiting**. The DQ score judges only the rows checked, that is received minus waiting. A
  source whose rows all wait gets no score in that run; it is scored by the run that loads them.
  Anything else that does not add up is still `rows_unexplained` and fails the run.
- **`check dq_score` needs `check reconcile_run`.** If the reconciliation breaks, the score is SKIPPED with
  the reason.
- **A check that finds a difference fails the run but holds nothing back.** Its rows exist; they just
  don't add up. Only a step that breaks (raises) or is skipped holds back the steps that need it.
- **Files of one table load in landing-date order.** A silver load waits for an earlier file of the same
  table that FAILED or was skipped in the same run. A file that failed in *bronze* doesn't hold back an
  older file of its table that is already in bronze, because that file comes first anyway.
- **"silver plan".** If the waiting files cannot be listed, one FAILED step of that name holds back the
  silver loads. Gold steps that need silver wait, and the calendar and the checks still run.
- **A file the run found is never "missing".** The alerts add every file the run found in Landing to the
  arrived sources. A file that failed before it was logged is named by RUN_FAILED instead.

What is deliberately *not* contained:

- **Days.** `run-all` and `--catch-up` still stop at the first FAILED day. The next day's deltas and
  corrections must land after it, so loading them first would build history in the wrong order (ADR
  0008, 0031).
- **Gold is behind silver after a gold step fails.** `check reconcile_gold` compares the whole warehouse,
  so it FAILS and shows the difference. Being behind is exactly what it must report.
- **A process that is killed, or a SQL Server that goes away**, stops the run: nothing is left to run the
  steps. The next run closes the run row as FAILED, and loads what was left.

## Consequences

- A failure reads the same everywhere. The step says FAILED and why. Every step that needed it says
  "waits for X (FAILED)". The run is FAILED with that text in `audit.etl_run.message` and in the
  RUN_FAILED mail. The reconciliation says how many rows wait.
- Recovery needs no manual step. Fix the cause (close the file, start SQL Server) and run again: the
  waiting files load first, in date order, and the checks pass.
- One gold load after a failed day sees two days of changes at once, so SCD2 history collapses those
  changes into one version (ADR 0021, 0022). This is already the case for skipped days.
- `audit.reconciliation` gained a column. The guarded upgrade block in `sql/audit/010` remakes the two
  computed columns. `gold.vw_reconciliation`, the data dictionary and `sql/README.md` show it.
- `Docs/failure_containment.md` lists what each step needs and what happens for each kind of failure. A
  unit test keeps its table equal to `transform.NEEDS`.
- e2e proof: `tests/e2e/test_failure_containment.py` holds a file open for real (a Windows handle with no
  sharing), then checks the next run.

## Later changes

- [ADR 0035](0035-crash-recovery.md): `run-all` and `--catch-up` run a failed day again before any later day, so
  its history is not merged with the next day's. That can still happen with `run --as-of` for a later day.
