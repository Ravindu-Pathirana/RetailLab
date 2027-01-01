# 0031. A SQL Server Agent job at 06:15 runs yesterday and catches up missed days

- Status: Accepted
- Date: 2026-12-24

## Context

Brief 5.1: "A SQL Server Agent job runs the whole pipeline at 06:15, and the warehouse tables the report
reads are loaded by 07:00."

The pipeline already runs a whole day with one command (`python -m brightmart run --as-of D`, ADR 0029), and
`scripts/run_pipeline.ps1` wraps it for the job. Points to settle:

- **Missed mornings.** It runs on a laptop. If the laptop is off at 06:15, Agent does not run the missed
  schedule later. The next morning, `run --as-of yesterday` would take only yesterday's folder. The older
  day's files would wait in Landing, and the newer day would land first. Gold must also run every day:
  skipped days collapse changes (ADR 0021).
- **Who runs it.** Agent cannot look up the laptop user's Azure AD login (error 15404). The job's step runs
  as the service account `NT Service\SQLSERVERAGENT`. That account can run the venv's python, read `.env`,
  write in `DATA_ROOT` (checked 2026-12-11), and is sysadmin on the instance (checked 2026-12-24).
- **Failure.** A failed run must be visible. A run refused by the lock (exit 3, ADR 0007) changed nothing,
  and must not look like a success.
- **Proof of "by 07:00".** Something must show that the job finished on time.
- **One definition.** If the job is changed by hand in SSMS, the repo no longer describes it.

## Options considered

1. **Job runs `run --as-of yesterday`** (the stub's plan). Simple. A missed morning leaves a day in Landing
   until someone runs it by hand, and then it lands after a newer day.
2. **Job runs `run-all --until yesterday`.** It catches up, in order. But `run-all` takes only dates that
   have files. A morning with no files gets no run row, so nothing records that the job ran.
3. **New option `run --as-of yesterday --catch-up`.** First it runs every earlier date still in Landing,
   oldest first, and stops at the first failed day (same rule as `run-all`). Then it runs yesterday, which
   always gets a run row, files or not.

For the job definition: hand-made in SSMS (not repeatable), or a script with `IF NOT EXISTS` (later changes
would never reach an existing job), or a script that **drops and creates** the job.

## Decision

Option 3. One job, **BrightMart daily pipeline**, defined only by `scripts/create_agent_job.sql`:

- Daily schedule at 06:15 (server time). Owner `sa`. Category `BrightMart`.
- One CmdExec step:
  `powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File C:\RetailLab\scripts\run_pipeline.ps1`.
  This runs `run --as-of <yesterday> --catch-up --trigger AGENT`.
- The step's result is the pipeline's exit code. 0 succeeded. Anything else failed: 1 run failed,
  2 settings, 3 lock refused (failed on purpose: a skipped scheduled run must be noticed).
- A failed step is retried **once, after 10 minutes**. That covers a manual run holding the lock and SQL
  Server restarting. A retry is a new run: files that failed stayed in Landing, so it takes them again. The
  worst case still ends before 07:00, because a daily run takes about 1 s.
- A failure that remains is written to the Windows event log and the job history. The e-mail alert comes
  from the pipeline (M4), not from Database Mail.
- The step's output (the pipeline's log lines; the wrapper copies Python's stderr to stdout) is kept in
  msdb for the last run: `EXEC msdb.dbo.sp_help_jobsteplog @job_name = N'BrightMart daily pipeline'`.
- The script is re-runnable. It drops the job (and its schedule) and creates it again, in one transaction.
  It is one batch with its settings in `DECLARE` lines at the top (job name, repo folder, extra arguments,
  start time, retries, enabled). The e2e test installs this same file with its own values.
- `run_pipeline.ps1` takes optional `-DataRoot` and `-Database`. They override `.env` for that run only,
  because real environment variables win (ADR 0002). The e2e test and the demo use them.
- `gold.vw_pipeline_run` gets `due_at` (as-of date + 1 day, 07:00, same as `vw_file_arrival`) and
  `is_on_time` (SUCCEEDED and finished by `due_at`). The health page and the mentor can see "loaded by
  07:00" per run.

## Consequences

- A morning the laptop was off is caught up the next morning, in date order, with no manual step.
- A file that keeps failing blocks the later days, and the job fails every morning until it is fixed. That
  is intended: later days hold deltas and corrections that must land after it.
- Re-running the script resets the job's history in msdb and switches the job on again. The runs
  themselves stay in `audit.etl_run`.
- The repo folder is a setting at the top of the script (`@repo`). If the repo moves, edit it and run the
  script again.
- If Python cannot start at all (venv broken), the job fails but the pipeline cannot send its e-mail. The
  alerts task (M4) must cover a missing morning run, e.g. by checking for the run row.
- Tests: `tests/unit/test_agent_job.py` checks the script and the wrapper as text in CI.
  `tests/e2e/test_agent_job.py` installs the job, starts it against `RetailDW_Test`, and checks the AGENT
  runs, the catch-up, and a lock refusal that fails the job (Agent needed, local only).

## Later changes

- [ADR 0032](0032-email-alerts.md): A broken Python still sends no e-mail. Only the job history and the Windows
  event log show it. This gap is known and open.
- [ADR 0035](0035-crash-recovery.md): `--catch-up` also runs days that a crash left unfinished, not only days with
  files in Landing.
