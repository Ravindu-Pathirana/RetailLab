"""Row counts: bronze holds exactly the rows the files hold (Task 15, requirement 1.1).

Three numbers must agree for every LOADED file, per table:

  file    the rows in the archived file, counted HERE, independently of ingest/readers.py:
          csv  -> non-blank lines after the header (plain text, no csv module)
          xlsx -> openpyxl rows after the header with at least one value (no pandas)
          json -> len() of the array (json_array), or 1 header row + len() of each child list
                  (json_object, e.g. CRM: header + customers)
  logged  audit.file_log.rows_read, what the loader said it loaded (all tables together)
  bronze  COUNT(*) per bronze table WHERE file_id = the file's file_id

and, where the sender states its own count in the file (contract option record_count, e.g. the CRM
header's record_count for customers[]), that count must match the rows too.

Counting with the same reader the loader used would only prove the reader agrees with itself; a
second, simpler count catches a reader that drops or invents rows (e.g. pandas shifting columns, a
phantom Excel row, a lost blank line). A CSV value with a line break inside quotes would count as two
lines here and show as a mismatch: wanted, because that file deserves a look.

The archived file is found by its content hash (file_log.file_hash) in its Archive day folder, so a
file renamed on a clash (stem__2.ext, ADR 0006) is still found.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from brightmart.contracts import Contract, child_tables
from brightmart.ingest.bronze_loader import file_sha256


@dataclass
class CountCheck:
    file_id: int
    source: str
    file_name: str
    landing_date: date
    rows_read: int | None  # audit.file_log.rows_read
    bronze_rows: dict[str, int] = field(default_factory=dict)  # bronze table -> COUNT(*)
    file_rows: dict[str, int] = field(default_factory=dict)  # bronze table -> rows in the file
    archived: Path | None = None
    problem: str | None = None  # None = the three counts agree

    @property
    def ok(self) -> bool:
        return self.problem is None


def count_file_rows(path: Path, contract: Contract) -> dict[str, int]:
    """{contract table: data rows} counted straight from the file (see the module docstring)."""
    counters = {
        "csv": _count_csv,
        "xlsx": _count_xlsx,
        "json_array": _count_json_array,
        "json_object": _count_json_object,
    }
    return counters[contract.format](path, contract)


def _count_csv(path: Path, contract: Contract) -> dict[str, int]:
    (table,) = contract.required_columns
    encoding = contract.options.get("encoding", "utf-8")
    if encoding.lower().replace("-", "") == "utf8":
        encoding = "utf-8-sig"
    lines = path.read_text(encoding=encoding).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return {table: sum(1 for line in lines[1:] if line.strip())}


def _count_xlsx(path: Path, contract: Contract) -> dict[str, int]:
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        counts = {}
        for sheet in contract.required_columns:
            rows = workbook[sheet].iter_rows(min_row=2, values_only=True)
            counts[sheet] = sum(1 for row in rows if any(v is not None and v != "" for v in row))
        return counts
    finally:
        workbook.close()


def _count_json_array(path: Path, contract: Contract) -> dict[str, int]:
    (table,) = contract.required_columns
    return {table: len(json.loads(path.read_text(encoding="utf-8-sig")))}


def _count_json_object(path: Path, contract: Contract) -> dict[str, int]:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    children = child_tables(contract)
    return {t: (len(data.get(t) or []) if t in children else 1) for t in contract.required_columns}


def find_archived(archive_root: Path, relative_path: str, file_hash: str) -> Path | None:
    """The archived copy of a loaded file: its day folder in Archive, same name or numbered, same hash."""
    logged = archive_root / relative_path
    folder = logged.parent
    if not folder.is_dir():
        return None
    candidates = [logged] + sorted(folder.glob(f"{logged.stem}__*{logged.suffix}"))
    return next((p for p in candidates if p.is_file() and file_sha256(p) == file_hash), None)


def check_loaded_files(
    conn,
    contracts: dict[str, Contract],
    archive_root: Path,
    as_of: date | None = None,
    run_ids: list[int] | None = None,
) -> list[CountCheck]:
    """Compare file, file_log and bronze row counts for every LOADED file (optionally one date or runs)."""
    sql = """SELECT file_id, source_name, file_name, landing_date, relative_path, file_hash, rows_read
             FROM audit.file_log WHERE status = 'LOADED'"""
    params: list = []
    if as_of is not None:
        sql += " AND landing_date = ?"
        params.append(as_of)
    if run_ids:
        sql += f" AND run_id IN ({', '.join('?' * len(run_ids))})"
        params += run_ids
    files = conn.cursor().execute(sql + " ORDER BY landing_date, source_name, file_id", *params).fetchall()

    checks = []
    for file_id, source, name, landing_date, relative_path, file_hash, rows_read in files:
        check = CountCheck(int(file_id), source, name, landing_date, rows_read)
        checks.append(check)
        contract = contracts.get(source)
        if contract is None:
            check.problem = f"No contract for source '{source}'"
            continue
        cursor = conn.cursor()
        for bronze_table in contract.bronze_tables.values():
            n = cursor.execute(f"SELECT COUNT(*) FROM {bronze_table} WHERE file_id = ?", check.file_id)
            check.bronze_rows[bronze_table] = int(n.fetchone()[0])
        check.archived = find_archived(archive_root, relative_path, file_hash)
        if check.archived is None:
            check.problem = (
                f"Archived file not found (no file with its hash in Archive\\{Path(relative_path).parent})"
            )
            continue
        in_file = count_file_rows(check.archived, contract)
        check.file_rows = {
            contract.bronze_tables[t]: n for t, n in in_file.items() if t in contract.bronze_tables
        }
        check.problem = _compare(check, stated_count_problem(check.archived, contract, in_file))
    return checks


def stated_count_problem(path: Path, contract: Contract, in_file: dict[str, int]) -> str | None:
    """The sender's own count (contract option record_count) against the rows really in the file."""
    rule = contract.options.get("record_count")
    if not rule or contract.format != "json_object":
        return None
    stated = json.loads(path.read_text(encoding="utf-8-sig")).get(rule["field"])
    if stated is None:
        return None
    try:
        stated_n = int(stated)
    except (TypeError, ValueError):
        return f"{rule['field']} is {stated!r}, not a number"
    actual = in_file.get(rule["table"], 0)
    return (
        None
        if stated_n == actual
        else f"{rule['field']} says {stated_n:,} but {rule['table']} has {actual:,}"
    )


def _compare(check: CountCheck, stated: str | None = None) -> str | None:
    problems = [
        f"{table}: file {check.file_rows.get(table, 0):,}, bronze {check.bronze_rows.get(table, 0):,}"
        for table in sorted(set(check.file_rows) | set(check.bronze_rows))
        if check.file_rows.get(table, 0) != check.bronze_rows.get(table, 0)
    ]
    total = sum(check.bronze_rows.values())
    if check.rows_read != total:
        problems.append(f"file_log.rows_read {check.rows_read} but bronze holds {total:,}")
    if stated:
        problems.append(stated)
    return "; ".join(problems) or None
