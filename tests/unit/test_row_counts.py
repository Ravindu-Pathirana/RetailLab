"""Row counts (Task 15): the independent file counter, the archived-file lookup and the comparison.

CI only, no SQL Server: the database side is a fake here and real in tests/e2e/test_row_counts.py.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from pathlib import Path

import pytest

from brightmart.checks import row_counts
from brightmart.checks.row_counts import (
    CountCheck,
    check_loaded_files,
    count_file_rows,
    find_archived,
    stated_count_problem,
)
from brightmart.cli import main
from brightmart.contracts import load_contracts
from brightmart.ingest.readers import read_raw

CONTRACTS = load_contracts()
SQL = Path(__file__).resolve().parents[2] / "sql"
SALES_HEADER = ",".join(CONTRACTS["pos_sales"].required_columns["sales"])


def _write(path: Path, text: str, encoding="utf-8") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode(encoding))
    return path


def _crm(n: int, stated) -> str:
    customers = [
        {"customer_id": f"C{i}", "name": {"first": "A", "last": "B"}, "contact": {}, "address": {},
         "loyalty_tier": "Gold", "updated_at": "2026-11-27"}
        for i in range(n)
    ]  # fmt: skip
    return json.dumps(
        {"extract_type": "FULL", "extract_date": "2026-11-27", "record_count": stated, "customers": customers}
    )


# --- counting rows straight from the file -------------------------------------------------------


def test_csv_counts_non_blank_lines_after_the_header(tmp_path):
    text = (
        "﻿" + SALES_HEADER + "\r\n" + "O1,1,x,S,,K,1,1,0,c\r\n\r\nO2,1,x,S,,K,1,1,0,c\r\nO3,1,x,S,,K,1,1,0,c"
    )
    path = _write(tmp_path / "sales_20261128.csv", text)  # BOM, CRLF, a blank line, no final newline

    assert count_file_rows(path, CONTRACTS["pos_sales"]) == {"sales": 3}
    assert len(read_raw(path, CONTRACTS["pos_sales"])["sales"]) == 3  # the reader agrees


def test_a_line_break_inside_quotes_shows_as_a_difference(tmp_path):
    """Counted as text lines on purpose: such a file is worth a look, so the check flags it."""
    path = _write(tmp_path / "s.csv", SALES_HEADER + '\nO1,1,x,S,,K,1,1,0,"card\nmulti-line"\n')
    assert count_file_rows(path, CONTRACTS["pos_sales"]) == {"sales": 2}
    assert len(read_raw(path, CONTRACTS["pos_sales"])["sales"]) == 1


def test_xlsx_counts_rows_with_a_value_and_ignores_formatted_empty_rows(tmp_path):
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    products = wb.active
    products.title = "Products"
    products.append(CONTRACTS["erp_products"].required_columns["Products"])
    products.append(["SKU-1", "Tea", "BEV", "1.00", "2.00", "Y"])
    products.append(["SKU-2", "Milk", "DAI", "1.00", "2.00", "Y"])
    products["A6"].font = Font(bold=True)  # formatted, empty: Excel's "used range" grows, no data
    categories = wb.create_sheet("Categories")
    categories.append(CONTRACTS["erp_products"].required_columns["Categories"])
    categories.append(["BEV", "Beverages", "Food"])
    wb.create_sheet("Notes").append(["not a contract sheet"])
    path = tmp_path / "products_20261127.xlsx"
    wb.save(path)

    assert count_file_rows(path, CONTRACTS["erp_products"]) == {"Products": 2, "Categories": 1}
    tables = read_raw(path, CONTRACTS["erp_products"])
    assert (len(tables["Products"]), len(tables["Categories"])) == (2, 1)


def test_json_array_and_an_empty_day(tmp_path):
    two = _write(tmp_path / "a.json", json.dumps([{"return_id": "R1"}, {"return_id": "R2"}]))
    none = _write(tmp_path / "b.json", "[]")
    assert count_file_rows(two, CONTRACTS["returns"]) == {"returns": 2}
    assert count_file_rows(none, CONTRACTS["returns"]) == {"returns": 0}


def test_json_object_is_one_header_row_plus_each_child_list(tmp_path):
    path = _write(tmp_path / "customers_20261127.json", _crm(3, 3))
    assert count_file_rows(path, CONTRACTS["crm_customers"]) == {"header": 1, "customers": 3}


@pytest.mark.parametrize(
    ("stated", "problem"),
    [(3, None), ("3", None), (None, None), (4, "record_count says 4 but customers has 3"),
     ("three", "record_count is 'three', not a number")],
)  # fmt: skip
def test_the_senders_own_record_count_must_match(tmp_path, stated, problem):
    path = _write(tmp_path / "customers_20261127.json", _crm(3, stated))
    in_file = count_file_rows(path, CONTRACTS["crm_customers"])
    assert stated_count_problem(path, CONTRACTS["crm_customers"], in_file) == problem


# --- finding the archived file ---------------------------------------------------------------------


def test_the_archived_file_is_found_by_hash_even_when_renamed_on_a_clash(tmp_path):
    day = tmp_path / "pos_sales" / "2026" / "11" / "28"
    _write(day / "sales_20261128.csv", "an older file with the same name")
    second = _write(day / "sales_20261128__2.csv", "the file we loaded")
    loaded_hash = hashlib.sha256(b"the file we loaded").hexdigest()

    found = find_archived(tmp_path, r"pos_sales\2026\11\28\sales_20261128.csv", loaded_hash)

    assert found == second
    assert find_archived(tmp_path, r"pos_sales\2026\11\28\sales_20261128.csv", "0" * 64) is None
    assert find_archived(tmp_path, r"pos_sales\2026\12\01\sales_20261201.csv", loaded_hash) is None


# --- comparing the three counts --------------------------------------------------------------------


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, *params):
        if "FROM audit.file_log" in sql:
            self.conn.file_log_params = params
            self._rows = self.conn.files
        else:  # SELECT COUNT(*) FROM <bronze table> WHERE file_id = ?
            table = re.search(r"FROM (\S+)", sql).group(1)
            self._rows = [(self.conn.bronze.get((table, params[0]), 0),)]
        return self

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0]


class FakeConn:
    def __init__(self, files, bronze):
        self.files, self.bronze = files, bronze

    def cursor(self):
        return FakeCursor(self)


@pytest.fixture
def archived_sales(tmp_path):
    text = SALES_HEADER + "\n" + "".join(f"O{i},1,x,S,,K,1,1,0,c\n" for i in range(5))
    path = _write(tmp_path / "pos_sales" / "2026" / "11" / "28" / "sales_20261128.csv", text)
    row = (9, "pos_sales", path.name, date(2026, 11, 28), r"pos_sales\2026\11\28\sales_20261128.csv",
           hashlib.sha256(text.encode()).hexdigest(), 5)  # fmt: skip
    return tmp_path, row


def test_all_three_counts_agree(archived_sales):
    archive, row = archived_sales
    conn = FakeConn([row], {("bronze.pos_sales", 9): 5})

    (check,) = check_loaded_files(conn, CONTRACTS, archive, as_of=date(2026, 11, 28), run_ids=[3, 4])

    assert check.ok and check.file_rows == check.bronze_rows == {"bronze.pos_sales": 5}
    assert conn.file_log_params == (date(2026, 11, 28), 3, 4)


def test_rows_missing_from_bronze_are_reported(archived_sales):
    archive, row = archived_sales
    (check,) = check_loaded_files(FakeConn([row], {("bronze.pos_sales", 9): 4}), CONTRACTS, archive)
    assert check.problem == "bronze.pos_sales: file 5, bronze 4; file_log.rows_read 5 but bronze holds 4"


def test_a_wrong_logged_count_is_reported(archived_sales):
    archive, row = archived_sales
    row = row[:-1] + (6,)
    (check,) = check_loaded_files(FakeConn([row], {("bronze.pos_sales", 9): 5}), CONTRACTS, archive)
    assert check.problem == "file_log.rows_read 6 but bronze holds 5"


def test_a_missing_archived_file_is_reported(archived_sales):
    archive, row = archived_sales
    row = row[:5] + ("0" * 64,) + row[6:]
    (check,) = check_loaded_files(FakeConn([row], {("bronze.pos_sales", 9): 5}), CONTRACTS, archive)
    assert check.problem.startswith("Archived file not found")


def test_the_view_counts_every_bronze_table_of_every_contract():
    view = (SQL / "bronze" / "110_bronze_views.sql").read_text(encoding="utf-8").lower()
    for contract in CONTRACTS.values():
        for table in contract.bronze_tables.values():
            assert f"from {table.lower()} " in view, f"{table} missing from audit.v_bronze_row_counts"


# --- the CLI -----------------------------------------------------------------------------------------


def test_check_counts_prints_each_file_and_fails_on_a_difference(env, monkeypatch, capsys):
    from brightmart import db

    day = date(2026, 11, 28)
    good = CountCheck(1, "pos_sales", "sales_20261128.csv", day, 5, {"t": 5}, {"t": 5}, Path("x"))
    bad = CountCheck(2, "returns", "returns_20261128.json", day, 3, {"t": 2}, {"t": 3}, Path("y"))
    bad.problem = "bronze.returns: file 3, bronze 2"
    monkeypatch.setattr(
        db, "connect", lambda settings, database=None: type("C", (), {"close": lambda s: 0})()
    )

    monkeypatch.setattr(row_counts, "check_loaded_files", lambda *a, **k: [good])
    assert main(["check-counts"]) == 0
    assert (
        "2 files" not in (out := capsys.readouterr().out)
        and "1 files, 5 bronze rows: all counts match" in out
    )

    monkeypatch.setattr(row_counts, "check_loaded_files", lambda *a, **k: [good, bad])
    assert main(["check-counts", "--as-of", "2026-11-28"]) == 1
    out = capsys.readouterr().out
    assert (
        "DIFF 2026-11-28 returns" in out and "bronze.returns: file 3, bronze 2" in out and "1 DIFFER" in out
    )
