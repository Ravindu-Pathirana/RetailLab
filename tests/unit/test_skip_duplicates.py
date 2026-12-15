"""Re-sent files (Task 12): a file whose content hash is already LOADED is skipped, whatever its name.

Checked in CI with a fake connection. The real database behaviour (the lookup, the audit row with
duplicate_of_file_id, a crash between commit and move) is in tests/e2e/test_bronze_load.py.
"""

from __future__ import annotations

import hashlib
import sys
import types
from datetime import date

import pytest

from brightmart.contracts import load_contracts
from brightmart.ingest import process
from brightmart.ingest.process import process_file
from brightmart.paths import LandedFile
from tests.conftest import drop_file

CONTRACTS = load_contracts()
RETURNS = (
    '[{"return_id": "R1", "order_id": "O1", "line_number": 1, "return_date": "2026-11-28",'
    ' "quantity": 1, "reason": "damaged"}]'
)
HASH = hashlib.sha256(RETURNS.encode("utf-8")).hexdigest()


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.connection = conn
        self.fast_executemany = False
        self._result = None

    def execute(self, sql, *params):
        flat = " ".join(sql.split())
        self.conn.log.append((flat, params))
        if "status = 'LOADED'" in flat and flat.startswith("SELECT"):
            self._result = self.conn.loaded.get(params[0])
        elif "OUTPUT inserted.file_id" in flat:
            self.conn.next_id += 1
            self._result = (self.conn.next_id,)
        elif "sys.columns" in flat:
            self._result = [(c, 200) for c in self.conn.columns]
        return self

    def fetchone(self):
        return self._result

    def fetchall(self):
        return self._result

    def setinputsizes(self, sizes):
        pass

    def executemany(self, sql, rows):
        self.conn.log.append(("executemany", len(rows)))

    def close(self):
        pass


class FakeConn:
    columns = ["return_id", "order_id", "line_number", "return_date", "quantity", "reason", "extra_columns"]

    def __init__(self, loaded=None):
        self.loaded = loaded or {}  # file_hash -> (file_id, file_name, relative_path) of a LOADED row
        self.log: list[tuple] = []
        self.next_id = 100

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.log.append(("commit", ()))

    def rollback(self):
        self.log.append(("rollback", ()))

    def statements(self, start):
        return [(sql, params) for sql, params in self.log if sql.startswith(start)]


ALREADY = {HASH: (7, "returns_20261128.json", r"returns\2026\11\28\returns_20261128.json")}


@pytest.fixture(autouse=True)
def no_odbc(monkeypatch):
    # the loader imports pyodbc lazily for its type codes; CI may have no ODBC driver
    monkeypatch.setitem(sys.modules, "pyodbc", types.SimpleNamespace(SQL_INTEGER=4, SQL_WVARCHAR=-9))


def _process(conn, data_root, name, content=RETURNS, day="20261128"):
    path = drop_file(data_root, "returns", day, name, content)
    landed = LandedFile("returns", date(int(day[:4]), int(day[4:6]), int(day[6:])), path)
    outcome = process_file(
        conn, landed, CONTRACTS["returns"], 3, data_root / "Archive", data_root / "Rejected"
    )
    return landed, outcome


def test_a_renamed_copy_of_a_loaded_file_is_skipped_and_archived(data_root):
    conn = FakeConn(ALREADY)

    landed, outcome = _process(conn, data_root, "returns_20261129.json", day="20261129")

    assert outcome.status == "SKIPPED_DUPLICATE" and outcome.duplicate_of.file_id == 7
    assert outcome.moved_to == data_root / "Archive" / "returns" / "2026" / "11" / "29" / landed.path.name
    assert outcome.moved_to.exists() and not landed.path.exists()
    assert conn.statements("executemany") == [] and conn.statements("UPDATE") == []  # nothing loaded
    (insert,) = conn.statements("INSERT audit.file_log")
    assert "'SKIPPED_DUPLICATE'" in insert[0] and insert[1][-1] == 7  # duplicate_of_file_id
    assert conn.log[-1][0] == "commit"  # the audit row is committed before the move


def test_the_hash_check_comes_before_validation(data_root, monkeypatch):
    """A copy whose new name breaks the naming rule is still a re-sent file: skipped, not rejected."""
    monkeypatch.setattr(process, "validate_file", lambda *a: pytest.fail("a duplicate is never read"))
    conn = FakeConn(ALREADY)

    _, outcome = _process(conn, data_root, "returns_20261128 - Copy.json")

    assert outcome.status == "SKIPPED_DUPLICATE"
    assert outcome.moved_to.name == "returns_20261128 - Copy.json"
    assert not (data_root / "Rejected" / "returns").exists()


def test_the_same_name_dropped_again_is_archived_beside_the_first(data_root):
    """The first copy is already in Archive: the skipped one gets a numbered name (ADR 0006)."""
    first = data_root / "Archive" / "returns" / "2026" / "11" / "28" / "returns_20261128.json"
    first.parent.mkdir(parents=True)
    first.write_text(RETURNS, encoding="utf-8")

    _, outcome = _process(FakeConn(ALREADY), data_root, "returns_20261128.json")

    assert outcome.status == "SKIPPED_DUPLICATE" and outcome.moved_to.name == "returns_20261128__2.json"
    assert first.read_text(encoding="utf-8") == RETURNS  # never overwritten


def test_new_content_is_validated_and_loaded_with_the_hash_computed_once(data_root, monkeypatch):
    calls = []
    real = process.file_sha256
    monkeypatch.setattr(process, "file_sha256", lambda p: calls.append(p) or real(p))
    conn = FakeConn({"0" * 64: ALREADY[HASH]})  # some other file is loaded, not this one

    _, outcome = _process(conn, data_root, "returns_20261128.json")

    assert outcome.status == "LOADED" and outcome.rows == 1 and outcome.file_hash == HASH
    assert len(calls) == 1
    (insert,) = conn.statements("INSERT audit.file_log")
    assert "'STARTED'" in insert[0] and HASH in insert[1]  # the same hash went into file_log


def test_only_a_loaded_hash_counts(data_root):
    """A file REJECTED or FAILED before is checked again: the lookup asks for LOADED rows only."""
    conn = FakeConn()

    _, outcome = _process(conn, data_root, "returns_20261128.json", content="[{")

    assert outcome.status == "REJECTED"
    (lookup,) = conn.statements("SELECT file_id, file_name, relative_path")
    assert "status = 'LOADED'" in lookup[0]
    (insert,) = conn.statements("INSERT audit.file_log")
    assert "'REJECTED'" in insert[0] and hashlib.sha256(b"[{").hexdigest() in insert[1]
