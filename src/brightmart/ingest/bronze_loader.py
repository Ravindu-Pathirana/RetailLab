"""Bulk insert a validated file into bronze, with its audit.file_log row, in ONE transaction (Task 11).

ADR 0003 and 0005. For one file that passed validate_file:

  1. hash the file (SHA-256) and insert its audit.file_log row (status STARTED), getting file_id;
  2. bulk insert every table into contract.bronze_tables[table], each row tagged with run_id,
     file_id and source_row_num (shape_for_bronze);
  3. set the file_log row to LOADED, with rows_read and schema_drift;
  4. commit. Steps 1-4 are one transaction: either all of the file is in bronze and LOADED, or none
     of it is. A process killed or a SQL Server stopped mid-load leaves no rows behind.

On any error the transaction is rolled back, a FAILED file_log row with the reason is written in a
transaction of its own, and BronzeLoadError is raised. Moving the file to Archive happens only after
the commit (ingest.process.process_file), so a crash between commit and move is safe to rerun.
A file whose hash is already LOADED never gets here: process_file skips it first (Task 12). The unique
index UX_audit_file_log_hash_loaded is the database's own guard behind that check.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

import pandas as pd

from brightmart.contracts import Contract, bronze_column, expected_columns
from brightmart.paths import LandedFile

BATCH_ROWS = 20_000  # rows per INSERT ... OPENJSON statement: bounded memory for the 0.5M-row history
REASON_MAX = 1000  # audit.file_log.reject_reason is nvarchar(1000)


class BronzeLoadError(RuntimeError):
    """The file could not be loaded; nothing of it is in bronze. The message is the logged reason."""

    def __init__(self, reason: str, file_id: int | None = None):
        super().__init__(reason)
        self.reason = reason
        self.file_id = file_id  # the FAILED audit.file_log row, if it could be written


@dataclass
class LoadResult:
    file_id: int
    file_hash: str
    rows: int  # all tables together
    rows_by_table: dict[str, int] = field(default_factory=dict)  # bronze table -> rows


def file_sha256(path) -> str:
    """SHA-256 of the file's bytes, lower-case hex (64 characters), read in 1 MB chunks."""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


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


def load_to_bronze(
    conn, landed: LandedFile, contract: Contract, validation, run_id: int, file_hash: str | None = None
) -> LoadResult:
    """Load one validated file into bronze and mark it LOADED, all in one transaction.

    validation is the FileValidation from validate_file (ok, with the tables already read).
    file_hash is the file's SHA-256 if the caller already has it (process_file does), else computed.
    conn must have autocommit off (db.connect does this). Raises BronzeLoadError on any failure,
    after rolling back and recording the file as FAILED.
    """
    if not validation.ok:
        raise ValueError(f"{landed.path.name} did not pass validation; reject it, do not load it")
    file_hash = file_hash or file_sha256(landed.path)
    size = landed.path.stat().st_size
    shaped = {
        contract.bronze_tables[table]: shape_for_bronze(df, contract, table)
        for table, df in validation.tables.items()
        if table in contract.bronze_tables  # an extra sheet the contract does not know is not loaded
    }
    total = sum(len(df) for df in shaped.values())
    cursor = conn.cursor()
    try:
        file_id = cursor.execute(
            """INSERT audit.file_log (run_id, source_name, file_name, relative_path, landing_date,
                                      file_hash, file_size_bytes, status)
               OUTPUT inserted.file_id
               VALUES (?, ?, ?, ?, ?, ?, ?, 'STARTED')""",
            run_id, landed.source, landed.path.name, str(landed.relative_path), landed.landing_date,
            file_hash, size,
        ).fetchone()[0]  # fmt: skip
        for table, df in shaped.items():
            _check_lengths(cursor, table, df)
            _bulk_insert(cursor, table, df, run_id, file_id)
        cursor.execute(
            """UPDATE audit.file_log
               SET status = 'LOADED', rows_read = ?, schema_drift = ?, finished_at = SYSDATETIME()
               WHERE file_id = ?""",
            total, validation.drift_json, file_id,
        )  # fmt: skip
        conn.commit()
    except Exception as e:
        _rollback(conn)
        reason = str(e.reason if isinstance(e, BronzeLoadError) else f"{type(e).__name__}: {e}")
        failed_id = _record_failed(conn, landed, run_id, file_hash, size, reason)
        raise BronzeLoadError(reason, failed_id) from e
    return LoadResult(file_id, file_hash, total, {table: len(df) for table, df in shaped.items()})


def reload_bronze(conn, file_id: int, contract: Contract, validation, run_id: int) -> LoadResult:
    """Put a LOADED file's rows back into bronze from its archived copy, under the same file_id (Task 39).

    reprocess-file (brightmart.recovery): in ONE transaction, delete every bronze row of the file, insert the
    rows read again (tagged with the reprocess run), and update rows_read and schema_drift on its file_log
    row, which stays LOADED (its hash is still the one loaded, so the unique index is not touched). Keeping
    the file_id keeps every lineage column that points at it (silver, dq_error, silver_load) valid.
    Any error rolls back: bronze is left exactly as it was, and BronzeLoadError is raised. No FAILED row:
    the file is still loaded, only the reprocess failed (its step says why).
    """
    if not validation.ok:
        raise ValueError(f"file_id {file_id} did not pass validation: {validation.reason}")
    shaped = {
        contract.bronze_tables[table]: shape_for_bronze(df, contract, table)
        for table, df in validation.tables.items()
        if table in contract.bronze_tables
    }
    total = sum(len(df) for df in shaped.values())
    cursor = conn.cursor()
    try:
        file_hash = cursor.execute(
            "SELECT file_hash FROM audit.file_log WITH (UPDLOCK) WHERE file_id = ? AND status = 'LOADED'",
            file_id,
        ).fetchone()
        if file_hash is None:
            raise BronzeLoadError(f"file_id {file_id} is not a LOADED file")
        for table in sorted(set(contract.bronze_tables.values())):
            cursor.execute(f"DELETE {table} WHERE file_id = ?", file_id)
        for table, df in shaped.items():
            _check_lengths(cursor, table, df)
            _bulk_insert(cursor, table, df, run_id, file_id)
        cursor.execute(
            "UPDATE audit.file_log SET rows_read = ?, schema_drift = ? WHERE file_id = ?",
            total, validation.drift_json, file_id,
        )  # fmt: skip
        conn.commit()
    except Exception as e:
        _rollback(conn)
        if isinstance(e, BronzeLoadError):
            raise
        raise BronzeLoadError(f"{type(e).__name__}: {e}", file_id) from e
    return LoadResult(file_id, file_hash[0], total, {table: len(df) for table, df in shaped.items()})


