## What
<!-- One or two lines: what does this change do? -->

Closes #<!-- issue number -->

## Requirement
<!-- Which requirement from the brief, e.g. 2.2 Recognize re-sent files -->

## How I tested it
- [ ] Unit tests added or updated (`pytest -q` passes)
- [ ] `ruff check .` and `ruff format --check .` pass
- [ ] Ran it locally against the dev database (if it touches SQL or the pipeline)
- [ ] End-to-end tests pass locally (`pytest -m e2e`, if it touches SQL, rules or the pipeline: CI only
  checks that they exist)

## Checklist
- [ ] No passwords, connection strings or data files committed
- [ ] Paths and settings come from config, not code
- [ ] Docs / ADR updated if a design decision changed
