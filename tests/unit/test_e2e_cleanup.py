"""The e2e fixture `test_db` deletes what a test run wrote, newest run first, and then the run itself. A gold
table that points at audit.etl_run (inserted_run_id, updated_run_id) must be cleaned there too, or deleting
the run fails on the foreign key and leaves the test database dirty (ADR 0020). Runs in CI, no SQL Server.
"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CONFTEST = (REPO / "tests" / "e2e" / "conftest.py").read_text(encoding="utf-8")


def _gold_tables_pointing_at_runs() -> dict[str, set[str]]:
    """gold table -> its columns that reference audit.etl_run."""
    found: dict[str, set[str]] = {}
    for path in sorted((REPO / "sql" / "gold").glob("*.sql")):
        text = path.read_text(encoding="utf-8")
        for table, body in re.findall(r"CREATE\s+TABLE\s+(gold\.\w+)\s*\((.*?)^\);", text, re.S | re.M):
            columns = re.findall(r"^\s*(\w+)\s+int\b[^\n]*REFERENCES\s+audit\.etl_run\b", body, re.M | re.I)
            if columns:
                found[table] = set(columns)
    return found


def test_the_store_dimension_points_at_its_runs():
    assert _gold_tables_pointing_at_runs()["gold.dim_store"] == {"inserted_run_id", "updated_run_id"}


def test_test_db_cleans_every_gold_column_that_points_at_a_run():
    teardown = CONFTEST.split("def test_db(", 1)[1].split("\ndef ", 1)[0]
    missing = [
        f"{table}.{column}"
        for table, columns in _gold_tables_pointing_at_runs().items()
        for column in columns
        if not re.search(rf"{re.escape(table)}\b[^\"]*\b{column}\s*=\s*\?", teardown)
    ]
    assert not missing, f"not cleaned up in tests/e2e/conftest.py test_db: {missing}"
