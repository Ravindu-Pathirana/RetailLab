"""Row counts against the real test database (Task 15, requirement 1.1).

"All provided files are processed with one command; row counts in the database match the files."
The first test replays the whole real dataset with run-all into RetailDW_Test, then checks every file
(about 15 s); it is skipped when there is no dataset under DATA_ROOT. The second shows the check
catching a row that went missing from bronze.

Run locally: pytest -m e2e tests/e2e/test_row_counts.py
"""

from __future__ import annotations

from datetime import date

import pytest

from brightmart import pipeline
from brightmart.checks.row_counts import check_loaded_files
from brightmart.config import load_settings
from tests.conftest import drop_file
from tests.e2e.conftest import CONTRACTS, DATASET, copy_dataset, needs_dataset

pytestmark = pytest.mark.e2e


@needs_dataset
def test_every_real_file_has_exactly_its_rows_in_bronze(test_db, env):
    conn, run_ids = test_db
    copy_dataset(env)

    code, days = pipeline.run_all(load_settings(), trigger="TEST", bronze_only=True)  # one command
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
    _, days = pipeline.run(load_settings(), date(2026, 11, 28), trigger="TEST", bronze_only=True)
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
