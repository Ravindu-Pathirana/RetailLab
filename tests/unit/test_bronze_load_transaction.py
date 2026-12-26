"""Bronze load (Task 11): the transaction rules, checked in CI with a fake connection (no SQL Server).

The real database behaviour (rows really rolled back, the unique hash index) is in
tests/e2e/test_bronze_load.py, run locally with `pytest -m e2e`.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date

import pandas as pd
import pytest

from brightmart.contracts import load_contracts
from brightmart.ingest import bronze_loader
from brightmart.ingest.bronze_loader import BronzeLoadError, file_sha256, load_to_bronze
from brightmart.ingest.validate import validate_file
from brightmart.paths import LandedFile
from tests.conftest import drop_file

CONTRACTS = load_contracts()
RETURNS = (
    '[{"return_id": "R1", "order_id": "O1", "line_number": 1, "return_date": "2026-11-28",'
    ' "quantity": 1, "reason": "damaged"},'
    ' {"return_id": "R2", "order_id": "O2", "line_number": 1, "return_date": "2026-11-28",'
    ' "quantity": 2, "reason": "wrong size"}]'
)


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self._result = None

    def execute(self, sql, *params):
        if "OPENJSON" in sql:  # one bronze batch: run_id, file_id, the rows as a JSON array
            self.conn.log.append(("insert", len(json.loads(params[-1]))))
            if self.conn.fail_on_insert:
                raise RuntimeError("connection lost")
            return self
        self.conn.log.append(("execute", " ".join(sql.split())[:40]))
        if "OUTPUT inserted.file_id" in sql:
            self.conn.next_id += 1
            self._result = [(self.conn.next_id,)]
        elif "sys.columns" in sql:
            self._result = [(c, 200) for c in self.conn.columns]
        return self

    def fetchone(self):
        return self._result[0]

    def fetchall(self):
        return self._result

    def close(self):
        pass

    @property
    def connection(self):
        return self.conn


class FakeConn:
    columns = ["return_id", "order_id", "line_number", "return_date", "quantity", "reason", "extra_columns"]

    def __init__(self, fail_on_insert=False):
        self.log: list[tuple] = []
        self.next_id = 0
        self.fail_on_insert = fail_on_insert

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.log.append(("commit",))

    def rollback(self):
        self.log.append(("rollback",))


@pytest.fixture
def returns_file(data_root, monkeypatch):
    import sys
    import types

    # the loader imports pyodbc lazily for its type codes; CI may have no ODBC driver
    monkeypatch.setitem(sys.modules, "pyodbc", types.SimpleNamespace(SQL_INTEGER=4, SQL_WVARCHAR=-9))
    path = drop_file(data_root, "returns", "20261128", "returns_20261128.json", RETURNS)
    landed = LandedFile("returns", date(2026, 11, 28), path)
    return landed, validate_file(landed, CONTRACTS["returns"])


def test_success_commits_once_after_the_rows_and_the_loaded_status(returns_file):
    landed, validation = returns_file
    conn = FakeConn()

    result = load_to_bronze(conn, landed, CONTRACTS["returns"], validation, run_id=7)

    assert result.rows == 2 and result.rows_by_table == {"bronze.returns": 2}
    steps = [entry[0] if entry[0] != "execute" else entry[1].split()[0] for entry in conn.log]
    # INSERT file_log (STARTED) ... bulk insert ... UPDATE to LOADED ... then the only commit
    assert steps[0] == "INSERT" and steps.count("commit") == 1 and steps[-1] == "commit"
    assert steps.index("insert") < steps.index("UPDATE") < steps.index("commit")
    assert "rollback" not in steps


def test_any_error_rolls_back_then_records_failed_in_its_own_transaction(returns_file):
    landed, validation = returns_file
    conn = FakeConn(fail_on_insert=True)

    with pytest.raises(BronzeLoadError, match="RuntimeError: connection lost") as error:
        load_to_bronze(conn, landed, CONTRACTS["returns"], validation, run_id=7)

    steps = [entry[0] if entry[0] != "execute" else entry[1] for entry in conn.log]
    rollback = steps.index("rollback")
    assert "commit" not in steps[:rollback]  # nothing of the load was committed
    assert any("FAILED" in s or "INSERT audit.file_log" in s for s in steps[rollback + 1 :])
    assert steps[-1] == "commit"  # the FAILED row, alone
    assert error.value.file_id == 2  # the FAILED file_log row


def test_a_value_too_long_fails_with_a_clear_reason(returns_file, monkeypatch):
    landed, validation = returns_file
    validation.tables["returns"].loc[1, "reason"] = "x" * 201
    conn = FakeConn()

    with pytest.raises(BronzeLoadError, match=r"bronze\.returns\.reason: 201 characters at source row 2"):
        load_to_bronze(conn, landed, CONTRACTS["returns"], validation, run_id=7)
    assert ("insert", 2) not in conn.log  # stopped before inserting anything


def test_a_file_that_failed_validation_is_never_loaded(data_root):
    path = drop_file(data_root, "returns", "20261128", "returns_20261128.json", "[{")
    landed = LandedFile("returns", date(2026, 11, 28), path)
    with pytest.raises(ValueError, match="did not pass validation"):
        load_to_bronze(
            FakeConn(), landed, CONTRACTS["returns"], validate_file(landed, CONTRACTS["returns"]), 7
        )


def test_batches_bound_memory(returns_file, monkeypatch):
    landed, validation = returns_file
    monkeypatch.setattr(bronze_loader, "BATCH_ROWS", 1)
    conn = FakeConn()
    load_to_bronze(conn, landed, CONTRACTS["returns"], validation, run_id=7)
    assert [e for e in conn.log if e[0] == "insert"] == [("insert", 1), ("insert", 1)]


def test_file_hash_is_sha256_of_the_bytes(tmp_path):
    path = tmp_path / "f.csv"
    path.write_bytes(b"a,b\n1,2\n")
    assert file_sha256(path) == hashlib.sha256(b"a,b\n1,2\n").hexdigest()


def test_a_batch_is_one_insert_from_openjson_with_every_column_typed_as_bronze():
    sql = bronze_loader._openjson_insert(
        "bronze.returns",
        ["source_row_num", "return_id", "extra_columns"],
        {"return_id": 200, "extra_columns": -1},
    )
    assert sql == (
        "INSERT bronze.returns (run_id, file_id, source_row_num, return_id, extra_columns) "
        "SELECT ?, ?, j.[source_row_num], j.[return_id], j.[extra_columns] FROM OPENJSON(?) WITH "
        "([source_row_num] int '$[0]', [return_id] nvarchar(200) '$[1]', "
        "[extra_columns] nvarchar(max) '$[2]') AS j"
    )


def test_the_rows_travel_exactly_as_delivered(returns_file):
    # '' stays '', None becomes JSON null (NULL), spaces, quotes, newlines and non-ASCII are kept
    landed, validation = returns_file
    conn = FakeConn()
    sent = []
    cursor = conn.cursor()
    original = cursor.execute

    def capture(sql, *params):
        if "OPENJSON" in sql:
            sent.append(json.loads(params[-1]))
        return original(sql, *params)

    cursor.execute = capture
    df = pd.DataFrame({"source_row_num": [1, 2], "return_id": [" R1 ", ""], "reason": ['say "hi"\nok', None]})
    bronze_loader._bulk_insert(cursor, "bronze.returns", df, 7, 3)
    assert sent == [[[1, " R1 ", 'say "hi"\nok'], [2, "", None]]]
