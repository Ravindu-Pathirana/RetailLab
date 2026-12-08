import pytest

from brightmart.contracts import load_contracts
from brightmart.ingest.validate import check_columns


@pytest.fixture(scope="module")
def contracts():
    return load_contracts()


def test_all_five_sources_have_a_contract(contracts):
    assert set(contracts) == {"store_master", "erp_products", "crm_customers", "pos_sales", "returns"}


@pytest.mark.parametrize(
    ("source", "name", "expected"),
    [
        ("pos_sales", "sales_20261128.csv", True),
        ("pos_sales", "sales_history_20231129_20261127.csv", True),
        ("pos_sales", "sales_2026-11-28.csv", False),
        ("returns", "returns_history_20261127.json", True),
        ("returns", "returns_20261128.csv", False),
        ("erp_products", "products_20261127.xlsx", True),
        ("crm_customers", "customers_20261127.json", True),
        ("store_master", "stores_20261130.csv", True),
        ("store_master", "Stores_20261130.csv", False),
    ],
)
def test_file_name_patterns(contracts, source, name, expected):
    assert contracts[source].matches(name) is expected


def test_missing_required_column_rejects(contracts):
    found = {"returns": ["return_id", "order_id", "line_number", "return_date", "quantity"]}
    check = check_columns(found, contracts["returns"])
    assert not check.ok
    assert "missing required columns" in check.reason


def test_extra_column_is_allowed_and_reported(contracts):
    cols = contracts["returns"].required_columns["returns"] + ["channel"]
    check = check_columns({"returns": cols}, contracts["returns"])
    assert check.ok
    assert check.extra_columns == {"returns": ["channel"]}
