# 0032. The pipeline sends its own e-mail alerts after each run, one per kind of problem

- Status: Accepted
- Date: 2026-12-24

## Context

Brief 5.3: "A failed run, a missing expected file or a low data-quality score sends an e-mail. If the laptop
cannot reach a mail server, use a local test mail server (for example smtp4dev or Papercut) and show the
e-mail it received." The brief's "Should" list includes "alert a low data-quality score".

What the pipeline already knows after a run (ADR 0029): the run's status, every file's outcome, every
step's status and error (`DayResult`), and the DQ score per source in `audit.dq_score` (ADR 0017).

Points to settle:

- **Who sends.** Python (SMTP settings already in `.env`) or SQL Server Database Mail (needs a mail
  profile and an Agent operator; it would only know what the Agent job knows: exit code non-zero).
- **"Missing expected file".** Not every source comes every day. In the data, customers, sales and returns
  arrive daily. Stores came on 27 and 30 Nov and products on 27 and 29 Nov: a full snapshot only when
  something changed. Expecting five files a day would alert on most days.
- **How many mails.** One per run, or one per problem.
- **A mail server that is down** must not break or fail a run whose data loaded fine.
- **A run that cannot start** (SQL Server stopped) has no run row and no audit tables.

## Options considered

1. **Database Mail from the Agent job** (notify an operator on failure). No code, but it covers only
   "the job failed". It knows nothing about missing files or DQ scores, and needs a mail profile.
2. **Python after each day's run**, using the run's result and the audit tables, with smtplib.
3. Both.

For the expected files: a calendar of weekdays per source (nothing in the data says which weekday), or a
simple rule per source in its contract.

## Decision

Option 2, in `src/brightmart/alerts.py`, called by `pipeline.run_day` **after** the run is recorded, so an
alert reads the final status.

- **Expected files** come from a new contract key `arrival`. `daily` (crm_customers, pos_sales, returns):
  a file is expected for every business date. `on_change` (store_master, erp_products): a snapshot is
  expected until the first one is loaded, then only when the source sends one. A file "arrived" if
  `audit.file_log` has a row for the source and date with any status, so a rerun of the date does not
  report its files missing. A rejected file is not missing: it scores 0, so the DQ alert reports it.
- **One e-mail per kind** per run, in this order:
  - `RUN_FAILED`: the failed files and the failed or skipped steps, with their errors.
  - `FILE_MISSING`: which sources, the folder and the file name pattern expected.
  - `DQ_SCORE_LOW`: score, counts, and the 3 rules that rejected most rows per source below the threshold.

  A reader can act on each mail alone, and the runbook can explain each kind. At most 3 mails a day.
- **Audit.** Every alert is a row in `audit.alert_log` (type, subject, body, recipients, status, error):
  - `SENT`: the mail server took it.
  - `FAILED`: it did not. The error is logged, and the run's status and exit code are not changed.
  - `NOT_SENT`: `ALERT_TO` is empty. Tests set it to "", so they never mail.
- **Run could not start.** The CLI catches the error, mails `RUN_NOT_STARTED` (no database needed) and
  exits 1.
- **Lock refused (exit 3)** sends no mail: the job retries 10 minutes later (ADR 0031), and the job history
  shows it.
- Mail settings stay in `.env`: `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER` (empty = no login, smtp4dev),
  `ALERT_FROM`, `ALERT_TO` (comma-separated).

## Consequences

- The three alerts in the brief are mailed with the details needed to act, and they can be queried later.
- Adding a source means choosing its `arrival` in the contract. A unit test checks the calendar against the
  real data.
- A missed day that never ran (laptop off) is caught up by the next run (ADR 0031). Its missing files are
  reported then.
- If the venv or Python itself is broken, nothing is mailed; only the Agent job history shows the failure.
  Database Mail on the job could close that gap later.
- Tests: `tests/unit/test_alerts.py` (rules, texts, sending through an in-process fake SMTP server,
  `tests/fake_smtp.py`, an unreachable server, a dead database, a run that cannot start), and
  `tests/e2e/test_alerts.py` (real runs on the fixture days against `RetailDW_Test`).

## Later changes

- [ADR 0033](0033-failure-containment.md): A file that was found but could not be read is not reported as missing.
- [ADR 0034](0034-reprocess-file-rebuild-month.md): A reprocess or a rebuild sends only `RUN_FAILED`.
- [ADR 0037](0037-expected-file-calendar.md): A source can also be `weekly`, and every contract has a due time.
