"""Process one landed file from start to finish: skip, reject, or load -> archive (Tasks 11 and 12).

  hash the file (SHA-256 of its bytes)
    already LOADED -> audit.file_log row SKIPPED_DUPLICATE pointing at the loaded file
                      (duplicate_of_file_id), file moved to Archive; nothing is read or loaded (Task 12)
    new content    -> validate_file  name, read, columns (Task 8)
      failed     -> audit.file_log row REJECTED with the reason, file moved to Rejected with a note
      passed     -> load_to_bronze: bronze rows + file_log LOADED in one transaction (Task 11)
                      load failed -> file_log row FAILED with the reason; the file stays in Landing,
                                     so the next run tries it again once the cause is fixed
                      committed   -> file moved to Archive (only after the commit, ADR 0003)

Why the hash comes first (ADR 0003): the same bytes are the same file whatever its name, so a loaded
file copied back into Landing under a new name is skipped, even when the new name would fail the
name check. It also makes a crash between the commit and the move safe: on the next run the file is
still in Landing, its hash is LOADED, so it is skipped and archived, not loaded twice. Only LOADED
counts: a file that was REJECTED or FAILED before is checked and tried again.

A failure in one file never stops the others: the caller (pipeline.run, Task 14) loops over the
day's files and marks the run FAILED if any file failed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from brightmart.contracts import Contract
from brightmart.ingest.bronze_loader import REASON_MAX, BronzeLoadError, file_sha256, load_to_bronze
from brightmart.ingest.file_mover import move_file
from brightmart.ingest.validate import reject_file, validate_file
from brightmart.paths import LandedFile

log = logging.getLogger(__name__)


@dataclass
class LoadedFile:
    """The earlier, LOADED audit.file_log row that has the same content hash."""

    file_id: int
    file_name: str
    relative_path: str


@dataclass
class FileOutcome:
    file_name: str
    source: str
    status: str  # LOADED | SKIPPED_DUPLICATE | REJECTED | FAILED
    file_id: int | None = None
    file_hash: str | None = None
    rows: int = 0
    rows_by_table: dict[str, int] = field(default_factory=dict)
    reason: str | None = None
    duplicate_of: LoadedFile | None = None  # SKIPPED_DUPLICATE only
    moved_to: Path | None = None  # where the file is now; None = still in Landing


def process_file(
    conn, landed: LandedFile, contract: Contract, run_id: int, archive_root: Path, rejected_root: Path
) -> FileOutcome:
    """Skip a file already loaded; otherwise validate it, then reject it or load it and archive it."""
    outcome = FileOutcome(file_name=landed.path.name, source=landed.source, status="FAILED")
    outcome.file_hash = file_sha256(landed.path)

    earlier = find_loaded(conn, outcome.file_hash)
    if earlier is not None:
        outcome.status, outcome.duplicate_of = "SKIPPED_DUPLICATE", earlier
        outcome.file_id = _record_skipped(conn, landed, run_id, outcome.file_hash, earlier.file_id)
        outcome.moved_to = move_file(landed, archive_root)  # after the audit row is committed
        log.warning(
            "Skipped %s/%s: same content as file_id %s (%s), already loaded; archived as %s",
            landed.source, landed.path.name, earlier.file_id, earlier.relative_path, outcome.moved_to,
        )  # fmt: skip
        return outcome

    validation = validate_file(landed, contract)
    if not validation.ok:
        outcome.status, outcome.reason = "REJECTED", validation.reason
        outcome.file_id = _record_rejected(conn, landed, run_id, outcome.file_hash, validation.reason)
        outcome.moved_to = reject_file(landed, rejected_root, validation)
        log.warning("Rejected %s/%s: %s", landed.source, landed.path.name, validation.reason)
        return outcome

    try:
        result = load_to_bronze(conn, landed, contract, validation, run_id, outcome.file_hash)
    except BronzeLoadError as e:
        outcome.reason, outcome.file_id = e.reason, e.file_id
        log.error("Failed to load %s/%s (left in Landing): %s", landed.source, landed.path.name, e.reason)
        return outcome

    outcome.status, outcome.file_id = "LOADED", result.file_id
    outcome.rows, outcome.rows_by_table = result.rows, result.rows_by_table
    outcome.moved_to = move_file(landed, archive_root)  # only after the commit
    log.info("Loaded %s/%s: %s rows -> %s", landed.source, landed.path.name, result.rows, outcome.moved_to)
    return outcome


def find_loaded(conn, file_hash: str) -> LoadedFile | None:
    """The LOADED file with this content hash, if any (at most one: UX_audit_file_log_hash_loaded)."""
    row = (
        conn.cursor()
        .execute(
            """SELECT file_id, file_name, relative_path
               FROM audit.file_log
               WHERE file_hash = ? AND status = 'LOADED'""",
            file_hash,
        )
        .fetchone()
    )
    return None if row is None else LoadedFile(int(row[0]), row[1], row[2])


def _record_skipped(conn, landed: LandedFile, run_id: int, file_hash: str, duplicate_of: int) -> int:
    cursor = conn.cursor()
    file_id = cursor.execute(
        """INSERT audit.file_log (run_id, source_name, file_name, relative_path, landing_date, file_hash,
                                  file_size_bytes, status, duplicate_of_file_id, finished_at)
           OUTPUT inserted.file_id
           VALUES (?, ?, ?, ?, ?, ?, ?, 'SKIPPED_DUPLICATE', ?, SYSDATETIME())""",
        run_id, landed.source, landed.path.name, str(landed.relative_path), landed.landing_date,
        file_hash, landed.path.stat().st_size, duplicate_of,
    ).fetchone()[0]  # fmt: skip
    conn.commit()
    return file_id


def _record_rejected(conn, landed: LandedFile, run_id: int, file_hash: str, reason: str) -> int:
    cursor = conn.cursor()
    file_id = cursor.execute(
        """INSERT audit.file_log (run_id, source_name, file_name, relative_path, landing_date, file_hash,
                                  file_size_bytes, status, reject_reason, finished_at)
           OUTPUT inserted.file_id
           VALUES (?, ?, ?, ?, ?, ?, ?, 'REJECTED', ?, SYSDATETIME())""",
        run_id, landed.source, landed.path.name, str(landed.relative_path), landed.landing_date,
        file_hash, landed.path.stat().st_size, reason[:REASON_MAX],
    ).fetchone()[0]  # fmt: skip
    conn.commit()
    return file_id
