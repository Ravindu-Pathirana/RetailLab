"""End-to-end: run one full day against a TEST database (brief, Engineering practice).

Skipped by default. Run locally with:  pytest -m e2e
Needs TEST_SQL_DATABASE in .env and a database built with scripts/build_database.ps1.
"""

import pytest

pytestmark = pytest.mark.e2e


@pytest.mark.skip(reason="TODO(you): write once bronze/silver/gold loads exist")
def test_day_1_end_to_end():
    # Suggested shape:
    #   1. rebuild or truncate the test database
    #   2. copy tests/fixtures/<small day 0 + day 1 files> into a tmp DATA_ROOT
    #   3. run --as-of 2026-11-27 then 2026-11-28
    #   4. assert: files in Archive/Rejected, row counts reconcile, rerun changes nothing
    ...
