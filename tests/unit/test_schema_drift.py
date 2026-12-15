"""Schema drift (Task 9): an extra column loads (into bronze extra_columns) and the change is logged."""

from __future__ import annotations

import json
import logging
from datetime import date

import pandas as pd
import pytest

from brightmart.contracts import expected_columns, load_contracts
from brightmart.ingest.bronze_loader import shape_for_bronze
from brightmart.ingest.validate import validate_file
from brightmart.paths import LandedFile
from tests.conftest import drop_file
from tests.unit.test_bronze_tables import TABLES

CONTRACTS = load_contracts()
SALES_HEADER = ",".join(CONTRACTS["pos_sales"].required_columns["sales"])


def _validated(data_root, source, name, content):
    path = drop_file(data_root, source, "20261128", name, content)
    return validate_file(LandedFile(source, date(2026, 11, 28), path), CONTRACTS[source])


def test_extra_columns_load_into_extra_columns_as_json(data_root):
    check = _validated(
        data_root,
        "pos_sales",
        "sales_20261128.csv",
        SALES_HEADER + ",Channel,store region\n"
        "O1,1,2026-11-28,S1,C1,P1,1,9.99,0,card,web,West\n"
        "O1,2,2026-11-28,S1,C1,P2,2,1.50,0,card,,\n",
    )
    shaped = shape_for_bronze(check.tables["sales"], CONTRACTS["pos_sales"], "sales")

    assert list(shaped["source_row_num"]) == [1, 2]
    assert shaped.loc[0, "order_id"] == "O1" and shaped.loc[1, "unit_price"] == "1.50"
    # names as delivered (not snake_case), values exactly as sent, empty strings kept
    assert json.loads(shaped.loc[0, "extra_columns"]) == {"Channel": "web", "store region": "West"}
    assert json.loads(shaped.loc[1, "extra_columns"]) == {"Channel": "", "store region": ""}


def test_no_drift_means_extra_columns_is_null(data_root):
    check = _validated(
        data_root, "pos_sales", "sales_20261128.csv", SALES_HEADER + "\nO1,1,d,S,C,P,1,1,0,card\n"
    )
    shaped = shape_for_bronze(check.tables["sales"], CONTRACTS["pos_sales"], "sales")
    assert shaped["extra_columns"].isna().all()
    assert check.drift_json is None and check.drift_summary is None


def test_nested_crm_drift_keeps_its_json(data_root):
    customer = {
        "customer_id": "C1",
        "name": {"first": "Ana", "last": "Silva"},
        "contact": {"email": "a@x.com", "phone": "1"},
        "address": {"city": "Austin", "state": "TX", "zip": "73301"},
        "loyalty_tier": "Gold",
        "updated_at": "2026-11-28T09:00:00",
        "tags": ["vip"],
    }
    content = json.dumps(
        {"extract_type": "DELTA", "extract_date": "2026-11-28", "record_count": 1, "customers": [customer]}
    )
    check = _validated(data_root, "crm_customers", "customers_20261128.json", content)
    shaped = shape_for_bronze(check.tables["customers"], CONTRACTS["crm_customers"], "customers")
    assert shaped.loc[0, "address_city"] == "Austin"
    assert json.loads(shaped.loc[0, "extra_columns"]) == {"address.zip": "73301", "tags": '["vip"]'}
    assert json.loads(check.drift_json) == {"customers": ["address.zip", "tags"]}


def test_drift_is_logged_as_a_warning(data_root, caplog):
    with caplog.at_level(logging.WARNING, logger="brightmart.ingest.validate"):
        _validated(
            data_root,
            "pos_sales",
            "sales_20261128.csv",
            SALES_HEADER + ",channel\nO1,1,d,S,C,P,1,1,0,card,web\n",
        )
    assert "Schema drift in pos_sales/sales_20261128.csv: sales: channel" in caplog.text


def test_drift_json_is_what_audit_file_log_stores(data_root):
    check = _validated(data_root, "pos_sales", "sales_20261128.csv", SALES_HEADER + ",channel,promo\n")
    assert check.drift_json == '{"sales":["channel","promo"]}'


@pytest.mark.parametrize(
    "source, table",
    [(c.source, t) for c in CONTRACTS.values() for t in c.required_columns],
)
def test_shaped_columns_are_the_bronze_table_columns(source, table):
    """What shape_for_bronze produces fits its bronze table: only run_id, file_id, loaded_at are added."""
    contract = CONTRACTS[source]
    empty = pd.DataFrame(columns=expected_columns(contract, table), dtype=object)
    shaped = shape_for_bronze(empty, contract, table)
    bronze = list(TABLES[contract.bronze_tables[table].lower()])
    assert ["run_id", "file_id", *shaped.columns, "loaded_at"] == bronze


def test_shaping_a_table_without_its_contract_columns_is_refused():
    with pytest.raises(ValueError, match="validate the file first"):
        shape_for_bronze(pd.DataFrame({"order_id": ["O1"]}), CONTRACTS["pos_sales"], "sales")
