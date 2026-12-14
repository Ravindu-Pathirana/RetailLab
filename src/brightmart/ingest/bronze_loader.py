"""Load raw tables into their bronze tables and record the file in audit.file_log.

TODO(you): see docs/adr/0003-idempotent-file-loading-and-audit.md for the agreed approach.
Sketch:
  1. Hash the file (SHA-256). If audit.file_log already has that hash with status LOADED,
     skip it (re-sent file under a new name) and move it to Archive.
  2. Insert an audit.file_log row (status STARTED), get file_id.
  3. Bulk insert each table into contract.bronze_tables[table] with run_id, file_id and the
     source row number (1-based), in ONE transaction together with the status change to LOADED.
     Column names via contracts.bronze_column(); columns not in the contract go to extra_columns
     as JSON and are listed in file_log.schema_drift; a value too long for its column fails the
     whole file (ADR 0005).
  4. Only after commit, move the file to Archive.
"""

from __future__ import annotations

import pandas as pd

from brightmart.paths import LandedFile


def load_to_bronze(conn, landed: LandedFile, tables: dict[str, pd.DataFrame], run_id: int) -> int:
    """Return the number of rows written to bronze."""
    raise NotImplementedError
