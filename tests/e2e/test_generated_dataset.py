"""A generated dataset through the whole pipeline (Task 42, ADR 0038).

The large-data generator writes a small dataset (the 0.5 million-line run is in ADR 0038); run-all loads it
like the provided data: every day succeeds, every source balances, gold equals silver, the late-arriving
customers end up filled in, and the pipeline finds every kind of rejected row of the provided data.
Needs no provided dataset.

Run locally: pytest -m e2e tests/e2e/test_generated_dataset.py   (~20 s)
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from brightmart import pipeline
from brightmart.config import load_settings
from tests.e2e.test_one_day import calendar_kept  # noqa: F401

pytestmark = pytest.mark.e2e

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "generate_large_dataset.py"
_spec = importlib.util.spec_from_file_location("generate_large_dataset", SCRIPT)
gen = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = gen
_spec.loader.exec_module(gen)

# every REJECT rule the provided data breaks (Docs/dq_rules.md), and its one warning
RULES_OF_THE_PROVIDED_DATA = {
    "SALES_QTY_MISSING",
    "SALES_DATE_INVALID",
    "SALES_PRICE_MISSING",
    "SALES_QTY_NOT_POSITIVE",
    "SALES_DATE_MISSING",
    "SALES_PRODUCT_ORPHAN",
    "SALES_STORE_ORPHAN",
    "RETURN_QTY_EXCEEDS_SOLD",
    "RETURN_ORDER_ORPHAN",
    "RETURN_DATE_INVALID",
    "PRODUCT_CATEGORY_ORPHAN",
    "CUSTOMER_CITY_MISSING",
}


def test_a_generated_dataset_loads_like_the_provided_one(calendar_kept, test_db, env):  # noqa: F811
    conn, run_ids = test_db
    assert gen.main(["--out", str(env), "--sales-lines", "10000", "--seed", "42"]) == 0

    code, days = pipeline.run_all(load_settings(), trigger="TEST")
    run_ids += [d.run_id for d in days]

    assert code == pipeline.EXIT_OK and len(days) == 8
    assert all(d.status == "SUCCEEDED" for d in days), [d.message for d in days if d.status != "SUCCEEDED"]
    assert all(f.status == "LOADED" for d in days for f in d.files)  # every file passes its contract
    assert [(d.layers.sources_unbalanced, d.layers.gold_checks_failed) for d in days] == [(0, 0)] * 8
    cur = conn.cursor()
    rules = {r[0] for r in cur.execute("SELECT DISTINCT rule_code FROM audit.dq_error").fetchall()}
    assert rules == RULES_OF_THE_PROVIDED_DATA
    # customers who bought the day before the CRM sent them: a placeholder first, then filled in (same key)
    plan = gen.Generator(10_000, 42)
    plan.build()
    plan.crm_plan()  # the same plan main() made: the same seed, the same first steps
    early = [c for ids in plan.early_buyers.values() for c in ids]
    marks = ", ".join("?" * len(early))
    filled = cur.execute(
        f"SELECT COUNT(DISTINCT c.customer_id) FROM gold.dim_customer AS c "
        f"JOIN gold.fact_sales AS f ON f.customer_key = c.customer_key "
        f"WHERE c.customer_id IN ({marks}) AND c.is_inferred = 0",
        *early,
    ).fetchone()[0]
    assert early and filled == len(early)
    assert cur.execute("SELECT COUNT(*) FROM gold.dim_customer WHERE is_inferred = 1").fetchone()[0] == 0
    corrections = cur.execute(
        "SELECT SUM(rows_updated) FROM audit.silver_load WHERE table_name = 'pos_sales'"
    ).fetchone()[0]
    assert corrections >= 1  # the re-sent order lines of 1 Dec updated their row
    new_store = cur.execute("SELECT COUNT(*) FROM gold.dim_store WHERE store_code = 'STR013'").fetchone()[0]
    assert new_store == 1
    conn.commit()
