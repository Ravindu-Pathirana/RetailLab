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

import json

import pandas as pd

from brightmart.contracts import Contract, bronze_column, expected_columns
from brightmart.paths import LandedFile


def shape_for_bronze(df: pd.DataFrame, contract: Contract, table: str) -> pd.DataFrame:
    """One table read from a file, shaped as the rows of its bronze table (Task 9, ADR 0005).

    Columns, in order: source_row_num, the contract's columns under their bronze names, then
    extra_columns. Every column the contract does not know (schema drift) is kept, not dropped: per
    row as a JSON object under its name as delivered, e.g. {"channel": "web", "store_region": null}.
    extra_columns is None for every row when the file had no extra columns. run_id and file_id are
    added by load_to_bronze, which knows them.
    """
    contract_columns = expected_columns(contract, table)
    missing = [c for c in contract_columns if c not in df.columns]
    if missing:  # validate_file rejects such a file first; this guards against misuse
        raise ValueError(f"'{table}' is missing contract columns {missing}; validate the file first")
    drift = [c for c in df.columns if c not in contract_columns]

    shaped = pd.DataFrame({"source_row_num": range(1, len(df) + 1)})
    for column in contract_columns:
        shaped[bronze_column(column)] = df[column].to_numpy()
    if drift:
        records = df[drift].to_dict("records")
        shaped["extra_columns"] = [json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in records]
    else:
        shaped["extra_columns"] = None
    return shaped.astype({c: object for c in shaped.columns if c != "source_row_num"})


def load_to_bronze(conn, landed: LandedFile, tables: dict[str, pd.DataFrame], run_id: int) -> int:
    """Return the number of rows written to bronze."""
    raise NotImplementedError
