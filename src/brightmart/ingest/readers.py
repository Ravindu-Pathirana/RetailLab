"""Read each source format into raw text tables (Task 7).

Every reader returns {table name: DataFrame}, where the table names are the ones in the contract
(stores, Products/Categories, header/customers, sales, returns) and every value is a str, or None
when the file has no value there (a JSON null or a missing key). Nothing is typed, trimmed or
cleaned: bronze keeps values exactly as delivered and silver does the typing (ADR 0001, 0005).
Row i of a DataFrame (0-based) is source row i + 1 of that table in the file.

A file that cannot be read at all raises UnreadableFileError with a reason; the pipeline sends it
to Rejected and carries on (requirement 1.2). Missing or extra columns are not checked here:
that is validate.check_columns, on the tables these readers return.
"""

from __future__ import annotations

import csv
import json
import zipfile
from pathlib import Path

import pandas as pd

from brightmart.contracts import Contract, child_tables, expected_columns


class UnreadableFileError(Exception):
    """The file cannot be read as its contract's format. The message is the reject reason."""


def read_raw(path: Path, contract: Contract) -> dict[str, pd.DataFrame]:
    """Return {table name: DataFrame of str/None} for one landed file."""
    readers = {
        "csv": _read_csv,
        "xlsx": _read_xlsx,
        "json_object": _read_json_object,
        "json_array": _read_json_array,
    }
    if contract.format not in readers:
        raise ValueError(f"No reader for format '{contract.format}' (contract {contract.source})")
    if path.stat().st_size == 0:
        raise UnreadableFileError("File is empty")
    return readers[contract.format](path, contract)


# --- CSV -------------------------------------------------------------------------------------


def _read_csv(path: Path, contract: Contract) -> dict[str, pd.DataFrame]:
    (table,) = contract.required_columns  # a CSV holds exactly one table
    encoding = contract.options.get("encoding", "utf-8")
    if encoding.lower().replace("-", "") == "utf8":
        encoding = "utf-8-sig"  # same as utf-8, but drops a byte-order mark if Excel added one
    delimiter = contract.options.get("delimiter", ",")
    # The csv module, not pandas: pandas silently turns the first column into the row index when a
    # line has one field too many, shifting every value. Here each line is checked and kept as text.
    try:
        with path.open(encoding=encoding, newline="") as f:
            reader = csv.reader(f, delimiter=delimiter, strict=True)
            header = next(reader, [])
            if not any(c.strip() for c in header):
                raise UnreadableFileError("No header row")
            duplicates = sorted({c for c in header if header.count(c) > 1})
            if duplicates:
                raise UnreadableFileError(f"Duplicate column names: {duplicates}")
            rows = []
            # One str object per distinct value, shared by every cell that holds it (Task 44, ADR 0040): the
            # 0.5M-line history file repeats a few thousand values (stores, SKUs, dates, prices, payment
            # methods) in 5 million cells. Read 180 MB smaller (331 -> 152 MB), 0.3 s slower; the laptop
            # has under 1 GB free while SQL Server loads, and a paging Python process stalled the load.
            # Strings cannot change, so sharing them changes no value.
            seen: dict[str, str] = {}
            for fields in reader:
                if not fields:  # a blank line
                    continue
                if len(fields) != len(header):
                    raise UnreadableFileError(
                        f"Malformed CSV: line {reader.line_num} has {len(fields)} fields, "
                        f"the header has {len(header)}"
                    )
                rows.append([seen.setdefault(v, v) for v in fields])
    except UnicodeDecodeError as e:
        raise UnreadableFileError(f"Not valid {encoding} text: {e.reason} at byte {e.start}") from e
    except csv.Error as e:  # e.g. an unclosed quote
        raise UnreadableFileError(f"Malformed CSV: {e}") from e
    return {table: pd.DataFrame(rows, columns=header, dtype=object)}


# --- XLSX ------------------------------------------------------------------------------------


