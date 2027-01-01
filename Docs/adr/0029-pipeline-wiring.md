# 0029. One run does bronze, silver, gold and the checks; a failed step skips only what needs it

- Status: Accepted
- Date: 2026-12-24

## Context

Brief 1.1: "All provided files are processed with one command". Brief 5.1: the SQL Server Agent job
"runs the whole pipeline at 06:15". Brief 5.4: "If one step fails, steps that don't depend on it still
run, and the run is marked as failed." Until now `python -m brightmart run` stopped at bronze. Silver,
gold and the checks were separate procedures, called one by one in the e2e tests.

Questions to settle:
- which files a run loads into silver;
- what one step depends on;
- what a failed check means for the run;
- how the step-by-step e2e tests keep working.

## Options considered

1. **Silver loads only the files this run loaded into bronze.** Simple. But a run that stops after
   bronze (killed, SQL Server stopped, a skipped step) leaves files in bronze that no later run picks up.
   Silver and gold would then be quietly incomplete.
2. **Silver loads every file still waiting**, that is, LOADED in bronze with no `audit.silver_load` row
   for that bronze table. Normally these are the day's files; after a failure also the earlier ones, in
   landing-date order.
3. **Stop the run at the first failed step.** Easy to reason about. But it breaks 5.4, and the checks
   would not show how far the warehouse got.
4. **Run every step whatever failed.** Sales checked against a store table that did not load are
   rejected as orphans and never re-checked: rows are lost to rejects.

## Decision

Options 2 and 5.4's rule, in `src/brightmart/transform.py` (`run_layers`), called by
`pipeline.run_day` after the bronze steps.

- **Order.** Silver goes by landing date: stores, categories, products, customers, sales, the
  re-check of late returns, then returns. Then gold: calendar (the run's date), stores, products,
  customers, sales fact, returns fact. Then the checks: `usp_reconcile_run`, `usp_score_run` (threshold
  from settings), `usp_reconcile_gold`.
- **One step per piece of work**, recorded in `audit.step_log`. A silver step names its file. Each
  step commits its own work.
- **Dependencies.** `NEEDS` lists what each step needs. A step whose dependency FAILED, was skipped,
  or whose source had a file FAILED in bronze this run, is SKIPPED with the reason ("waits for silver
  store_master (FAILED)"). Its files stay waiting, so the next run loads them. Every other step runs.
- **Checks always run.** A source that does not balance, or gold that differs from silver, fails its
  step and so the run. A low DQ score only alerts (returns score below 0.95 on every daily drop of the
  real data: failing those runs would make FAILED meaningless).
- **The procedures get the CURRENT run_id**, including for an earlier file loaded late. The gold
  watermarks read silver rows by run_id (ADR 0026), so late work is still picked up.
- **`--bronze-only`** (`bronze_only=True`) stops after bronze. The e2e tests that drive silver and
  gold procedure by procedure, with their own asserts per day, use it. So does anyone timing bronze
  alone.

## Consequences

- **One command takes a day from Landing to gold.** On the provided data, `run-all`: Day 0 28 s (bronze
  7.7 s, silver 16.5 s, gold 3.4 s, checks 0.25 s), each daily drop 0.5-1.2 s. A rerun writes nothing.
  Gold equals the totals proved procedure by procedure: 166,865 lines, net 4,980,576.86; 3,277 returns,
  73,810.68.
- **Recovery is automatic for silver and gold.** A run that stopped after bronze, or skipped steps,
  is finished by the next run (shown in `tests/e2e/test_pipeline_layers.py`).
- **Catching up several days in one run collapses history.** Silver keeps only the latest version, so
  a type 2 change between those days is not kept in gold (the test shows C002's Day 0 tier is missing).
  The normal daily schedule never does this. After a long outage, replay from Day 0 if the history
  matters.
- **A file that FAILED in bronze stays in its date's Landing folder.** Only a run for that date (or
  `run-all`) retries it. Until then only that run holds back the steps that need it.
- **Alerts (M4) read `DayResult.layers`:** sources unbalanced, sources below the threshold, gold checks
  failed, failed steps.
- A database whose bronze was loaded before this change has every file waiting: the first run loads
  them all at once. For a clean history, rebuild and replay with `run-all`.

## Later changes

- [ADR 0033](0033-failure-containment.md): `check dq_score` waits for `check reconcile_run`, and a file waits for
  an earlier file of the same table that failed.
- [ADR 0035](0035-crash-recovery.md): After a crash, `run-all` and `--catch-up` first run the unfinished day again,
  so its history is kept.
