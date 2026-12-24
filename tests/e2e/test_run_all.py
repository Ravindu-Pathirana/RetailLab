"""run-all against the real test database (Task 14): days in order, one etl_run row each.

Run locally: pytest -m e2e tests/e2e/test_run_all.py
"""

from __future__ import annotations

import pytest

from brightmart import pipeline
from brightmart.config import load_settings
from brightmart.contracts import load_contracts
from tests.conftest import drop_file

pytestmark = pytest.mark.e2e

CONTRACTS = load_contracts()
HEADER = ",".join(CONTRACTS["pos_sales"].required_columns["sales"])
BRONZE = [
    "store_master",
    "erp_product",
    "erp_category",
    "crm_extract",
    "crm_customer",
    "pos_sales",
    "returns",
]


def _sales(day: str, n: int) -> str:
    return HEADER + "\n" + "".join(f"O{day}{i},1,{day},STR001,,SKU-1,1,1.00,0,card\n" for i in range(n))


@pytest.fixture
def test_db(env, monkeypatch):
    from brightmart.db import connect

    settings = load_settings()
    monkeypatch.setenv("SQL_DATABASE", settings.test_sql_database)  # the pipeline itself uses the test db
    conn = connect(settings, settings.test_sql_database)
    run_ids: list[int] = []
    yield conn, run_ids
    try:
        cur = conn.cursor()
        for run_id in reversed(run_ids):  # newest first: a re-sent file points at an older run's file
            for table in BRONZE:
                cur.execute(f"DELETE bronze.{table} WHERE run_id = ?", run_id)
            cur.execute("DELETE audit.alert_log WHERE run_id = ?", run_id)  # Task 37
            cur.execute("DELETE audit.step_log WHERE run_id = ?", run_id)
            cur.execute("DELETE audit.file_log WHERE run_id = ?", run_id)
            cur.execute("DELETE audit.etl_run WHERE run_id = ?", run_id)
        conn.commit()
    except Exception:
        conn.rollback()  # never leave a transaction open: it would block the next test
        raise
    finally:
        conn.close()


def test_run_all_loads_each_day_in_order_and_a_rerun_changes_nothing(test_db, env):
    conn, run_ids = test_db
    drop_file(env, "pos_sales", "20261128", "sales_20261128.csv", _sales("2026-11-28", 7))
    drop_file(env, "pos_sales", "20261127", "sales_history_20231129_20261127.csv", _sales("2026-11-27", 20))
    drop_file(env, "pos_sales", "20261128", "sales-final.csv", _sales("2026-11-28", 1))  # wrong name

    code, days = pipeline.run_all(load_settings(), trigger="TEST", bronze_only=True)
    run_ids += [d.run_id for d in days]

    assert code == 0 and [str(d.as_of) for d in days] == ["2026-11-27", "2026-11-28"]
    rows = (
        conn.cursor()
        .execute(
            "SELECT as_of_date, trigger_type, status, message FROM audit.etl_run WHERE run_id IN (?, ?) "
            "ORDER BY run_id",
            *run_ids,
        )
        .fetchall()
    )
    assert [(str(r[0]), r[1], r[2]) for r in rows] == [
        ("2026-11-27", "TEST", "SUCCEEDED"),
        ("2026-11-28", "TEST", "SUCCEEDED"),
    ]
    assert rows[1][3] == "2 files: 1 LOADED (7 rows), 1 REJECTED"
    loaded = (
        conn.cursor()
        .execute("SELECT COUNT(*) FROM bronze.pos_sales WHERE run_id IN (?, ?)", *run_ids)
        .fetchone()[0]
    )
    assert loaded == 27
    assert not any((env / "Landing").rglob("*.csv"))  # everything moved
    assert (env / "Rejected" / "pos_sales" / "2026" / "11" / "28" / "sales-final.csv").exists()

    again, nothing = pipeline.run_all(load_settings(), trigger="TEST", bronze_only=True)
    assert again == 0 and nothing == []  # Landing is empty: no run row, no change