def _read_xlsx(path: Path, contract: Contract) -> dict[str, pd.DataFrame]:
    try:
        sheets = pd.read_excel(path, sheet_name=None, dtype=str, keep_default_na=False, engine="openpyxl")
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as e:
        raise UnreadableFileError(f"Not a readable .xlsx workbook: {e}") from e
    return {name: _drop_empty_xlsx_cells(_as_text(df)) for name, df in sheets.items()}


def _drop_empty_xlsx_cells(df: pd.DataFrame) -> pd.DataFrame:
    """Drop the empty rows and unnamed empty columns Excel leaves around formatted cells.

    They are an artefact of the workbook's used range, not data. A row with any value is kept.
    """
    blank = df.isna() | (df == "")
    df = df.loc[~blank.all(axis=1)]
    phantom = [c for c in df.columns if str(c).startswith("Unnamed: ") and blank.loc[df.index, c].all()]
    return df.drop(columns=phantom).reset_index(drop=True)


# --- JSON ------------------------------------------------------------------------------------


def _load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError as e:
        raise UnreadableFileError(f"Not valid utf-8 text: {e.reason} at byte {e.start}") from e
    except json.JSONDecodeError as e:
        raise UnreadableFileError(f"Malformed JSON: {e.msg} (line {e.lineno}, column {e.colno})") from e


def _read_json_object(path: Path, contract: Contract) -> dict[str, pd.DataFrame]:
    """An object whose scalar fields are the header table and whose lists are child tables (CRM)."""
    data = _load_json(path)
    if not isinstance(data, dict):
        raise UnreadableFileError(f"Expected a JSON object, found {type(data).__name__}")
    children = child_tables(contract)
    tables: dict[str, pd.DataFrame] = {}
    for child in children:
        if child in data:
            tables[child] = _records_table(data[child], contract, child, where=f"'{child}'")
    for table in contract.required_columns:
        if table not in children:
            header = {key: value for key, value in data.items() if key not in children}
            tables[table] = _records_table([header], contract, table, where="the header")
    return tables


def _read_json_array(path: Path, contract: Contract) -> dict[str, pd.DataFrame]:
    (table,) = contract.required_columns  # an array holds exactly one table
    return {table: _records_table(_load_json(path), contract, table, where="the file")}


def _records_table(records, contract: Contract, table: str, where: str) -> pd.DataFrame:
    """A list of JSON objects as a text table, nested objects flattened to 'object.field'."""
    if not isinstance(records, list):
        raise UnreadableFileError(f"Expected a JSON array in {where}, found {type(records).__name__}")
    nested = contract.nested_columns.get(table, {})
    rows = []
    for i, record in enumerate(records, start=1):
        if not isinstance(record, dict):
            raise UnreadableFileError(f"Item {i} in {where} is not a JSON object")
        row: dict[str, str | None] = {}
        for key, value in record.items():
            if key in nested and isinstance(value, dict):
                for part, inner in value.items():
                    row[f"{key}.{part}"] = _json_text(inner)
            else:
                row[key] = _json_text(value)
        rows.append(row)
    if not rows:  # e.g. a day with no returns: still a valid file, with the contract's columns
        return pd.DataFrame(columns=expected_columns(contract, table), dtype=object)
    return _as_text(pd.DataFrame(rows, dtype=object))


def _json_text(value) -> str | None:
    """A JSON value as the text it was sent as: "abc" -> abc, 12 -> 12, true -> true, null -> None.

    Objects and arrays that are not flattened keep their JSON text, so nothing is lost.
    """
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


# --- shared ----------------------------------------------------------------------------------


def _as_text(df: pd.DataFrame) -> pd.DataFrame:
    """Only str or None in the cells (pandas uses NaN for missing values), plain 0..n-1 index."""
    df = df.astype(object)
    return df.where(df.notna(), None).reset_index(drop=True)
