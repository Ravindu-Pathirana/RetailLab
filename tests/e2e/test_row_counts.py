"""Row counts against the real test database (Task 15, requirement 1.1).

"All provided files are processed with one command; row counts in the database match the files."
The first test replays the whole real dataset with run-all into RetailDW_Test, then checks every file
(about 15 s); it is skipped when there is no dataset under DATA_ROOT. The second shows the check
catching a row that went missing from bronze.

Run locally: pytest -m e2e tests/e2e/test_row_counts.py
"""

from __future__ import annotations

import shutil
from datetime import date

import pytest

from brightmart import pipeline
from brightmart.checks.row_counts import check_loaded_files
from brightmart.config import SettingsError, load_settings
from brightmart.contracts import load_contracts
from tests.conftest import drop_file

pytestmark = pytest.mark.e2e

CONTRACTS = load_contracts()
BRONZE = [
    "store_master",
    "erp_product",
    "erp_category",
    "crm_extract",
    "crm_customer",
    "pos_sales",
    "returns",
]


def _real_dataset() -> list[tuple]:
    """(zone sub-path, file) of every file of the real dataset, read before the tests repoint DATA_ROOT."""
    try:
        root = load_settings().data_root
    except SettingsError:
        return []
    found = {}
    for zone in ("Archive", "Landing"):  # Landing wins: the same sub-path in both is the same file
        for source in CONTRACTS:
            for path in sorted((root / zone / source).rglob("*")):
                if path.is_file() and "__" not in path.stem and not path.name.endswith(".reason.txt"):
                    found[path.relative_to(root / zone)] = path
    return sorted(found.items())


DATASET = _real_dataset()


@pytest.fixture
def test_db(env, monkeypatch):
    from brightmart.db import connect

    settings = load_settings()
    monkeypatch.setenv("SQL_DATABASE", settings.test_sql_database)
    conn = connect(settings, settings.test_sql_database)
    run_ids: list[int] = []
    yield conn, run_ids
    try:
        conn.rollback()
        cur = conn.cursor()
        for run_id in reversed(run_ids):  # newest first: a re-sent file points at an older run's file
            for table in BRONZE:
                cur.execute(f"DELETE bronze.{table} WHERE run_id = ?", run_id)
            cur.execute("DELETE audit.step_log WHERE run_id = ?", run_id)
            cur.execute("DELETE audit.file_log WHERE run_id = ?", run_id)
            cur.execute("DELETE audit.etl_run WHERE run_id = ?", run_id)
        conn.commit()
    except Exception:
        conn.rollback()  # never leave a transaction open: it would block the next test
        raise
    finally:
        conn.close()


@pytest.mark.skipif(not DATASET, reason="no dataset under DATA_ROOT")
def test_every_real_file_has_exactly_its_rows_in_bronze(test_db, env):
    conn, run_ids = test_db
    for relative, path in DATASET:  # a private copy of the dataset in the temporary Landing
        target = env / "Landing" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)

    code, days = pipeline.run_all(load_settings(), trigger="TEST")  # one command
    run_ids += [d.run_id for d in days]
    assert code == 0

    checks = check_loaded_files(conn, CONTRACTS, env / "Archive", run_ids=run_ids)

    assert len(checks) == len(DATASET)  # every file loaded
    assert [c.problem for c in checks if not c.ok] == []  # file = file_log = bronze, every table
    assert all(c.archived is not None for c in checks)
    view = (
        conn.cursor()
        .execute(
            f"SELECT COUNT(*), SUM(is_match), SUM(bronze_rows) FROM audit.v_bronze_row_counts "
            f"WHERE run_id IN ({', '.join('?' * len(run_ids))})",
            *run_ids,
        )
        .fetchone()
    )
    assert (view[0], view[1]) == (len(DATASET), len(DATASET))
    assert view[2] == sum(sum(c.file_rows.values()) for c in checks)


def test_a_row_missing_from_bronze_is_caught(test_db, env):
    conn, run_ids = test_db
    header = ",".join(CONTRACTS["pos_sales"].required_columns["sales"])
    rows = "".join(f"O{i},1,2026-11-28,STR001,,SKU-1,1,1.00,0,card\n" for i in range(10))
    drop_file(env, "pos_sales", "20261128", "sales_20261128.csv", header + "\n" + rows)
    _, days = pipeline.run(load_settings(), date(2026, 11, 28), trigger="TEST")
    run_ids.append(days[0].run_id)
    file_id = days[0].files[0].file_id

    conn.cursor().execute("DELETE bronze.pos_sales WHERE file_id = ? AND source_row_num = 7", file_id)
    conn.commit()

    (check,) = check_loaded_files(conn, CONTRACTS, env / "Archive", run_ids=run_ids)
    assert check.problem == "bronze.pos_sales: file 10, bronze 9; file_log.rows_read 10 but bronze holds 9"
    is_match = (
        conn.cursor()
        .execute("SELECT is_match FROM audit.v_bronze_row_counts WHERE file_id = ?", file_id)
        .fetchone()[0]
    )
    assert is_match == 0
