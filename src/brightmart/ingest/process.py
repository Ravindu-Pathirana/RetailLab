"""Process one landed file from start to finish (Task 11): validate -> reject, or load -> archive.

  validate_file  name, read, columns (Task 8)
    failed     -> audit.file_log row REJECTED with the reason, file moved to Rejected with a note
    passed     -> load_to_bronze: bronze rows + file_log LOADED in one transaction (Task 11)
                    load failed -> file_log row FAILED with the reason; the file stays in Landing,
                                   so the next run tries it again once the cause is fixed
                    committed   -> file moved to Archive (only after the commit, ADR 0003)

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
class FileOutcome:
    file_name: str
    source: str
    status: str  # LOADED | REJECTED | FAILED
    file_id: int | None = None
    rows: int = 0
    rows_by_table: dict[str, int] = field(default_factory=dict)
    reason: str | None = None
    moved_to: Path | None = None  # where the file is now; None = still in Landing


def process_file(
    conn, landed: LandedFile, contract: Contract, run_id: int, archive_root: Path, rejected_root: Path
) -> FileOutcome:
    """Validate one file, then reject it or load it into bronze and archive it."""
    outcome = FileOutcome(file_name=landed.path.name, source=landed.source, status="FAILED")
    validation = validate_file(landed, contract)

    if not validation.ok:
        outcome.status, outcome.reason = "REJECTED", validation.reason
        outcome.file_id = _record_rejected(conn, landed, run_id, validation.reason)
        outcome.moved_to = reject_file(landed, rejected_root, validation)
        log.warning("Rejected %s/%s: %s", landed.source, landed.path.name, validation.reason)
        return outcome

    try:
        result = load_to_bronze(conn, landed, contract, validation, run_id)
    except BronzeLoadError as e:
        outcome.reason, outcome.file_id = e.reason, e.file_id
        log.error("Failed to load %s/%s (left in Landing): %s", landed.source, landed.path.name, e.reason)
        return outcome

    outcome.status, outcome.file_id = "LOADED", result.file_id
    outcome.rows, outcome.rows_by_table = result.rows, result.rows_by_table
    outcome.moved_to = move_file(landed, archive_root)  # only after the commit
    log.info("Loaded %s/%s: %s rows -> %s", landed.source, landed.path.name, result.rows, outcome.moved_to)
    return outcome


def _record_rejected(conn, landed: LandedFile, run_id: int, reason: str) -> int:
    cursor = conn.cursor()
    file_id = cursor.execute(
        """INSERT audit.file_log (run_id, source_name, file_name, relative_path, landing_date, file_hash,
                                  file_size_bytes, status, reject_reason, finished_at)
           OUTPUT inserted.file_id
           VALUES (?, ?, ?, ?, ?, ?, ?, 'REJECTED', ?, SYSDATETIME())""",
        run_id, landed.source, landed.path.name, str(landed.relative_path), landed.landing_date,
        file_sha256(landed.path), landed.path.stat().st_size, reason[:REASON_MAX],
    ).fetchone()[0]  # fmt: skip
    conn.commit()
    return file_id
