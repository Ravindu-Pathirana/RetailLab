"""File-level validation against a contract.

A file that fails here is moved to Rejected with a reason; the run carries on.
Row-level rules (bad dates, orphan keys, ...) belong in silver, not here.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from brightmart.contracts import Contract, expected_columns
from brightmart.paths import LandedFile


@dataclass
class FileCheck:
    ok: bool
    reason: str | None = None
    extra_columns: dict[str, list[str]] = field(default_factory=dict)  # schema drift, log it


def check_file_name(landed: LandedFile, contract: Contract) -> FileCheck:
    if not contract.matches(landed.path.name):
        return FileCheck(ok=False, reason=f"File name does not match {contract.file_pattern.pattern}")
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
