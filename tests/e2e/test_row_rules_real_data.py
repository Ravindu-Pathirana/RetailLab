"""The whole real dataset through the row rules, the silver load, reconciliation and the DQ score
(Tasks 19-24, ADR 0012-0017), the calendar gold.dim_date sized from it (Task 26, ADR 0019) and
the dimensions gold.dim_store, gold.dim_product and gold.dim_customer and the facts gold.fact_sales and
gold.fact_returns loaded at the end of each day, walk-in sales on the walk-in member, each gold load
reading only the silver rows written since its watermark, and gold reconciled with silver after every day
(Tasks 27-34, ADR 0020-0027).

The 28 provided files are replayed into RetailDW_Test, then every loaded file goes into silver day by day in
the silver load order (conftest.load_day_by_day): silver.usp_load_table logs the rejects and warnings of a
file to audit.dq_error, then loads the rest (duplicates removed, corrections applied), and
silver.usp_recheck_late_returns loads returns whose sale arrived after them; then every run is reconciled
(audit.usp_reconcile_run) and scored (audit.usp_score_run). About 30 s; skipped without a dataset.

Run locally: pytest -m e2e tests/e2e/test_row_rules_real_data.py
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from brightmart import pipeline
from brightmart.config import load_settings
from tests.e2e.conftest import (
    SOURCE_TABLES,
    copy_dataset,
    load_day_by_day,
    load_dim_customer,
    load_dim_product,
    load_dim_store,
    load_fact_returns,
    load_fact_sales,
    needs_dataset,
    reconcile_gold,
    reconcile_run,
    score_run,
)
from tests.e2e.test_dim_store import differences as dim_store_differences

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
    # 7 x SO99999999 (never existed) and 29 for sale lines that were themselves rejected. 39 until Task 22:
    # the 3 returns that land before their late-arriving sale (SO00074844, SO00074942) are checked again
    # once the sale is in silver, and load (ADR 0015)
    "RETURN_ORDER_ORPHAN": 36,
    # 7 more than sold on their own, 54 together with earlier accepted returns. 61 since Task 22: the late
    # return RT2026120100015 (1 of the 2 units of SO00074844/2) now loads, so RT2026120300079 (2 units, 3 Dec)
    # is more than is left (60 before; 66 before the fix of 2026-12-17)
    "RETURN_QTY_EXCEEDS_SOLD": 61,
}

# Warnings in the provided dataset (ADR 0013): rows that load without a value the brief lets them miss.
# No store lacks a city. The 7 returns with "reason": null are the 7 dated "yesterday" (one per daily file,
# RTyyyymmdd9003): they are rejected (RETURN_DATE_INVALID), and a rejected row is not warned.
REAL_DATA_WARNINGS = {
    "CUSTOMER_CITY_MISSING": 61,  # "city": null in 61 customer records, none of them rejected
}

# Distinct rows with at least one REJECT / WARN at the end. 2,040 rejects on 2,036 rows: 4 rows break two
# rules. 3 sales rows (an invalid date and quantity -1 twice; an empty date and an empty quantity once) and
# 1 return dated "yesterday" (RT202612039003 of SO00073261: 1 unit sold, already returned on 29 Nov).
REAL_DATA_ROWS = {"REJECT": 2036, "WARN": 61}

# The silver load, per bronze table (ADR 0015): every row received is counted once,
# received = rejected + duplicate + outdated + inserted + updated (the procedure checks it, too).
# rejected = rejected when the file was loaded (the 3 late returns were rejected then, loaded later).
REAL_DATA_LOAD = {
    # 12 stores twice (27 and 30 Nov): 11 unchanged, STR005 renamed; STR013 new on 30 Nov
    "store_master": dict(received=25, rejected=0, warned=0, duplicate=11, outdated=0, inserted=13, updated=1),
    "erp_category": dict(received=16, rejected=0, warned=0, duplicate=8, outdated=0, inserted=8, updated=0),
    # SKU-10001 twice and SKU-77777 in unknown category XXX (rejected) in the 27 Nov file; on 29 Nov 130
    # unchanged, 14 changed (price, category, inactive), 3 new (SKU-10500..10502); SKU-77777 is not sent again
    "erp_product": dict(
        received=293, rejected=1, warned=0, duplicate=131, outdated=0, inserted=147, updated=14
    ),
    # C000006 twice in the FULL file; the deltas: 13 re-sent with only a new updated_at, 162 changes, 92 new
    "crm_customer": dict(
        received=2768, rejected=0, warned=61, duplicate=14, outdated=0, inserted=2592, updated=162
    ),
    # 1,683 exact duplicate rows (20 of them are rejected copies); 5 lines of 30 Nov re-sent on 1 Dec with a
    # new quantity: 4 corrections applied, 1 rejected (SO00074886/2, empty quantity)
    "pos_sales": dict(
        received=170464, rejected=1932, warned=0, duplicate=1663, outdated=0, inserted=166865, updated=4
    ),
    "returns": dict(
        received=3380,
        rejected=106,
        warned=0,
        duplicate=0,
        outdated=0,
        inserted=3274,
        updated=0,
        late_loaded=3,
    ),
}

# The DQ score per source per run (Task 24, ADR 0017): (rows - rejected - 0.5 x warned) / rows, 4 decimals.
# The returns score low every day after Day 0 (orphans and returns of more than was sold: 6-15 of ~85
# rows), so with the default threshold of 0.95 they alert on 7 runs; everything else stays above it.
REAL_DATA_SCORES = {
    "2026-11-27": dict(
        store_master="1.0000",
        erp_products="0.9935",
        crm_customers="0.9884",
        pos_sales="0.9887",
        returns="0.9910",
    ),
    "2026-11-28": dict(crm_customers="1.0000", pos_sales="0.9930", returns="0.9146"),
    "2026-11-29": dict(erp_products="1.0000", crm_customers="0.9844", pos_sales="1.0000", returns="0.9286"),
    "2026-11-30": dict(store_master="1.0000", crm_customers="1.0000", pos_sales="1.0000", returns="0.8721"),
    "2026-12-01": dict(crm_customers="1.0000", pos_sales="0.9545", returns="0.8372"),
    "2026-12-02": dict(crm_customers="1.0000", pos_sales="1.0000", returns="0.8256"),
    "2026-12-03": dict(crm_customers="0.9878", pos_sales="0.9876", returns="0.8471"),
    "2026-12-04": dict(crm_customers="0.9857", pos_sales="0.9940", returns="0.8235"),
}
SILVER_ROWS = {
    "store": 13,
    "category": 8,
    "product": 147,
    "customer": 2592,
    "sales_line": 166865,
    "return_line": 3277,  # 3,274 + the 3 late returns
}

# An independent check of silver: per business key, the latest row (landing date, then file, then row) that
# has no REJECT must be the row silver holds, with the same values (the columns row_hash covers).
# bronze table -> (silver table, key, compared columns)
SILVER = {
    "store_master": ("store", ["store_code"], ["store_name", "city", "state", "region", "open_date"]),
    "erp_category": ("category", ["category_code"], ["category_name", "department"]),
    "erp_product": (
        "product",
        ["sku"],
        ["product_name", "category_code", "unit_cost", "list_price", "is_active"],
    ),
    "crm_customer": (
        "customer",
        ["customer_id"],
        ["first_name", "last_name", "email", "phone", "city", "state", "loyalty_tier"],
    ),
    "pos_sales": (
        "sales_line",
        ["order_id", "line_number"],
        [
            "order_date",
            "store_code",
            "customer_id",
            "product_sku",
            "quantity",
            "unit_price",
            "discount_pct",
            "payment_method",
        ],
    ),
    "returns": (
        "return_line",
        ["return_id"],
        ["order_id", "line_number", "return_date", "quantity", "reason"],
    ),
}


def _silver_check(cur, bronze: str) -> tuple[int, int, int]:
    """(latest valid versions, silver rows, rows whose values differ from the latest valid version)."""
    silver, key, compared = SILVER[bronze]
    binary = " COLLATE Latin1_General_100_BIN2"

    def values(alias: str) -> str:
        return ", ".join(f"CAST({alias}.{c} AS nvarchar(400)){binary}" for c in compared)

    on = " AND ".join(f"t.{k} = w.{k}" for k in key)
    return tuple(
        cur.execute(
            f"WITH latest AS (SELECT v.*, ROW_NUMBER() OVER (PARTITION BY {', '.join('v.' + k for k in key)} "
            f"ORDER BY v.landing_date DESC, v.file_id DESC, v.source_row_num DESC) AS rn "
            f"FROM silver.v_clean_{bronze} AS v WHERE NOT EXISTS (SELECT 1 FROM audit.dq_error AS e "
            f"WHERE e.file_id = v.file_id AND e.table_name = '{bronze}' "
            f"AND e.source_row_num = v.source_row_num "
            f"AND e.severity = 'REJECT')) "
            f"SELECT (SELECT COUNT(*) FROM latest WHERE rn = 1), (SELECT COUNT(*) FROM silver.{silver}), "
            f"(SELECT COUNT(*) FROM latest AS w JOIN silver.{silver} AS t ON {on} WHERE w.rn = 1 "
            f"AND EXISTS (SELECT {values('w')} EXCEPT SELECT {values('t')}))"
        ).fetchone()
    )


@needs_dataset
def test_real_data_rules_silver_load_reconciliation_and_scores(test_db, env):
    conn, run_ids = test_db
    copy_dataset(env)
    code, days = pipeline.run_all(load_settings(), trigger="TEST", bronze_only=True)
    run_ids += [d.run_id for d in days]
    assert code == 0
    cur = conn.cursor()
    try:
        store_days = {}  # gold.dim_store after each day (Task 27): (stores, inserted, updated, STR005)
        product_days = {}  # gold.dim_product after each day (Task 28): (counts of the load, rows, current)
        # gold.dim_customer after each day (Task 29): (counts of the load, rows, current, placeholders now),
        # and customer_id -> (day, key) of each placeholder when it was made
        customer_days, placeholders = {}, {}

        fact_days = {}  # gold.fact_sales after each day (Task 30): (inserted, updated, rows)
        return_days = {}  # gold.fact_returns after each day (Task 31): (inserted, updated, rows)
        # silver rows read by the incremental loads each day (Task 33): (customer sale lines for placeholders,
        # sale lines, return lines), and whether every watermark moved to that day's run
        watermark_days = {}
        gold_checks_failed = {}  # audit.usp_reconcile_gold after each day (Task 34): checks that differ

        def gold_day(landing_date, run_id):
            cur.execute("EXEC gold.usp_load_dim_date ?", str(landing_date))  # before any fact
            customer_days[str(landing_date)] = (
                *load_dim_customer(cur, run_id).values(),
                *cur.execute(
                    "SELECT COUNT(*), SUM(CAST(is_current AS int)), SUM(CAST(is_inferred AS int)) "
                    "FROM gold.dim_customer WHERE customer_key <> -1"  # the walk-in member: below
                ).fetchone(),
            )
            for customer_id, key in cur.execute(
                "SELECT customer_id, customer_key FROM gold.dim_customer WHERE is_inferred = 1"
            ).fetchall():
                placeholders.setdefault(customer_id, (str(landing_date), key))
            product_days[str(landing_date)] = (
                *load_dim_product(cur, run_id),
                *cur.execute(
                    "SELECT COUNT(*), SUM(CAST(is_current AS int)) FROM gold.dim_product"
                ).fetchone(),
            )
            inserted, updated = load_dim_store(cur, run_id)
            atlanta = cur.execute(
                "SELECT (SELECT COUNT(*) FROM gold.dim_store), store_key, store_name FROM gold.dim_store "
                "WHERE store_code = 'STR005'"
            ).fetchone()
            store_days[str(landing_date)] = (atlanta[0], inserted, updated, atlanta[1], atlanta[2])
            fact_days[str(landing_date)] = (
                *load_fact_sales(cur, run_id),
                cur.execute("SELECT COUNT(*) FROM gold.fact_sales").fetchone()[0],
            )
            return_days[str(landing_date)] = (
                *load_fact_returns(cur, run_id),
                cur.execute("SELECT COUNT(*) FROM gold.fact_returns").fetchone()[0],
            )
            read = dict(cur.execute("SELECT process_name, rows_read FROM audit.watermark").fetchall())
            moved = cur.execute(
                "SELECT COUNT(*) FROM audit.watermark WHERE last_run_id = ? AND last_landing_date = ?",
                run_id,
                landing_date,
            ).fetchone()[0]
            gold_checks_failed[str(landing_date)] = reconcile_gold(cur, run_id)
            watermark_days[str(landing_date)] = (
                read["gold.dim_customer"],
                read["gold.fact_sales"],
                read["gold.fact_returns"],
                moved == 3,
            )

        findings, loads, _ = load_day_by_day(cur, run_ids, after_day=gold_day)
        runs = ", ".join(str(r) for r in run_ids)
        unbalanced = sum(reconcile_run(cur, run_id) for run_id in run_ids)
        reconciled = cur.execute(
            "SELECT source_name, SUM(files_loaded + files_rejected + files_skipped) AS files, "
            "SUM(rows_received) AS received, SUM(rows_rejected) AS rejected, "
            "SUM(duplicates_removed) AS duplicates_removed, SUM(rows_inserted) AS inserted, "
            "SUM(rows_updated) AS updated, SUM(rows_warned) AS warned, SUM(rows_late_loaded) AS late_loaded, "
            "SUM(rows_unexplained) AS unexplained "
            f"FROM audit.reconciliation WHERE run_id IN ({runs}) GROUP BY source_name"
        ).fetchall()
        below = sum(score_run(cur, run_id, 0.95) for run_id in run_ids)
        scored = cur.execute(
            f"SELECT as_of_date, source_name, score FROM audit.v_dq_score WHERE run_id IN ({runs})"
        ).fetchall()
        files = dict(
            cur.execute(
                f"SELECT source_name, COUNT(*) FROM audit.file_log WHERE run_id IN ({runs}) "
                "GROUP BY source_name"
            ).fetchall()
        )
        distinct = cur.execute(
            "SELECT severity, COUNT(*) FROM (SELECT DISTINCT severity, file_id, table_name, source_row_num "
            f"FROM audit.dq_error WHERE run_id IN ({runs})) AS r GROUP BY severity"
        ).fetchall()
        unreadable = cur.execute(
            "SELECT COUNT(*) FROM audit.v_dq_error "
            f"WHERE run_id IN ({runs}) AND (file_name IS NULL OR rule_description IS NULL)"
        ).fetchone()[0]
        checks = {bronze: _silver_check(cur, bronze) for bronze in SILVER}
        named = cur.execute(
            "SELECT "
            "(SELECT quantity FROM silver.sales_line WHERE order_id = 'SO00074885' AND line_number = 1), "
            "(SELECT quantity FROM silver.sales_line WHERE order_id = 'SO00074886' AND line_number = 2), "
            "(SELECT store_name FROM silver.store WHERE store_code = 'STR005'), "
            "(SELECT COUNT(*) FROM silver.return_line WHERE order_id IN ('SO00074844', 'SO00074942'))"
        ).fetchone()
        # gold.dim_date (Task 26, ADR 0019): sized from the silver dates, a row for every sale and return
        cur.execute("EXEC gold.usp_load_dim_date '2026-12-04'")
        calendar = cur.execute(
            "SELECT MIN(calendar_date), MAX(calendar_date), COUNT(*), "
            "(SELECT COUNT(*) FROM silver.sales_line AS s WHERE NOT EXISTS "
            "(SELECT 1 FROM gold.dim_date AS d WHERE d.calendar_date = s.order_date)) + "
            "(SELECT COUNT(*) FROM silver.return_line AS r WHERE NOT EXISTS "
            "(SELECT 1 FROM gold.dim_date AS d WHERE d.calendar_date = r.return_date)) FROM gold.dim_date"
        ).fetchone()
        store_differences = dim_store_differences(cur)
        denver = cur.execute(
            "SELECT store_name, city, state, region, open_date FROM gold.dim_store "
            "WHERE store_code = 'STR013'"
        ).fetchone()
        product_changes = cur.execute(
            "SELECT SUM(IIF(a.list_price <> b.list_price, 1, 0)), "
            "SUM(IIF(a.category_code <> b.category_code, 1, 0)), "
            "SUM(IIF(a.is_active = 1 AND b.is_active = 0, 1, 0)), MIN(a.valid_to), MAX(b.valid_from) "
            "FROM gold.dim_product AS a JOIN gold.dim_product AS b ON b.sku = a.sku "
            "AND b.version_number = a.version_number + 1"
        ).fetchone()
        # every sale finds exactly one version: (sales finding none, sales finding more than one)
        sale_versions = cur.execute(
            "SELECT SUM(IIF(n = 0, 1, 0)), SUM(IIF(n > 1, 1, 0)) FROM (SELECT (SELECT COUNT(*) "
            "FROM gold.dim_product AS d WHERE d.sku = s.product_sku "
            "AND s.order_date BETWEEN d.valid_from AND d.valid_to) AS n FROM silver.sales_line AS s) AS x"
        ).fetchone()
        customer_changes = dict(
            cur.execute(
                "SELECT CONCAT_WS('+', IIF(a.loyalty_tier <> b.loyalty_tier, 'tier', NULL), "
                "IIF(ISNULL(a.city, '~') <> ISNULL(b.city, '~'), 'city', NULL), "
                "IIF(ISNULL(a.state, '~') <> ISNULL(b.state, '~'), 'state', NULL)) AS what, COUNT(*) "
                "FROM gold.dim_customer AS a JOIN gold.dim_customer AS b ON b.customer_id = a.customer_id "
                "AND b.version_number = a.version_number + 1 GROUP BY CONCAT_WS('+', "
                "IIF(a.loyalty_tier <> b.loyalty_tier, 'tier', NULL), "
                "IIF(ISNULL(a.city, '~') <> ISNULL(b.city, '~'), 'city', NULL), "
                "IIF(ISNULL(a.state, '~') <> ISNULL(b.state, '~'), 'state', NULL))"
            ).fetchall()
        )
        # every sale of a customer finds exactly one version: (none, more than one, sales with a customer)
        sale_customers = cur.execute(
            "SELECT SUM(IIF(n = 0, 1, 0)), SUM(IIF(n > 1, 1, 0)), COUNT(*) FROM (SELECT (SELECT COUNT(*) "
            "FROM gold.dim_customer AS d WHERE d.customer_id = s.customer_id "
            "AND s.order_date BETWEEN d.valid_from AND d.valid_to) AS n FROM silver.sales_line AS s "
            "WHERE s.customer_id IS NOT NULL) AS x"
        ).fetchone()
        completed = {
            r.customer_id: (r.customer_key, r.loyalty_tier, r.is_inferred)
            for r in cur.execute(
                "SELECT customer_id, customer_key, loyalty_tier, is_inferred FROM gold.dim_customer "
                "WHERE version_number = 1 AND customer_id IN ('C002518', 'C002519', 'C002520', 'C002521', "
                "'C002522')"
            )
        }
        customer_differences = cur.execute(
            "SELECT COUNT(*) FROM (SELECT customer_id, first_name COLLATE Latin1_General_100_BIN2 AS f, "
            "last_name COLLATE Latin1_General_100_BIN2 AS l, city COLLATE Latin1_General_100_BIN2 AS c, "
            "state, loyalty_tier, source_updated_at FROM gold.dim_customer "
            "WHERE is_current = 1 AND customer_key <> -1 EXCEPT "
            "SELECT customer_id, first_name, last_name, city, state, loyalty_tier, updated_at_source "
            "FROM silver.customer) AS x"
        ).fetchone()[0]
        # walk-in sales (Task 32): (walk-in lines, of them on the walk-in member, walk-in net sales, the same
        # in silver, walk-in share, walk-in returns on the member, sale lines on an unknown customer)
        walk_in = cur.execute(
            "SELECT SUM(CAST(is_walk_in AS int)), SUM(IIF(is_walk_in = 1 AND customer_key = -1, 1, 0)), "
            "SUM(IIF(is_walk_in = 1, net_sales, 0)), "
            "(SELECT SUM(net_sales) FROM silver.sales_line WHERE customer_id IS NULL), "
            "CAST(SUM(IIF(is_walk_in = 1, net_sales, 0)) / SUM(net_sales) AS decimal(6, 4)), "
            "(SELECT COUNT(*) FROM gold.fact_returns WHERE is_walk_in = 1 AND customer_key = -1), "
            "(SELECT COUNT(*) FROM gold.fact_sales AS f JOIN gold.dim_customer AS c "
            "ON c.customer_key = f.customer_key WHERE c.is_inferred = 1) FROM gold.fact_sales"
        ).fetchone()
        walk_in_member = cur.execute(
            "SELECT customer_id, first_name, last_name, loyalty_tier, valid_from, valid_to, inserted_run_id "
            "FROM gold.dim_customer WHERE customer_key = -1"
        ).fetchall()
        by_tier = {  # "sales by loyalty tier", walk-in sales as their own tier
            r.loyalty_tier: (r.lines, r.net_sales)
            for r in cur.execute(
                "SELECT c.loyalty_tier, COUNT(*) AS lines, SUM(f.net_sales) AS net_sales "
                "FROM gold.fact_sales AS f JOIN gold.dim_customer AS c ON c.customer_key = f.customer_key "
                "GROUP BY c.loyalty_tier"
            )
        }
        # gold.fact_sales against silver: (rows, rows, net sales, net sales, lines that differ)
        fact_vs_silver = cur.execute(
            "SELECT (SELECT COUNT(*) FROM gold.fact_sales), (SELECT COUNT(*) FROM silver.sales_line), "
            "(SELECT SUM(net_sales) FROM gold.fact_sales), (SELECT SUM(net_sales) FROM silver.sales_line), "
            "(SELECT COUNT(*) FROM silver.sales_line AS s LEFT JOIN gold.fact_sales AS f "
            "ON f.order_id = s.order_id AND f.line_number = s.line_number WHERE f.order_id IS NULL "
            "OR f.net_sales <> s.net_sales OR f.quantity <> s.quantity OR f.source_row_hash <> s.row_hash)"
        ).fetchone()
        # (walk-in lines, customer lines, lines whose product or customer version is not the one valid on the
        # order date, gross sales, discount, cost of sales, gross margin)
        fact_checks = cur.execute(
            "SELECT SUM(CAST(f.is_walk_in AS int)), SUM(1 - CAST(f.is_walk_in AS int)), "
            "SUM(IIF(f.unit_cost <> p.unit_cost OR d.calendar_date NOT BETWEEN p.valid_from AND p.valid_to "
            "OR d.calendar_date NOT BETWEEN ISNULL(c.valid_from, d.calendar_date) "
            "AND ISNULL(c.valid_to, d.calendar_date), 1, 0)), "
            "SUM(f.gross_sales), SUM(f.discount_amount), SUM(f.cost_of_sales), SUM(f.gross_margin) "
            "FROM gold.fact_sales AS f JOIN gold.dim_date AS d ON d.date_key = f.date_key "
            "JOIN gold.dim_product AS p ON p.product_key = f.product_key "
            "LEFT JOIN gold.dim_customer AS c ON c.customer_key = f.customer_key"
        ).fetchone()
        corrected = {
            (r.order_id, r.line_number): (r.quantity, r.net_sales)
            for r in cur.execute(
                "SELECT order_id, line_number, quantity, net_sales FROM gold.fact_sales "
                "WHERE updated_run_id IS NOT NULL"
            )
        }
        product_differences = cur.execute(
            "SELECT COUNT(*) FROM (SELECT sku, product_name COLLATE Latin1_General_100_BIN2 AS product_name, "
            "category_code, unit_cost, list_price, is_active, source_row_hash FROM gold.dim_product "
            "WHERE is_current = 1 EXCEPT SELECT sku, product_name, category_code, unit_cost, list_price, "
            "is_active, row_hash FROM silver.product) AS x"
        ).fetchone()[0]
        # gold against silver after the last day (Task 34): check -> (silver value, gold value)
        gold_reconciled = {
            r.check_name: (r.silver_value, r.gold_value)
            for r in cur.execute(
                "SELECT check_name, silver_value, gold_value FROM audit.gold_reconciliation WHERE run_id = ?",
                run_ids[-1],
            )
        }
        # per order month: (months, months not balanced, first month, last month)
        months = cur.execute(
            "SELECT COUNT(*), SUM(1 - CAST(is_balanced AS int)), MIN(year_month), MAX(year_month) "
            "FROM audit.v_sales_reconciliation_by_month"
        ).fetchone()
        sale_line = "JOIN gold.fact_sales AS s ON s.order_id = r.order_id AND s.line_number = r.line_number"
        # gold.fact_returns against silver: (rows, rows, quantity, quantity, lines that differ,
        # returned value, returned value recomputed from silver)
        returns_vs_silver = cur.execute(
            "SELECT (SELECT COUNT(*) FROM gold.fact_returns), (SELECT COUNT(*) FROM silver.return_line), "
            "(SELECT SUM(quantity) FROM gold.fact_returns), (SELECT SUM(quantity) FROM silver.return_line), "
            "(SELECT COUNT(*) FROM silver.return_line AS r LEFT JOIN gold.fact_returns AS f "
            "ON f.return_id = r.return_id WHERE f.return_id IS NULL OR f.quantity <> r.quantity "
            "OR f.order_id <> r.order_id OR f.line_number <> r.line_number "
            "OR f.source_row_hash <> r.row_hash), "
            "(SELECT SUM(returned_value) FROM gold.fact_returns), "
            "(SELECT SUM(ROUND(r.quantity * s.net_sales / s.quantity, 2)) FROM silver.return_line AS r "
            "JOIN silver.sales_line AS s ON s.order_id = r.order_id AND s.line_number = r.line_number)"
        ).fetchone()
        # (keys that differ from the sale line's, walk-in returns, whole-line returns, whole-line returns
        # whose value is not the line's net sales, returns dated before their sale)
        return_checks = cur.execute(
            "SELECT SUM(IIF(s.store_key <> r.store_key OR s.product_key <> r.product_key "
            "OR s.is_walk_in <> r.is_walk_in "
            "OR ISNULL(s.customer_key, -1) <> ISNULL(r.customer_key, -1), 1, 0)), "
            "SUM(CAST(r.is_walk_in AS int)), SUM(IIF(r.quantity = s.quantity, 1, 0)), "
            "SUM(IIF(r.quantity = s.quantity AND r.returned_value <> s.net_sales, 1, 0)), "
            f"SUM(IIF(r.date_key < s.date_key, 1, 0)) FROM gold.fact_returns AS r {sale_line}"
        ).fetchone()
        # 1 of 2 units of a line with net sales 38.21: 19.105, rounded half away from zero
        half_up = cur.execute(
            "SELECT r.quantity, s.quantity, s.net_sales, r.returned_value, r.reason, r.date_key "
            f"FROM gold.fact_returns AS r {sale_line} WHERE r.return_id = 'RT2026113000062'"
        ).fetchone()
        late_returns = cur.execute(  # loaded by a later run than their landing date: the sale came later
            "SELECT r.return_id, CONVERT(char(10), r.landing_date, 23), CONVERT(char(10), e.as_of_date, 23) "
            "FROM gold.fact_returns AS r JOIN audit.etl_run AS e ON e.run_id = r.inserted_run_id "
            "WHERE e.as_of_date <> r.landing_date ORDER BY r.return_id"
        ).fetchall()
    finally:
        conn.rollback()  # the silver and dq_error rows were only needed for this check

    assert {rule: n for (severity, rule), n in findings.items() if severity == "REJECT"} == REAL_DATA_REJECTS
    assert {rule: n for (severity, rule), n in findings.items() if severity == "WARN"} == REAL_DATA_WARNINGS
    # rows, not rules: a row that breaks two rules is one rejected row
    assert dict(distinct) == REAL_DATA_ROWS
    assert unreadable == 0

    assert {table: dict(c) for table, c in loads.items()} == REAL_DATA_LOAD
    # the rows rejected when loaded, less the late returns loaded since, are the rejected rows at the end
    rejected = sum(c["rejected"] for c in loads.values()) - loads["returns"]["late_loaded"]
    assert rejected == REAL_DATA_ROWS["REJECT"]
    # reconciliation (Task 23, ADR 0016): every source of every run balances, and the runs together add up
    # to the silver load's counts above, with "duplicates removed" = duplicate + outdated
    assert unbalanced == 0
    for r in reconciled:
        tables = [REAL_DATA_LOAD[t] for t in SOURCE_TABLES[r.source_name]]
        total = {k: sum(t.get(k, 0) for t in tables) for k in ("received", "rejected", "inserted", "updated")}
        total |= {k: sum(t.get(k, 0) for t in tables) for k in ("warned", "late_loaded")}
        total["duplicates_removed"] = sum(t["duplicate"] + t["outdated"] for t in tables)
        assert {k: getattr(r, k) for k in total} == total, r.source_name
        assert (r.files, r.unexplained) == (files[r.source_name], 0), r.source_name
    assert {r.source_name for r in reconciled} == set(SOURCE_TABLES)
    # the DQ score (Task 24, ADR 0017)
    found_scores: dict[str, dict[str, Decimal]] = {}
    for r in scored:
        found_scores.setdefault(str(r.as_of_date), {})[r.source_name] = r.score
    expected_scores = {d: {k: Decimal(v) for k, v in s.items()} for d, s in REAL_DATA_SCORES.items()}
    assert found_scores == expected_scores
    assert below == 7
    for bronze, (latest, silver_rows, different) in checks.items():
        assert latest == silver_rows == SILVER_ROWS[SILVER[bronze][0]], bronze
        assert different == 0, bronze
    # a correction applied (quantity 4 -> 5), a correction rejected (empty quantity: 6 stays), a rename, and
    # the 3 late returns
    assert tuple(named) == (5, 6, "BrightMart Atlanta Midtown", 3)
    # the calendar (Task 26): whole years from 1 Jan 2023 (the oldest sale is 2023-11-29) to at least the end
    # of 2027, one row per day, and no sale or return without its day
    first, last, days, undated = calendar
    assert first == date(2023, 1, 1) and last >= date(2027, 12, 31)
    assert (days, undated) == ((last - first).days + 1, 0)
    # the stores (Task 27): loaded at the end of each day. 12 stores on Day 0; on 30 Nov the store master
    # renames STR005 (overwritten in place: same key) and adds Denver; on the other days nothing is touched
    atlanta_key = store_days["2026-11-27"][3]
    old, new = "BrightMart Atlanta", "BrightMart Atlanta Midtown"
    assert store_days == {
        "2026-11-27": (12, 12, 0, atlanta_key, old),
        "2026-11-28": (12, 0, 0, atlanta_key, old),
        "2026-11-29": (12, 0, 0, atlanta_key, old),
        "2026-11-30": (13, 1, 1, atlanta_key, new),
        "2026-12-01": (13, 0, 0, atlanta_key, new),
        "2026-12-02": (13, 0, 0, atlanta_key, new),
        "2026-12-03": (13, 0, 0, atlanta_key, new),
        "2026-12-04": (13, 0, 0, atlanta_key, new),
    }
    assert store_differences == 0  # every store as silver holds it
    assert tuple(denver) == ("BrightMart Denver", "Denver", "CO", "West", date(2026, 11, 30))
    # the products (Task 28): 144 on Day 0; on 29 Nov 3 new products and 14 new versions (10 price changes,
    # 2 moved from SNK to BAK, 2 deactivated), each old version closed on 28 Nov; nothing on the other days
    unchanged = (0, 0, 0, 161, 147)
    assert product_days == {
        "2026-11-27": (144, 0, 0, 144, 144),
        "2026-11-28": (0, 0, 0, 144, 144),
        "2026-11-29": (3, 14, 0, 161, 147),
        **{d: unchanged for d in ("2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04")},
    }
    assert tuple(product_changes) == (10, 2, 2, date(2026, 11, 28), date(2026, 11, 29))
    assert tuple(sale_versions) == (0, 0)
    assert product_differences == 0  # the current versions are silver's products
    # the customers (Task 29): 2,500 from the FULL extract (C000006 twice); then the deltas' new customers
    # and 162 changes (98 tier, 63 city and state, 1 tier and city), each a new version; 2,592 customers,
    # 2,754 rows
    assert customer_days == {
        "2026-11-27": (2500, 0, 0, 0, 0, 2500, 2500, 0),
        "2026-11-28": (17, 24, 0, 0, 0, 2541, 2517, 0),
        # 5 customers buy on 29 Nov before the CRM sends them: placeholders ...
        "2026-11-29": (7, 22, 0, 5, 0, 2575, 2529, 5),
        # ... filled in by the 30 Nov delta (their updated_at is 29 Nov)
        "2026-11-30": (14, 24, 0, 0, 5, 2613, 2543, 0),
        "2026-12-01": (13, 22, 0, 0, 0, 2648, 2556, 0),
        "2026-12-02": (10, 21, 0, 0, 0, 2679, 2566, 0),
        "2026-12-03": (16, 25, 0, 0, 0, 2720, 2582, 0),
        "2026-12-04": (10, 24, 0, 0, 0, 2754, 2592, 0),
    }
    assert customer_changes == {"tier": 98, "city+state": 63, "tier+city": 1}
    # "no sale points to an unknown customer": every one of the 142,190 sales with a customer finds one
    # version, and the placeholders kept their keys and are real customers now
    assert tuple(sale_customers) == (0, 0, 142190)
    assert set(placeholders) == set(completed)
    assert {c: (key, False) for c, (_, key) in placeholders.items()} == {
        c: (key, inferred) for c, (key, _, inferred) in completed.items()
    }
    assert {day for day, _ in placeholders.values()} == {"2026-11-29"}
    assert customer_differences == 0  # the current versions are silver's customers
    # the sales fact (Task 30): every silver line once, the history on Day 0, the daily lines after; the 4
    # corrections of 1 Dec update their lines in place (SO00074886/2, the 5th, was rejected: its line stays)
    assert fact_days == {
        "2026-11-27": (165264, 0, 165264),
        "2026-11-28": (282, 0, 165546),
        "2026-11-29": (243, 0, 165789),
        "2026-11-30": (148, 0, 165937),
        "2026-12-01": (184, 4, 166121),
        "2026-12-02": (178, 0, 166299),
        "2026-12-03": (237, 0, 166536),
        "2026-12-04": (329, 0, 166865),
    }
    # "Total net sales in the warehouse equal the cleaned data to the cent"
    assert tuple(fact_vs_silver) == (166865, 166865, Decimal("4980576.86"), Decimal("4980576.86"), 0)
    assert tuple(fact_checks) == (
        24675,  # walk-in lines (on the walk-in member, Task 32)
        142190,
        0,
        Decimal("5031655.88"),
        Decimal("51079.02"),
        Decimal("3297361.20"),
        Decimal("1683215.66"),
    )
    assert corrected == {
        ("SO00074885", 1): (5, Decimal("575.20")),
        ("SO00074886", 1): (3, Decimal("4.73")),
        ("SO00074887", 1): (5, Decimal("31.50")),
        ("SO00074887", 2): (3, Decimal("12.99")),
    }
    # walk-in sales are kept and reported as walk-in (4.5): one member, made by the first run; every walk-in
    # sale and return points at it; no sale points to an unknown customer once all days are loaded (4.4)
    assert [tuple(m) for m in walk_in_member] == [
        ("WALK-IN", "Walk-in", "customer", "Walk-in", date(1900, 1, 1), date(9999, 12, 31), run_ids[0])
    ]
    assert tuple(walk_in) == (
        24675,
        24675,
        Decimal("724108.79"),
        Decimal("724108.79"),
        Decimal("0.1454"),
        479,
        0,
    )
    assert by_tier == {
        "Bronze": (77074, Decimal("2311692.05")),
        "Silver": (40580, Decimal("1215022.71")),
        "Gold": (18403, Decimal("549433.69")),
        "Platinum": (6133, Decimal("180319.62")),
        "Walk-in": (24675, Decimal("724108.79")),
    }
    # "Each daily run processes only new and changed data" (4.6): after Day 0 every gold load reads only the
    # rows of its own day; 30 Nov read 148 sale lines (4 of them corrected on 1 Dec, which reads 184 new + 4)
    assert watermark_days == {
        "2026-11-27": (140825, 165264, 2761, True),
        "2026-11-28": (244, 282, 75, True),
        "2026-11-29": (202, 243, 78, True),
        "2026-11-30": (127, 148, 75, True),
        "2026-12-01": (165, 188, 72, True),
        "2026-12-02": (149, 178, 73, True),
        "2026-12-03": (196, 237, 73, True),
        "2026-12-04": (285, 329, 70, True),
    }
    # "Total net sales in the warehouse equal the cleaned data to the cent" (4.7): every check equal after
    # every day, and per order month over the three years
    assert gold_checks_failed == dict.fromkeys(watermark_days, 0)
    assert gold_reconciled == {
        "sales_lines": (Decimal("166865"), Decimal("166865")),
        "sales_quantity": (Decimal("286295"), Decimal("286295")),
        "sales_net_sales": (Decimal("4980576.86"), Decimal("4980576.86")),
        "sales_walk_in_net_sales": (Decimal("724108.79"), Decimal("724108.79")),
        "sales_lines_not_matching": (Decimal("0"), Decimal("0")),
        "returns_lines": (Decimal("3277"), Decimal("3277")),
        "returns_quantity": (Decimal("4411"), Decimal("4411")),
        "returns_returned_value": (Decimal("73810.68"), Decimal("73810.68")),
        "returns_lines_not_matching": (Decimal("0"), Decimal("0")),
    }
    assert tuple(months) == (38, 0, 202311, 202612)  # Nov 2023 to Dec 2026, none unbalanced
    # the returns fact (Task 31): every silver return line once; no return or its sale line was corrected
    assert return_days == {
        "2026-11-27": (2761, 0, 2761),
        "2026-11-28": (75, 0, 2836),
        "2026-11-29": (78, 0, 2914),
        "2026-11-30": (75, 0, 2989),
        "2026-12-01": (72, 0, 3061),
        "2026-12-02": (73, 0, 3134),
        "2026-12-03": (73, 0, 3207),
        "2026-12-04": (70, 0, 3277),
    }
    assert tuple(returns_vs_silver) == (3277, 3277, 4411, 4411, 0, Decimal("73810.68"), Decimal("73810.68"))
    assert tuple(return_checks) == (0, 479, 2485, 0, 0)
    assert tuple(half_up) == (1, 2, Decimal("38.21"), Decimal("19.11"), "Not as described", 20261115)
    assert len(late_returns) == 3  # returns whose sale line arrived after them, loaded once it did
