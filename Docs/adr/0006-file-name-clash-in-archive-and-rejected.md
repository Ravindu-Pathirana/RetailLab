# 0006. A file name already in Archive or Rejected: keep both, number the newcomer

- Status: Accepted
- Date: 2026-12-15

## Context

After a run, each file is moved from Landing to Archive (loaded or skipped) or Rejected (failed
validation), under the same `source\yyyy\mm\dd` sub-path. The brief and ADR 0003 say files are
moved, never deleted or overwritten, and that Archive and Rejected show each file's state without
opening SQL Server.

A clash happens when a file of the same name reaches the same day folder twice. For example:
- someone drops `sales_20261128.csv` into Landing again after it was processed;
- a source re-sends a corrected file under the old name into the old date folder;
- a rejected file is fixed and dropped back in, then rejected again.

Until now `move_file` raised an error. The file then stayed in Landing, every later run met it
again, and the run could fail on a file it could never move.

## Options considered

1. **Overwrite.** Simple, but it destroys the earlier file. That breaks "never overwrite", and the
   audit trail would point at a file that no longer holds what was loaded.
2. **Refuse (the old behaviour).** Safe for the earlier file, but the newcomer sits in Landing for
   ever, and someone has to clear it by hand.
3. **Keep both and number the newcomer:** `sales_20261128__2.csv`, then `__3`, …, keeping the
   extension so the file still opens. The original is untouched, and the newcomer gets its own name.
4. **A timestamped sub-folder per run** (`Archive\...\28\run_42\...`). This also avoids clashes,
   but every file gains a level of folders, and the "same sub-path" rule is lost.

## Decision

Option 3. `file_mover.free_target()` picks the file's own name if it is free, otherwise the first
free `<stem>__<n><extension>`. `move_file()` moves the file there and returns the path it really
got, so the caller can log it.

- **A rejected file and its reason note always share a number.** `reject_file()` asks for a name
  where both `<file>` and `<file>.reason.txt` are free, so a note can never describe a different file.
- **The search stops at 999 copies.** Past that, `TargetExistsError` is raised, because that many
  copies of one name in one day folder means something is broken. The file stays in Landing and
  nothing is lost.

## Consequences

- **Nothing is ever overwritten or deleted, and a run never stops on a name clash.**
- **What happens to the newcomer is decided by its content, not its name.** If its bytes were
  already loaded (same SHA-256), ADR 0003 records `SKIPPED_DUPLICATE` and it goes to Archive with a
  number. If the content is new, it is loaded like any other file.
- **A numbered name no longer matches the contract's `file_pattern`.** That's fine, because files
  in Archive and Rejected are never validated again. A future "reprocess a file" command must copy
  the file back to Landing under its original name, i.e. without the `__<n>`.
- **The bronze loader (Task 11) should record the path the file was moved to** (the return value of
  `move_file`), so the audit can always find the exact copy that was loaded.

## Later changes

- [ADR 0034](0034-reprocess-file-rebuild-month.md): `reprocess-file` does not copy a file back to Landing. It reads
  the copy in Archive, and finds it by its hash, also when its name has a number. So the path of the moved file is
  not stored.
