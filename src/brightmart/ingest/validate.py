"""File-level validation against a contract (Task 8, requirement 1.2).

validate_file() runs the three file-level checks in order and stops at the first failure:

  1. name     the file name matches the contract's file_pattern, and the date in it is the folder date
              (Task 41: a run picks up only its own day's files, even when one was dropped in the wrong
              day's folder)
  2. read     the file can be read as the contract's format (readers.read_raw)
  3. columns  every table/sheet in the contract is there with its required columns

A file that fails is moved to Rejected with its reason (reject_file); the run carries on with the
other files. Extra columns do not fail a file: they are schema drift (requirement 1.3, Task 9). The
file still loads, the values go to bronze extra_columns (bronze_loader.shape_for_bronze), and the
change is logged: a warning in the run log and drift_json in audit.file_log.schema_drift.
Row-level rules (bad dates, orphan keys, ...) belong in silver, not here: one bad row must never
reject a whole file.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

import pandas as pd

from brightmart.contracts import Contract, expected_columns
from brightmart.ingest.file_mover import free_target, move_file
from brightmart.ingest.readers import UnreadableFileError, read_raw
from brightmart.paths import LandedFile

REASON_SUFFIX = ".reason.txt"

log = logging.getLogger(__name__)


@dataclass
class FileCheck:
    ok: bool
    reason: str | None = None
    extra_columns: dict[str, list[str]] = field(default_factory=dict)  # schema drift, log it


@dataclass
class FileValidation:
    """The outcome of validate_file for one landed file."""

    ok: bool
    failed_check: str | None = None  # name | read | columns, when not ok
    reason: str | None = None  # the reject reason, when not ok
    tables: dict[str, pd.DataFrame] = field(default_factory=dict)  # what the reader returned, when ok
    extra_columns: dict[str, list[str]] = field(default_factory=dict)  # schema drift, when ok

    @property
    def drift_json(self) -> str | None:
        """Extra columns as JSON, e.g. {"sales":["channel","store_region"]}; None when there are none.

        This is what goes into audit.file_log.schema_drift (Task 9), so audit.v_schema_drift can list
        each drift column with the first file it appeared in.
        """
        if not self.extra_columns:
            return None
        return json.dumps(self.extra_columns, ensure_ascii=False, separators=(",", ":"))

    @property
    def drift_summary(self) -> str | None:
        """Extra columns as one line for people, e.g. "sales: channel, store_region"; None when none."""
        if not self.extra_columns:
            return None
        return "; ".join(f"{table}: {', '.join(cols)}" for table, cols in self.extra_columns.items())


NAME_DATE = re.compile(r"(?<!\d)\d{8}(?!\d)")


def check_file_name(landed: LandedFile, contract: Contract) -> FileCheck:
    """The name matches the contract, and its date is the folder (business) date.

    The date of a file is the LAST yyyymmdd in its name: sales_20261128.csv, and the end of the period of
    a history file, sales_history_20231129_20261127.csv. A file in another day's folder would be loaded
    as that day's data (silver's "latest landing date wins" and gold's valid_from both go by the folder),
    so it is rejected, not loaded under the wrong date.
    """
    name = landed.path.name
    if not contract.matches(name):
        return FileCheck(ok=False, reason=f"File name does not match {contract.file_pattern.pattern}")
    dates = NAME_DATE.findall(Path(name).stem)
    folder = f"{landed.landing_date:%Y%m%d}"
    if dates and dates[-1] != folder:
        return FileCheck(
            ok=False, reason=f"the date in the name ({dates[-1]}) is not the folder date ({folder})"
        )
    return FileCheck(ok=True)


def check_columns(found: dict[str, list[str]], contract: Contract) -> FileCheck:
    """Compare the columns found in each table/sheet with the contract.

    Missing required columns reject the file. Extra columns are allowed and reported
    so the caller can log them (schema drift).
    """
    extra: dict[str, list[str]] = {}
    for table in contract.required_columns:
        required = expected_columns(contract, table)  # nested objects flattened, e.g. name.first
        if table not in found:
            return FileCheck(ok=False, reason=f"Missing table/sheet '{table}'")
        missing = [c for c in required if c not in found[table]]
        if missing:
            return FileCheck(ok=False, reason=f"'{table}' is missing required columns: {missing}")
        drift = [c for c in found[table] if c not in required]
        if drift:
            extra[table] = drift
    return FileCheck(ok=True, extra_columns=extra)


def validate_file(landed: LandedFile, contract: Contract, logged_name: str | None = None) -> FileValidation:
    """Run the file-level checks in order (name, read, columns) and stop at the first failure.

    The name is checked first so a stray file is never opened, and the columns last because they
    need the file read. On success the tables are returned, so the file is read only once.
    logged_name: the name to check instead of the file's own, for an archived copy that may carry a
    `__2` suffix (ADR 0006) when it is reprocessed (Task 39).
    """
    named = landed if logged_name is None else replace(landed, path=landed.path.with_name(logged_name))
    name = check_file_name(named, contract)
    if not name.ok:
        return FileValidation(ok=False, failed_check="name", reason=f"Wrong file name: {name.reason}")

    try:
        tables = read_raw(landed.path, contract)
    except UnreadableFileError as e:
        return FileValidation(ok=False, failed_check="read", reason=f"Unreadable file: {e}")

    columns = check_columns({table: list(df.columns) for table, df in tables.items()}, contract)
    if not columns.ok:
        return FileValidation(ok=False, failed_check="columns", reason=f"Wrong columns: {columns.reason}")

    result = FileValidation(ok=True, tables=tables, extra_columns=columns.extra_columns)
    if result.extra_columns:  # schema drift: the file still loads, the change is logged (Task 9)
        log.warning("Schema drift in %s/%s: %s", landed.source, landed.path.name, result.drift_summary)
    return result


def reject_file(landed: LandedFile, rejected_root: Path, validation: FileValidation) -> Path:
    """Move a file that failed validation to Rejected, with a note of the reason beside it.

    The note (<file>.reason.txt) lets anyone see why a file was rejected by opening the folder,
    without SQL Server; the pipeline also records the reason in audit.file_log.reject_reason.
    Like every move, this never overwrites: if the name is taken in Rejected, the file and its note
    get a numbered name together (sales_20261128__2.csv + sales_20261128__2.csv.reason.txt, ADR 0006).
    """
    if validation.ok:
        raise ValueError(f"{landed.path.name} passed validation; refusing to reject it")
    target = free_target(rejected_root, landed, also_free=(REASON_SUFFIX,))
    moved = move_file(landed, rejected_root, target)
    with moved.with_name(moved.name + REASON_SUFFIX).open(
        "x", encoding="utf-8"
    ) as note:  # "x": never overwrite
        note.write(
            f"file: {landed.path.name}\n"
            f"source: {landed.source}\n"
            f"landing_date: {landed.landing_date:%Y-%m-%d}\n"
            f"rejected_at: {datetime.now():%Y-%m-%d %H:%M:%S}\n"
            f"failed_check: {validation.failed_check}\n"
            f"reason: {validation.reason}\n"
        )
    return moved
