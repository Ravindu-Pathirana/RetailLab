"""Reject and warning rules on the whole real dataset, logged to audit.dq_error (Tasks 19-21, ADR 0012-0014).

The 28 provided files are replayed into RetailDW_Test, then every loaded file is checked day by day in the
silver load order: silver.usp_log_row_rules writes its findings to audit.dq_error, and its rows with no
REJECT there go into silver (a stand-in loader, conftest.load_day_by_day), so later files are checked
against them. About 30 s; skipped without a dataset.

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
    # 7 more than sold on their own, 53 together with earlier accepted returns (66 before the fix of
    # 2026-12-17, which stopped counting rejected returns in the running total of a sale line)
    "RETURN_QTY_EXCEEDS_SOLD": 60,
}

# Warnings in the provided dataset (ADR 0013): rows that load without a value the brief lets them miss.
# No store lacks a city. The 7 returns with "reason": null are the 7 dated "yesterday" (one per daily file,
# RTyyyymmdd9003): they are rejected (RETURN_DATE_INVALID), and a rejected row is not warned.
REAL_DATA_WARNINGS = {
    "CUSTOMER_CITY_MISSING": 61,  # "city": null in 61 customer records, none of them rejected
}

# Distinct rows: rejected rows (with at least one REJECT) and warned rows (loaded, with a WARN). 2,042 rejects
# but 2,038 rows: 4 rows break two rules. 3 sales rows (an invalid date and quantity -1 twice; an empty date
# and an empty quantity once) and 1 return dated "yesterday" (RT202612039003 of SO00073261: 1 unit sold,
# already returned in the file of 29 Nov).
REAL_DATA_ROWS = {"rejected": 2038, "warned": 61}


@needs_dataset
def test_real_data_rejects_and_warnings(test_db, env):
    conn, run_ids = test_db
    copy_dataset(env)
    code, days = pipeline.run_all(load_settings(), trigger="TEST")
    run_ids += [d.run_id for d in days]
    assert code == 0
    cur = conn.cursor()
    try:
        findings, rows, _ = load_day_by_day(cur, run_ids)
        runs = ", ".join(str(r) for r in run_ids)
        distinct = cur.execute(
            "SELECT severity, COUNT(*) FROM (SELECT DISTINCT severity, file_id, table_name, source_row_num "
            f"FROM audit.dq_error WHERE run_id IN ({runs})) AS r GROUP BY severity"
        ).fetchall()
        unreadable = cur.execute(
            "SELECT COUNT(*) FROM audit.v_dq_error "
            f"WHERE run_id IN ({runs}) AND (file_name IS NULL OR rule_description IS NULL)"
        ).fetchone()[0]
    finally:
        conn.rollback()  # the silver and dq_error rows were only needed for this check

    assert {rule: n for (severity, rule), n in findings.items() if severity == "REJECT"} == REAL_DATA_REJECTS
    assert {rule: n for (severity, rule), n in findings.items() if severity == "WARN"} == REAL_DATA_WARNINGS
    # rows, not rules: a row that breaks two rules is one rejected row
    assert dict(rows) == REAL_DATA_ROWS
    assert {severity: n for severity, n in distinct} == {"REJECT": rows["rejected"], "WARN": rows["warned"]}
    assert unreadable == 0
