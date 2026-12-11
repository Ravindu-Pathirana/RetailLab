# 0002. The data root is a setting, read from `.env`

- Status: Proposed
- Date: 2026-12-07

## Context

The brief puts the landing zone at `C:\RetailLab\data` but says the location "must be a setting,
not hard-coded". On this laptop the data lives at that default, `C:\RetailLab\data`. Tests need their own
throwaway folder, and the SQL Agent job runs under a different account from the developer.
Connection details and e-mail settings must also come from configuration, and no secrets may be
committed.

## Options considered

1. **Hard-code the path in Python.** Simple but fails the brief and breaks tests.
2. **A YAML/JSON config file in the repo.** Visible and versioned, but tempting to put passwords in.
3. **Environment variables, loaded from a git-ignored `.env` file** (`python-dotenv`), with a
   committed `.env.example` that documents every setting.

## Decision

Option 3. `DATA_ROOT` points at the folder that holds `Landing`, `Archive` and `Rejected`.
`brightmart.config.load_settings()` is the only place that reads settings, and it fails with a
clear message if `DATA_ROOT` is missing. Real environment variables win over `.env`, so the Agent
job or CI can override a value without editing files.

Non-secret, rule-like configuration (file contracts) lives in `config/contracts/*.yaml` instead,
because it should be reviewed and versioned like code.

## Consequences

- Every new setting must be added to `.env.example`, or the next person can't run the project.
- The Agent job must find the `.env` file: the wrapper script runs from the repo folder.
- `.env` and `data/` are in `.gitignore`. Check `git status` before the first commit.
