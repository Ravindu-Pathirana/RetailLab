# 0003. Idempotent file loading, tracked in an audit trail

- Status: Accepted
- Date: 2026-12-07, accepted 2026-12-15 (Tasks 11 and 12)

## Context

The brief requires: every file loaded exactly once, reruns change nothing, a re-sent file under
a new name is skipped, a killed run or stopped SQL Server can be rerun with no lost or duplicated
data, and every run, file, step, row count and error can be queried.

## Options considered

1. **Trust the folders**: anything in Landing is new, anything in Archive is done. Simple, but a
   crash between "loaded" and "moved" loads the file twice, and a renamed copy is not caught.
2. **Track files by name in a table.** Catches reruns, not renamed re-sends.
3. **Track files by content hash (SHA-256) in `audit.file_log`**, and make the bronze insert and
   the "LOADED" status one transaction.

## Decision

Option 3:

1. Hash the file **first, before any other check**. If `audit.file_log` already has that hash
   with status `LOADED`, record `SKIPPED_DUPLICATE` with `duplicate_of_file_id` pointing at the
   loaded file, and move the file to Archive (a numbered name if its name is taken, ADR 0006).
   The file is not read or validated: the same bytes are the same file whatever its name, so a
   renamed copy is skipped even if its new name would fail the name check. Only `LOADED` counts:
   a file that was `REJECTED` or `FAILED` before is checked and tried again. A filtered unique
   index on `file_hash WHERE status = 'LOADED'` enforces this in the database, not only in Python.
2. Insert `audit.file_log` (status `STARTED`), bulk insert the rows into bronze tagged with
   `file_id`, set status `LOADED`, all in **one transaction**.
3. Move the file to Archive only **after** the commit. If the process dies before the move, the
   next run sees the hash as loaded and just moves the file.
4. Contract failures (bad name, unreadable, missing required column) record `REJECTED` with the
   reason and move the file to Rejected. The run carries on with other files.

Silver and gold loads use `MERGE` on business keys so that replaying a file updates rows rather
than duplicating them.

## Consequences

- A genuinely corrected file with identical bytes would be skipped. That seems right; check it.
- Reprocessing a file on purpose needs an explicit command that bypasses the hash check
  (and deletes that file's bronze rows first). Not designed yet.
- A crash does not leave `STARTED` rows behind: the `STARTED` insert is part of the load's
  transaction, so SQL Server rolls it back with the rows. The `FAILED` row is written after the
  rollback, in a transaction of its own; if SQL Server itself is gone, the run log still has the
  reason.
- A skipped file keeps its own audit row (with the hash and `duplicate_of_file_id`), so the
  audit trail shows every file that arrived, not only the ones loaded.
- Checking the hash and loading are two steps. Two runs at once could both pass the check; the
  unique index then fails the second load (`FAILED`, file stays in Landing, skipped next run).
  The run lock (Task 13) stops two runs at once in the first place.
- The hash is of bytes, so the same data re-exported with different line endings counts as new.
- The failure cases above are tested in `tests/e2e/test_bronze_load.py`.

## Later changes

- [ADR 0015](0015-silver-load-duplicates-and-corrections.md): Silver uses one `UPDATE` and one `INSERT`, not
  `MERGE`. Gold does the same. Loading a file again still adds nothing twice.
- [ADR 0034](0034-reprocess-file-rebuild-month.md): The command to load a file again exists: `reprocess-file`.
