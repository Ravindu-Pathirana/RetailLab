# 0003. Idempotent file loading, tracked in an audit trail

- Status: Proposed (first draft; the failure cases need testing before this is Accepted)
- Date: 2026-12-07

## Context

The brief requires: every file loaded exactly once, reruns change nothing, a re-sent file under
a new name is skipped, a killed run or stopped SQL Server can be rerun with no lost or duplicated
data, and every run, file, step, row count and error can be queried.

## Options considered

1. **Trust the folders**: anything in Landing is new, anything in Archive is done. Simple, but a
   crash between "loaded" and "moved" loads the file twice, and a renamed copy is not caught.
2. **Track files by name in a table.** Catches reruns, not renamed re-sends.
3. **Track files by content hash (SHA-256) in `audit.file_load`**, and make the bronze insert and
   the "LOADED" status one transaction.

## Decision

Option 3:

1. Hash the file. If `audit.file_load` already has that hash with status `LOADED`, record
   `SKIPPED_DUPLICATE` and move the file to Archive. A filtered unique index on
   `file_hash WHERE status = 'LOADED'` enforces this in the database, not only in Python.
2. Insert `audit.file_load` (status `STARTED`), bulk insert the rows into bronze tagged with
   `file_load_id`, set status `LOADED`, all in **one transaction**.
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
- A crash leaves `STARTED` rows behind; the next run should mark them `FAILED` (to do).
- The hash is of bytes, so the same data re-exported with different line endings counts as new.
