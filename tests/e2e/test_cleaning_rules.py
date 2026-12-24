"""Cleaning rules against the real test database (Task 17, requirement 3.1, ADR 0010).

"str001, ' STR001 ', ca, gold, CARD; Is Active as Y / Yes / TRUE / 1 / N / No -> values standardized";
"$12.50 price -> currency parsed" (brief, data-quality problems). Cases come from Docs/data_profile.md.

Run locally: pytest -m e2e tests/e2e/test_cleaning_rules.py
The last test replays the whole real dataset into RetailDW_Test (about 15 s) and checks that every real
spelling is cleaned; it is skipped when there is no dataset under DATA_ROOT.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from brightmart import pipeline
from brightmart.config import load_settings
from tests.e2e.conftest import copy_dataset, needs_dataset

pytestmark = pytest.mark.e2e


@pytest.fixture
def cur(env):
    """A cursor on the test database inside a transaction that is always rolled back."""
    from brightmart.db import connect

    settings = load_settings()
    conn = connect(settings, settings.test_sql_database)
    try:
        yield conn.cursor()
    finally:
        conn.rollback()  # never leave a transaction open: it would block the next test
        conn.close()


def _one(cur, sql, *params):
    return cur.execute(sql, *params).fetchone()[0]


@pytest.mark.parametrize(
    "raw, expected",
    [
        (" STR004 ", "STR004"),
        ("str012", "STR012"),
        ("Str010", "STR010"),
        ("sku-10001", "SKU-10001"),
        (" Sku-10001 ", "SKU-10001"),
        ("ca", "CA"),
        (" MN ", "MN"),
        ("\tC000001\r\n", "C000001"),
        (" STR001 ", "STR001"),  # non-breaking spaces
        ("", None),
        ("   ", None),
        (None, None),
    ],
)
def test_codes_are_trimmed_and_upper_case(cur, raw, expected):
    assert _one(cur, "SELECT value FROM silver.fn_clean_code(?)", raw) == expected


@pytest.mark.parametrize(
    "raw, expected",
    [
        (" Kiwa Cola 2-Pack ", "Kiwa Cola 2-Pack"),  # text keeps its case, only the ends are trimmed
        ("New  York", "New  York"),  # inside spaces are data, not padding
        ("", None),
        (None, None),
    ],
)
def test_text_is_trimmed_only(cur, raw, expected):
    assert _one(cur, "SELECT value FROM silver.fn_clean_text(?)", raw) == expected


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("3.31", Decimal("3.31")),
        ("$3.31", Decimal("3.31")),
        ("$12.50", Decimal("12.50")),
        (" $ 12.50 ", Decimal("12.50")),
        ("12", Decimal("12.00")),
        ("-1.00", Decimal("-1.00")),  # parsed; a negative price is rejected by Task 19, not here
        ("1.234", None),  # no silent rounding of an amount
        ("12.50$", None),
        ("$$1", None),
        ("abc", None),
        ("1,50", None),
        ("", None),
        (None, None),
    ],
)
def test_amounts_drop_the_dollar_sign(cur, raw, expected):
    assert _one(cur, "SELECT value FROM silver.fn_clean_amount(?)", raw) == expected


@pytest.mark.parametrize(
    "domain, raw, expected",
    [
        ("PAYMENT_METHOD", "card", "Card"),
        ("PAYMENT_METHOD", "CARD", "Card"),
        ("PAYMENT_METHOD", " Card ", "Card"),
        ("PAYMENT_METHOD", "mobile wallet", "Mobile Wallet"),
        ("PAYMENT_METHOD", "GIFT CARD", "Gift Card"),
        ("PAYMENT_METHOD", "Bitcoin", None),  # unknown: not guessed, rejected later
        ("LOYALTY_TIER", "gold", "Gold"),
        ("LOYALTY_TIER", " Bronze ", "Bronze"),
        ("LOYALTY_TIER", "PLATINUM", "Platinum"),
        ("REGION", " East ", "East"),
        ("RETURN_REASON", "DAMAGED", "Damaged"),
        ("RETURN_REASON", "Wrong Item", "Wrong item"),
        ("RETURN_REASON", " Changed mind ", "Changed mind"),
        ("IS_ACTIVE", "Y", "1"),
        ("IS_ACTIVE", "y", "1"),
        ("IS_ACTIVE", "Yes", "1"),
        ("IS_ACTIVE", "TRUE", "1"),
        ("IS_ACTIVE", "1", "1"),
        ("IS_ACTIVE", "N", "0"),
        ("IS_ACTIVE", "No", "0"),
        ("IS_ACTIVE", "0", "0"),
        ("IS_ACTIVE", "maybe", None),
    ],
)
def test_coded_values_have_one_standard_spelling(cur, domain, raw, expected):
    found = cur.execute(
        "SELECT standard_value FROM silver.standard_value "
        "WHERE domain = ? AND source_value = (SELECT value FROM silver.fn_clean_code(?))",
        domain,
        raw,
    ).fetchone()
    assert (found[0] if found else None) == expected


def test_clean_view_keeps_every_bronze_row_with_its_lineage(cur):
    run_id = _one(
        cur,
        "INSERT audit.etl_run (as_of_date, trigger_type, status) OUTPUT inserted.run_id "
        "VALUES ('2026-11-28', 'TEST', 'RUNNING')",
    )
    file_id = _one(
        cur,
        "INSERT audit.file_log (run_id, source_name, file_name, relative_path, landing_date, file_hash, "
        "file_size_bytes, status) OUTPUT inserted.file_id "
        "VALUES (?, 'pos_sales', 's.csv', 'x', '2026-11-28', REPLICATE('0', 64), 1, 'LOADED')",
        run_id,
    )
    rows = [  # order_id, line, date, store, customer, sku, qty, price, discount, payment
        ("so1", "1", " 28/11/2026 ", " str004 ", "", "sku-10001", "2", "$3.31", "", " CARD "),
        ("SO2", "x", "N/A", "STR001", "C000001", "SKU-1", "-1", "", "0.05", "Bitcoin"),
    ]
    for i, row in enumerate(rows, start=1):
        cur.execute(
            "INSERT bronze.pos_sales (run_id, file_id, source_row_num, order_id, line_number, order_date, "
            "store_code, customer_id, product_sku, quantity, unit_price, discount_pct, payment_method) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            run_id,
            file_id,
            i,
            *row,
        )
    clean = cur.execute(
        "SELECT source_row_num, landing_date, order_id, line_number, order_date, store_code, "
        "customer_id, product_sku, quantity, unit_price, discount_pct, payment_method "
        "FROM silver.v_clean_pos_sales WHERE file_id = ? ORDER BY source_row_num",
        file_id,
    ).fetchall()

    assert [tuple(r)[2:] for r in clean] == [
        ("SO1", 1, date(2026, 11, 28), "STR004", None, "SKU-10001", 2, Decimal("3.31"), Decimal("0"), "Card"),
        ("SO2", None, None, "STR001", "C000001", "SKU-1", -1, None, Decimal("0.05"), None),
    ]
    assert [r[0] for r in clean] == [1, 2]  # same row numbers as bronze: one clean row per bronze row
    assert str(clean[0][1]) == "2026-11-28"  # landing_date from audit.file_log


@needs_dataset
def test_every_real_spelling_is_cleaned(test_db, env):
    """The whole real dataset: 16 spellings of 4 payment methods become 4, and so on; nothing unmapped."""
    conn, run_ids = test_db
    copy_dataset(env)
    code, days = pipeline.run_all(load_settings(), trigger="TEST", bronze_only=True)
    run_ids += [d.run_id for d in days]
    assert code == 0
    cur = conn.cursor()
    runs = f"run_id IN ({', '.join(str(int(r)) for r in run_ids)})"

    def distinct(view, column):
        return {
            r[0] for r in cur.execute(f"SELECT DISTINCT {column} FROM silver.{view} WHERE {runs}").fetchall()
        }

    def unmapped(view, bronze, raw, clean):
        """Rows whose raw value is not empty but whose clean value is NULL."""
        return _one(
            cur,
            f"SELECT COUNT(*) FROM silver.{view} AS v JOIN bronze.{bronze} AS b "
            f"ON b.file_id = v.file_id AND b.source_row_num = v.source_row_num "
            f"CROSS APPLY silver.fn_clean_text(b.{raw}) AS r "
            f"WHERE v.{runs} AND r.value IS NOT NULL AND v.{clean} IS NULL",
        )

    assert distinct("v_clean_pos_sales", "payment_method") == {"Card", "Cash", "Mobile Wallet", "Gift Card"}
    assert distinct("v_clean_crm_customer", "loyalty_tier") == {"Bronze", "Silver", "Gold", "Platinum"}
    assert distinct("v_clean_store_master", "region") == {"North", "South", "East", "West"}
    assert distinct("v_clean_returns", "reason") - {None} == {
        "Damaged",
        "Expired",
        "Wrong item",
        "Changed mind",
        "Not as described",
    }
    assert distinct("v_clean_erp_product", "is_active") == {True, False}

    assert unmapped("v_clean_pos_sales", "pos_sales", "payment_method", "payment_method") == 0
    assert unmapped("v_clean_crm_customer", "crm_customer", "loyalty_tier", "loyalty_tier") == 0
    assert unmapped("v_clean_store_master", "store_master", "region", "region") == 0
    assert unmapped("v_clean_returns", "returns", "reason", "reason") == 0
    assert unmapped("v_clean_erp_product", "erp_product", "is_active", "is_active") == 0
    assert unmapped("v_clean_erp_product", "erp_product", "list_price", "list_price") == 0
    assert unmapped("v_clean_erp_product", "erp_product", "unit_cost", "unit_cost") == 0
    assert unmapped("v_clean_pos_sales", "pos_sales", "unit_price", "unit_price") == 0  # ~5,000 '$' prices
    assert unmapped("v_clean_pos_sales", "pos_sales", "discount_pct", "discount_pct") == 0

    # codes: one spelling per store (' STR004 ', 'str012', 'Str010' ...), states upper case, e-mail lower case
    stores = distinct("v_clean_pos_sales", "store_code")
    assert {f"STR{n:03}" for n in range(1, 14)} <= stores
    assert all(s == s.strip().upper() for s in stores)
    assert all(s == s.upper() for s in distinct("v_clean_crm_customer", "state") if s)
    assert (
        _one(
            cur,
            f"SELECT COUNT(*) FROM silver.v_clean_crm_customer WHERE {runs} "
            "AND email COLLATE Latin1_General_100_BIN2 <> LOWER(email)",
        )
        == 0
    )
    # an empty discount means no discount
    assert (
        _one(cur, f"SELECT COUNT(*) FROM silver.v_clean_pos_sales WHERE {runs} AND discount_pct IS NULL") == 0
    )
