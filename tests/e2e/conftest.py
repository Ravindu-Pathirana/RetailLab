"""Shared e2e fixtures: the real test database and the real dataset (Tasks 15, 17)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from brightmart.config import SettingsError, load_settings
from brightmart.contracts import load_contracts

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
needs_dataset = pytest.mark.skipif(not DATASET, reason="no dataset under DATA_ROOT")


def copy_dataset(landing_root: Path) -> None:
    """A private copy of the real dataset in the temporary DATA_ROOT (tests never move the real files)."""
    for relative, path in DATASET:
        target = landing_root / "Landing" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


@pytest.fixture
def test_db(env, monkeypatch):
    """(connection, run_ids) on TEST_SQL_DATABASE; everything the listed runs wrote is deleted afterwards."""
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
