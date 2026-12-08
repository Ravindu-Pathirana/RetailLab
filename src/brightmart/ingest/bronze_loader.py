"""Load raw tables into bronze.<source> and record the file in audit.file_load.

TODO(you): see docs/adr/0003-idempotent-file-loading-and-audit.md for the agreed approach.
Sketch:
  1. Hash the file (SHA-256). If audit.file_load already has that hash with status LOADED,
     skip it (re-sent file under a new name) and move it to Archive.
  2. Insert an audit.file_load row (status STARTED), get file_load_id.
  3. Bulk insert rows into bronze.<source> with file_load_id and source row number,
     in ONE transaction together with the status change to LOADED.
  4. Only after commit, move the file to Archive.
"""

from __future__ import annotations

import pandas as pd

from brightmart.paths import LandedFile


def load_to_bronze(conn, landed: LandedFile, tables: dict[str, pd.DataFrame], run_id: int) -> int:
    """Return the number of rows written to bronze."""
    raise NotImplementedError
