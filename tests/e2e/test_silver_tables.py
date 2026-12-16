"""Silver tables against the real test database (Task 16, ADR 0009).

Run locally: pytest -m e2e tests/e2e/test_silver_tables.py

Needs TEST_SQL_DATABASE (RetailDW_Test) built with scripts/build_database.ps1. Every test works inside one
transaction (its own etl_run and file_log row included) that is rolled back at the end, so nothing is left.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from brightmart.config import load_settings
from brightmart.contracts import bronze_column, load_contracts

pytestmark = pytest.mark.e2e

CONTRACTS = load_contracts()
SILVER_KEYS = {
    "store": ("store_master", "stores"),
    "category": ("erp_products", "Categories"),
    "product": ("erp_products", "Products"),
    "customer": ("crm_customers", "customers"),
    "sales_line": ("pos_sales", "sales"),
    "return_line": ("returns", "returns"),
}


@pytest.fixture
def db(env):
    """(cursor, lineage values) inside a transaction that is always rolled back."""
    from brightmart.db import connect

    settings = load_settings()
    conn = connect(settings, settings.test_sql_database)
    cur = conn.cursor()
    try:
        run_id = cur.execute(
            "INSERT audit.etl_run (as_of_date, trigger_type, status) OUTPUT inserted.run_id "
            "VALUES ('2026-11-28', 'TEST', 'RUNNING')"
        ).fetchone()[0]
        file_id = cur.execute(
            "INSERT audit.file_log (run_id, source_name, file_name, relative_path, landing_date, file_hash, "
            "file_size_bytes, status) OUTPUT inserted.file_id "
            "VALUES (?, 'pos_sales', 'sales_20261128.csv', 'x', '2026-11-28', REPLICATE('0', 64), 1, "
            "'LOADED')",
            run_id,
        ).fetchone()[0]
        yield cur, {"landing_date": "2026-11-28", "file_id": file_id, "source_row_num": 1, "run_id": run_id}
    finally:
        conn.rollback()  # never leave a transaction open: it would block the next test
        conn.close()


def _insert(cur, table: str, lineage: dict, **values):
    row = {**values, **lineage}
    cur.execute(
        f"INSERT silver.{table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", *row.values()
    )


def _sale(**overrides) -> dict:
    sale = dict(
        order_id="SO00000001",
        line_number=1,
        order_date="2026-11-28",
        store_code="STR001",
        customer_id="C000001",
        product_sku="SKU-10001",
        quantity=1,
        unit_price=Decimal("1.00"),
        discount_pct=Decimal("0"),
        payment_method="Card",
    )
    return {**sale, **overrides}


def _scalar(cur, sql, *params):
    return cur.execute(sql, *params).fetchone()[0]


def test_built_primary_keys_are_the_contract_business_keys(db):
    cur, _ = db
    for table, (source, contract_table) in SILVER_KEYS.items():
        built = [
            r[0]
            for r in cur.execute(
                "SELECT c.name FROM sys.indexes i "
                "JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id "
                "JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id "
                "WHERE i.object_id = OBJECT_ID(?) AND i.is_primary_key = 1 ORDER BY ic.key_ordinal",
                f"silver.{table}",
            ).fetchall()
        ]
        assert built == [bronze_column(c) for c in CONTRACTS[source].business_key[contract_table]], table


@pytest.mark.parametrize(
    "quantity, unit_price, discount_pct, expected",
    [
        (1, "0.25", "0.5", "0.13"),  # 0.125: half away from zero, not to even (0.12)
        (1, "0.10", "0.05", "0.10"),  # 0.095 -> 0.10
        (3, "19.99", "0.05", "56.97"),  # 56.9715
        (2, "2.50", "0", "5.00"),
        (5, "3.31", "0.15", "14.07"),  # 14.0675
    ],
)
def test_net_sales_is_rounded_per_line_half_away_from_zero(db, quantity, unit_price, discount_pct, expected):
    cur, lineage = db
    _insert(
        cur,
        "sales_line",
        lineage,
        **_sale(quantity=quantity, unit_price=Decimal(unit_price), discount_pct=Decimal(discount_pct)),
    )
    assert _scalar(cur, "SELECT net_sales FROM silver.sales_line WHERE order_id = 'SO00000001'") == Decimal(
        expected
    )


def test_a_business_key_can_be_stored_only_once(db):
    import pyodbc

    cur, lineage = db
    _insert(cur, "sales_line", lineage, **_sale())
    with pytest.raises(pyodbc.IntegrityError, match="PK_silver_sales_line"):
        _insert(cur, "sales_line", {**lineage, "source_row_num": 2}, **_sale(quantity=2))


def test_walk_in_sale_and_customer_without_city_are_kept(db):
    cur, lineage = db
    _insert(cur, "sales_line", lineage, **_sale(customer_id=None))
    _insert(
        cur,
        "customer",
        lineage,
        customer_id="C000001",
        first_name="Ann",
        last_name="Lee",
        loyalty_tier="Gold",
        updated_at_source="2026-11-28T16:07:55",
        city=None,
    )
    assert _scalar(cur, "SELECT COUNT(*) FROM silver.sales_line WHERE customer_id IS NULL") >= 1
    assert _scalar(cur, "SELECT COUNT(*) FROM silver.customer WHERE customer_id = 'C000001'") == 1


@pytest.mark.parametrize(
    "table, values, constraint",
    [
        ("sales_line", _sale(payment_method="CARD"), "CK_silver_sales_line_payment"),
        ("sales_line", _sale(payment_method=" Card"), "CK_silver_sales_line_payment"),
        ("sales_line", _sale(store_code="str012"), "CK_silver_sales_line_store_code"),
        ("sales_line", _sale(store_code=" STR004 "), "CK_silver_sales_line_store_code"),
        ("sales_line", _sale(product_sku="Sku-10001"), "CK_silver_sales_line_product_sku"),
        ("sales_line", _sale(customer_id=""), "CK_silver_sales_line_customer_id"),
        ("sales_line", _sale(quantity=-1), "CK_silver_sales_line_quantity"),
        ("sales_line", _sale(quantity=0), "CK_silver_sales_line_quantity"),
        ("sales_line", _sale(discount_pct=Decimal("1.5")), "CK_silver_sales_line_discount"),
        (
            "store",
            dict(
                store_code="STR001",
                store_name="X",
                city="Y",
                state="ny",
                region="East",
                open_date="2020-01-01",
            ),
            "CK_silver_store_state",
        ),
        (
            "store",
            dict(
                store_code="STR001",
                store_name="X",
                city="Y",
                state="NY",
                region=" East ",
                open_date="2020-01-01",
            ),
            "CK_silver_store_region",
        ),
        (
            "product",
            dict(sku="SKU-1 ", product_name="X", category_code="BEV", unit_cost=1, list_price=1, is_active=1),
            "CK_silver_product_sku",
        ),
        (
            "customer",
            dict(
                customer_id="C1",
                first_name="A",
                last_name="B",
                loyalty_tier="BRONZE",
                updated_at_source="2026-11-28",
            ),
            "CK_silver_customer_tier",
        ),
        (
            "return_line",
            dict(
                return_id="RT1",
                order_id="SO1",
                line_number=1,
                return_date="2026-11-28",
                quantity=1,
                reason="damaged",
            ),
            "CK_silver_return_line_reason",
        ),
    ],
)
def test_non_standard_values_are_refused(db, table, values, constraint):
    """Messy values from Docs/data_profile.md: silver only holds the cleaned form (Task 17 cleans)."""
    import pyodbc

    cur, lineage = db
    with pytest.raises(pyodbc.IntegrityError, match=constraint):
        _insert(cur, table, lineage, **values)


def test_row_hash_changes_with_the_data_not_with_the_lineage(db):
    cur, lineage = db
    _insert(cur, "sales_line", lineage, **_sale())
    _insert(cur, "sales_line", lineage, **_sale(line_number=2))  # same data, other key
    _insert(cur, "sales_line", lineage, **_sale(line_number=3, quantity=2))  # a correction
    hashes = [
        r[0]
        for r in cur.execute(
            "SELECT row_hash FROM silver.sales_line WHERE order_id = 'SO00000001' ORDER BY line_number"
        ).fetchall()
    ]
    assert hashes[0] == hashes[1]
    assert hashes[0] != hashes[2]

    before = _scalar(
        cur, "SELECT row_hash FROM silver.sales_line WHERE order_id = 'SO00000001' AND line_number = 1"
    )
    cur.execute(
        "UPDATE silver.sales_line SET landing_date = '2026-11-29', source_row_num = 9 "
        "WHERE order_id = 'SO00000001' AND line_number = 1"
    )
    after = _scalar(
        cur, "SELECT row_hash FROM silver.sales_line WHERE order_id = 'SO00000001' AND line_number = 1"
    )
    assert before == after


def test_null_and_text_do_not_share_a_row_hash(db):
    """CONCAT_WS skips NULLs; ISNULL(..., '~') keeps a NULL customer apart from a shifted value."""
    cur, lineage = db
    _insert(cur, "sales_line", lineage, **_sale(customer_id=None))
    _insert(cur, "sales_line", lineage, **_sale(line_number=2, customer_id="C000001"))
    rows = cur.execute(
        "SELECT DISTINCT row_hash FROM silver.sales_line WHERE order_id = 'SO00000001'"
    ).fetchall()
    assert len(rows) == 2
