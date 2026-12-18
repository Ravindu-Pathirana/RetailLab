# 0018. Testing the SQL rules: behaviour against SQL Server, completeness in CI

- Status: Proposed
- Date: 2026-12-18

## Context

Brief 8.3 asks for unit tests that run on every push (CI), and the plan's Task 25 asks for "unit tests for
every cleaning and reject rule (use cases from `data_profile.md`)".

The rules are not Python. They are SQL Server objects:

- the cleaning functions and `silver.standard_value` (ADR 0010);
- the date parser (ADR 0011);
- 68 reject rules and 3 warnings in `silver.fn_reject_*` / `fn_warn_*` (ADR 0012, 0013);
- the silver load that applies them (ADR 0015).

The only true test of a rule is to run it on SQL Server. CI (GitHub, `windows-latest`) has no SQL Server, and
running one there is a Stretch goal.

## Options considered

1. **Copy each rule into Python and unit-test the copy in CI.** The tests run on every push, but they test a
   copy, not the SQL that runs. The two can drift apart without any test failing.
2. **Run SQL Server in CI** (service container or LocalDB). This is the real test on every push, but it is a
   Stretch goal: Linux containers do not run on the Windows runner, and LocalDB needs the build scripts to
   work there. It is too much work for M2.
3. **Two layers.**
   - Behaviour tests against SQL Server (`pytest -m e2e`, local, against `RetailDW_Test`). Every case runs in a
     transaction that is rolled back.
   - CI tests that read the SQL scripts and the test files and fail when something is missing.

## Decision

Option 3.

**Behaviour, against SQL Server (local).** There is a case for every rule, and one for every messy value of
the data profile:

- `tests/e2e/test_cleaning_rules.py` and `test_date_parser.py`: each cleaning function and date format;
- `test_reject_rules.py` and `test_warning_rules.py`: each of the 71 rules;
- `test_data_profile_cases.py`: 73 values from `Docs/data_profile.md`. Each one goes through
  `silver.usp_load_table`, the procedure the pipeline calls. The test then checks the cleaned value in silver,
  or the rule in `audit.dq_error`.

**Completeness, in CI (every push).** `tests/unit/test_rule_coverage.py` fails when:

- a rule of the catalogue (`audit.dq_rule` seeds) has no e2e case;
- a value in the table "Messy values from the data profile" in `Docs/dq_rules.md` is not an e2e case;
- that table names a rule that does not exist;
- a standard-value domain or a cleaning function has no e2e case.

The existing unit tests keep checking the SQL's shape (every rule in the catalogue and applied once, explicit
date styles, standard values allowed by the CHECK constraints).

## Consequences

- A new rule cannot be merged without an e2e case: CI fails. A new messy value written into the doc's table
  cannot be merged without a case either.
- CI proves that the cases exist, not that they pass. Someone must run `pytest -m e2e` locally before a PR.
  The PR template's "How I tested it" now has a box for it. Running SQL Server in CI is still the Stretch goal,
  and it would close this gap.
- There is one table to keep up to date by hand: the data-profile table in `Docs/dq_rules.md`. It is also
  the readable answer to "which messy values are handled, and how".