def _columns(cursor, table: str) -> dict[str, int]:
    """{column: max characters} of a bronze table's NVARCHAR columns; -1 means nvarchar(max)."""
    rows = cursor.execute(
        """SELECT c.name, CASE WHEN c.max_length = -1 THEN -1 ELSE c.max_length / 2 END
           FROM sys.columns AS c
           WHERE c.object_id = OBJECT_ID(?) AND TYPE_NAME(c.user_type_id) = 'nvarchar'""",
        table,
    ).fetchall()
    if not rows:
        raise BronzeLoadError(f"Bronze table {table} does not exist; run scripts/build_database.ps1")
    return {name: size for name, size in rows}


def _check_lengths(cursor, table: str, df: pd.DataFrame) -> None:
    """Fail the file with a clear reason if a value is longer than its column (no silent truncation)."""
    for column, size in _columns(cursor, table).items():
        if size == -1 or column not in df.columns:
            continue
        lengths = df[column].map(lambda v: len(v) if isinstance(v, str) else 0)
        if len(lengths) and lengths.max() > size:
            row = int(df.loc[lengths.idxmax(), "source_row_num"])
            raise BronzeLoadError(
                f"Value too long for {table}.{column}: {lengths.max()} characters at source row {row}, "
                f"the column holds {size}"
            )


def _bulk_insert(cursor, table: str, df: pd.DataFrame, run_id: int, file_id: int) -> None:
    """Insert in batches: each batch is ONE statement, INSERT ... SELECT FROM OPENJSON(@batch).

    The batch goes to SQL Server as one JSON array of rows (one array per row, columns in df order) and
    OPENJSON turns it back into rows, set-based. pyodbc fast_executemany sends parameter arrays that the
    server still executes row by row: the 0.5M history file took 17-21 s that way, 9.4 s like this (Task 44,
    ADR 0040). Values stay exactly as delivered: str or NULL, '' stays '', spaces and newlines kept.
    Lengths are checked before (_check_lengths), so OPENJSON never has to cut a value.
    """
    if df.empty:
        return
    sizes = _columns(cursor, table)
    columns = list(df.columns)  # source_row_num, then the bronze columns
    sql = _openjson_insert(table, columns, sizes)
    rows = df.astype(object).where(df.notna(), None).values.tolist()
    for start in range(0, len(rows), BATCH_ROWS):
        batch = json.dumps(rows[start : start + BATCH_ROWS], ensure_ascii=False, default=_json_value)
        cursor.execute(sql, run_id, file_id, batch)


def _openjson_insert(table: str, columns: list[str], sizes: dict[str, int]) -> str:
    """INSERT <table> (run_id, file_id, columns) SELECT ?, ?, j.* FROM OPENJSON(?) WITH (one per column)."""

    def sql_type(column: str) -> str:
        if column == "source_row_num":
            return "int"
        return "nvarchar(max)" if sizes[column] == -1 else f"nvarchar({sizes[column]})"

    shape = ", ".join(f"[{c}] {sql_type(c)} '$[{i}]'" for i, c in enumerate(columns))
    return (
        f"INSERT {table} (run_id, file_id, {', '.join(columns)}) "
        f"SELECT ?, ?, {', '.join(f'j.[{c}]' for c in columns)} FROM OPENJSON(?) WITH ({shape}) AS j"
    )


def _json_value(value):
    """numpy integers (source_row_num) are not JSON by themselves."""
    return int(value)


def _record_failed(
    conn, landed: LandedFile, run_id: int, file_hash: str, size: int, reason: str
) -> int | None:
    """Write the FAILED file_log row in a transaction of its own (the load's was rolled back)."""
    try:
        cursor = conn.cursor()
        file_id = cursor.execute(
            """INSERT audit.file_log (run_id, source_name, file_name, relative_path, landing_date, file_hash,
                                      file_size_bytes, status, reject_reason, finished_at)
               OUTPUT inserted.file_id
               VALUES (?, ?, ?, ?, ?, ?, ?, 'FAILED', ?, SYSDATETIME())""",
            run_id, landed.source, landed.path.name, str(landed.relative_path), landed.landing_date,
            file_hash, size, reason[:REASON_MAX],
        ).fetchone()[0]  # fmt: skip
        conn.commit()
        return file_id
    except Exception:  # SQL Server itself may be the problem: the caller still gets the reason
        _rollback(conn)
        return None


def _rollback(conn) -> None:
    """Roll back; if the connection is already gone, SQL Server rolls back on its own."""
    try:
        conn.rollback()
    except Exception:
        pass
