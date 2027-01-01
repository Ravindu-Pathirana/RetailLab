# 0008. A run is one business date; a replay goes oldest first and stops at a failed day

- Status: Accepted
- Date: 2026-12-15

## Context

The brief asks for all provided files to be processed with one command (Ingestion, 1.1), and for
the seven daily drops to be replayable day by day, each run picking up only that day's files (1.5).
The data has an order: CRM sends a FULL extract on Day 0 and DELTAs after, corrections are "latest
landing date wins", and products and stores arrive only on some days. Two questions follow: what
does a run mean in the audit trail, and what should a replay do when one day goes wrong?

## Options considered

1. **One run for everything in Landing:** one `etl_run` row, files in any order. Simple, but the
   audit trail cannot say which business date a run covered, and a DELTA could be loaded before its FULL.
2. **One run per business date, and a replay that carries on past a failed day.** It finishes
   more files, but a later correction can land before the earlier file it corrects. That breaks
   "latest landing date wins" without any error.
3. **One run per business date, and a replay that stops at the first failed day.**

## Decision

Option 3.

- `run --as-of D` processes only the folders for date D and records one `audit.etl_run` row (its
  `message` summarises the files, e.g. `3 files: 2 LOADED (531 rows), 1 REJECTED`). A date with no
  files still gets a row, so the scheduled run is visible.
- `run-all` lists every date that has files waiting in Landing and runs them oldest first, under
  one lock (ADR 0007), one `etl_run` row per date. It stops at the first day that ends FAILED.
- Inside a day, one file failing never stops the others (brief: "the rest of the run continues").
- **What counts as FAILED:** a run is FAILED only when a file failed to load (it stays in Landing),
  or when the run itself broke. A REJECTED file (bad name, unreadable, missing column) or a skipped
  duplicate is the pipeline working as designed. The run is SUCCEEDED, and the rejection is in
  `file_log`, in the Rejected folder, and later in the data-quality alert.

## Consequences

- The audit trail answers "what happened on date D" with one row, and replays are reproducible:
  the same Landing gives the same runs in the same order.
- After a failed day, later days wait in Landing until it is fixed; the next `run-all` resumes
  from the failed day, because finished days have moved out of Landing.
- A rejected file does not turn the Agent job red. It must be noticed through the data-quality
  score and alerts (M5), not through the job status.
- Silver, gold and data quality are added as later steps of the same day's run (M2–M5).

## Later changes

- [ADR 0029](0029-pipeline-wiring.md): Silver, gold and the checks are part of the day's run. A failed step there
  also makes the run FAILED.
- [ADR 0032](0032-email-alerts.md): The alert e-mails are built. A rejected file lowers the data-quality score, and
  a low score sends one.
- [ADR 0035](0035-crash-recovery.md): A day can also be unfinished after its files left Landing (a crash in silver
  or gold). `run-all` finds such a day and runs it again first.
