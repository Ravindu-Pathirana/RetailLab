# 0017. DQ score: the share of rows received that are fit to use, from the reconciliation counts

- Status: Accepted
- Date: 2026-12-18

## Context

Requirement 3.4: "A data-quality score per source per run is stored and shown in the report." The brief also
asks to "alert a low data-quality score" (Should), and the report must answer "what is each source's
data-quality score?" (question 7). The brief does not say how the score is computed.

What we have after Task 23 (ADR 0016):

- `audit.reconciliation` holds, per source per run: rows received, rejected, duplicates removed (duplicate
  + outdated), new, updates, warned, and whole files rejected or skipped.
- `audit.dq_score` (Task 5) is an empty table with `rows_checked`, `rows_rejected`, `rows_warned`, `score`
  (0 to 1), `threshold` and a computed `is_below_threshold`.
- The setting `DQ_SCORE_ALERT_THRESHOLD` (default 0.95) is in `.env` and `config.Settings`.

## Options considered

1. **Formula.**
   - (a) Valid rows only: `(received - rejected) / received`.
   - (b) Valid rows, with a warned row counting half: `(received - rejected - 0.5 x warned) / received`.
   - (c) An average of several measures (completeness, validity, uniqueness, timeliness), each scored
     on its own.
2. **Duplicates.** (a) Lower the score. (b) Leave them out.
3. **A source with no rows in the run.** (a) No score. (b) Always 0. (c) 0 if a file of it was rejected
   whole, otherwise no score.
4. **The threshold.** (a) Written in the SQL. (b) Passed in from the settings and stored with each score.
5. **Where the counts come from.** (a) Counted again from `dq_error` and bronze. (b) Read from
   `audit.reconciliation`.

## Decision

1. **`score = (rows_checked - rows_rejected - 0.5 * rows_warned) / rows_checked`** (1b), rounded to 4
   decimals. `rows_checked` is the rows received.
   - A rejected row counts 0: it is not loaded.
   - A warned row counts 0.5: it is loaded, but it has a gap (a missing city).
   - Option (a) would hide warnings completely. Option (c) needs measures and weights the brief does not
     define, and a single share is easier to explain in the demo: "99 of every 100 rows were usable".
2. **Duplicates removed do not lower the score** (2b). Most of them are full snapshots sent again by design
   (130 of 147 products on 29 Nov, 11 of 13 stores on 30 Nov). The silver load cannot tell those apart
   from copies inside one file, so counting them would punish a source for its delivery format.
3. **A source with no rows** (3c). If a file of it was rejected whole, it scores 0: nothing usable
   arrived. The new column `files_rejected` shows why. If it only had a re-sent file skipped, or only
   late returns of an earlier run loaded, there is nothing to score, so it gets no row.
4. **The threshold is a parameter** (4b), `DQ_SCORE_ALERT_THRESHOLD`, stored with each score. A later
   change of the setting does not change what an earlier run was judged against. A score equal to the
   threshold passes.
5. **The score is made from `audit.reconciliation`** (5b), so the two can never disagree.
6. **`audit.usp_score_run @run_id, @threshold, @sources_below OUTPUT`**, in `sql/audit/030_dq_score.sql`.
   Call it after `audit.usp_reconcile_run`. Running it again replaces the run's scores. The pipeline call
   is Task 67, and the e-mail for a low score belongs to the alerts task.
7. **View `audit.v_dq_score`** adds the run's date and status, for the report page and the alert.

## Consequences

Real data (all 28 files, one run per landing date, `tests/e2e/test_row_rules_real_data.py`):

| Date | store_master | erp_products | crm_customers | pos_sales | returns |
| --- | ---: | ---: | ---: | ---: | ---: |
| 27 Nov | 1.0000 | 0.9935 | 0.9884 | 0.9887 | 0.9910 |
| 28 Nov | | | 1.0000 | 0.9930 | **0.9146** |
| 29 Nov | | 1.0000 | 0.9844 | 1.0000 | **0.9286** |
| 30 Nov | 1.0000 | | 1.0000 | 1.0000 | **0.8721** |
| 1 Dec | | | 1.0000 | 0.9545 | **0.8372** |
| 2 Dec | | | 1.0000 | 1.0000 | **0.8256** |
| 3 Dec | | | 0.9878 | 0.9876 | **0.8471** |
| 4 Dec | | | 0.9857 | 0.9940 | **0.8235** |

- With the default threshold of 0.95, the returns are below it on the 7 daily runs (in bold). Each daily
  returns file has 6–15 rejected rows out of about 85: returns of more than was sold, orphans and invalid
  dates. That is a real finding for the demo, not noise. Every other source stays above 0.95.
- The lowest sales score, 0.9545 on 1 Dec, is just above the threshold: 9 rejected rows out of 198.
- The score is only as good as the rules. A problem that no rule catches does not lower it.
- The weight 0.5 is a choice. It lives in one place (the procedure), and the counts are stored beside
  the score, so it can be recomputed if the weight ever changes.

## Later changes

- [ADR 0033](0033-failure-containment.md): `rows_checked` is the rows received minus the rows still waiting for
  silver. A source whose rows all wait gets no score in that run.
