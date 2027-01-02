# 0048. The build fixes the collation, and does not depend on the server's

- Status: Accepted
- Date: 2027-01-01

## Context

The brief asks that "the whole database can be rebuilt from scripts on an empty server" (8.4). The scripts had only ever
been run on one server. A test on a new database with another collation (the rules for comparing and sorting text) showed
a problem: the build ended with "Done", but every silver load then failed with error 468, "Cannot resolve the collation
conflict". A temporary table takes its collation from the server, a normal table from its database, and
`silver.usp_log_row_rules` joins the two.

`CREATE DATABASE` named no collation, so a new database took the server's default, which depends on the language of
Windows where SQL Server was installed. The same scripts could give a warehouse that treats `str001` and `STR001`
as equal on one server and as different on another.

The script could also only sign in with Windows, while the pipeline supports a SQL login (`SQL_USER`).

## Options considered

1. Take the server's default collation: nothing to do, but the result depends on the server.
2. Ask for a server with our collation: simple scripts, but the server is often not ours to choose, and its collation
   cannot be changed without reinstalling the system databases.
3. Fix the database's collation in the script, and let temporary tables use the database's collation: works on any server.

## Decision

Option 3. `000_create_database.sql` and `setup_env.ps1` create the database with `SQL_Latin1_General_CP1_CI_AS`, the
collation it has today. Text columns in `CREATE TABLE #...` say `COLLATE DATABASE_DEFAULT`. `build_database.ps1` gets
`-User`; the password comes from `SQLCMDPASSWORD` or is asked for, never from a parameter.

## Consequences

- The same scripts give the same database everywhere. An existing database keeps its own collation, and works too.
- `tests/e2e/test_rebuild.py` builds two new databases, one with another, case-sensitive collation, and runs two days
  through each. A unit test fails when a new temporary table forgets the collation.
- Not tested on a second physical server: the laptop has one. The scripts name no other database, server or login, and
  the second test database stands in for a server with other text rules.
- The Agent job is not part of the build. It belongs to the server and is installed with `scripts/create_agent_job.sql`.
- The build makes an empty warehouse. The data comes back by replaying the files ([runbook](../runbook.md)).
