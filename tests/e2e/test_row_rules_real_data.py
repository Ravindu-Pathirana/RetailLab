"""Reject and warning rules on the whole real dataset (Tasks 19 and 20, ADR 0012 and 0013).

The 28 provided files are replayed into RetailDW_Test, then every loaded file is checked day by day in the
silver load order, its rows with no reject going into silver (a stand-in loader, conftest.load_day_by_day)
so that later files are checked against them. About 30 s; skipped without a dataset.

Run locally: pytest -m e2e tests/e2e/test_row_rules_real_data.py
"""

from __future__ import annotations

import pytest

from brightmart import pipeline
from brightmart.config import load_settings
from tests.e2e.conftest import copy_dataset, load_day_by_day, needs_dataset

pytestmark = pytest.mark.e2e

# Rejects in the provided dataset (all 28 files), checked against Docs/data_profile.md and an independent
# Python count over the raw files (ADR 0012).
REAL_DATA_REJECTS = {
    "SALES_DATE_INVALID": 545,  # 12-03-26 x140, 2026-02-30 x139, N/A x134, 31/31/2026 x132
    "SALES_DATE_MISSING": 133,
    "SALES_QTY_MISSING": 579,  # 576 in the history file + 3 in the daily files
    "SALES_QTY_NOT_POSITIVE": 318,  # quantity -1
    "SALES_PRICE_MISSING": 354,  # 351 + 3
    "SALES_STORE_ORPHAN": 2,  # STR099
    "SALES_PRODUCT_ORPHAN": 4,  # SKU-99999, SKU-12345, SKU-00000
    "PRODUCT_CATEGORY_ORPHAN": 1,  # XXX
    "RETURN_DATE_INVALID": 7,  # yesterday
    # 7 x SO99999999 (never existed), 29 for sale lines that were themselves rejected, and 3 that land before
    # their late-arriving sale (re-checked by later runs, ADR 0012)
    "RETURN_ORDER_ORPHAN": 39,
    "RETURN_QTY_EXCEEDS_SOLD": 66,  # 7 more than sold on their own, 59 together with earlier returns
}

# Warnings in the provided dataset (ADR 0013): rows that load without a value the brief lets them miss.
# No store lacks a city. The 7 returns with "reason": null are the 7 dated "yesterday" (one per daily file,
# RTyyyymmdd9003): they are rejected (RETURN_DATE_INVALID), and a rejected row is not warned.
REAL_DATA_WARNINGS = {
    "CUSTOMER_CITY_MISSING": 61,  # "city": null in 61 customer records, none of them rejected
}


@needs_dataset
def test_real_data_rejects_and_warnings(test_db, env):
    conn, run_ids = test_db
    copy_dataset(env)
    code, days = pipeline.run_all(load_settings(), trigger="TEST")
    run_ids += [d.run_id for d in days]
    assert code == 0
    cur = conn.cursor()
    try:
        rejects, warnings, _ = load_day_by_day(cur, run_ids)
    finally:
        conn.rollback()  # the silver rows were only needed for the orphan checks

    assert dict(rejects) == REAL_DATA_REJECTS
    assert dict(warnings) == REAL_DATA_WARNINGS
