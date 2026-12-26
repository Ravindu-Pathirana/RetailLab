"""Readers (Task 7): every format read as text, exactly as delivered; unreadable files raise.

Small files are written to a temp folder, so this runs in CI without the real dataset. The messy
values come from Docs/data_profile.md.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from openpyxl import Workbook

from brightmart.contracts import load_contracts
from brightmart.ingest.readers import UnreadableFileError, read_raw
from brightmart.ingest.validate import check_columns

CONTRACTS = load_contracts()
SALES_HEADER = ",".join(CONTRACTS["pos_sales"].required_columns["sales"])


def _write(tmp_path: Path, name: str, content: str | bytes) -> Path:
    path = tmp_path / name
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8", newline="")
    return path


def _only_text(df) -> bool:
    return all(v is None or isinstance(v, str) for v in df.to_numpy().ravel())


def _check(tables, source):
    return check_columns({name: list(df.columns) for name, df in tables.items()}, CONTRACTS[source])


# --- CSV -------------------------------------------------------------------------------------


def test_csv_keeps_values_exactly_as_sent(tmp_path):
    path = _write(
        tmp_path,
        "sales_20261128.csv",
        SALES_HEADER + "\n"
        "ORD0000001,1,03/11/2026, str-001 ,,SKU-00001,-2,$12.50,10,card\n"
        "ORD0000002,1,N/A,STR-002,C000007,SKU-00002,,007,NULL,Cash\n",
    )
    df = read_raw(path, CONTRACTS["pos_sales"])["sales"]
    assert len(df) == 2 and _only_text(df)
    first, second = df.iloc[0], df.iloc[1]
    assert first["order_date"] == "03/11/2026"  # not parsed: silver decides it is 3 Nov
    assert first["store_code"] == " str-001 "  # not trimmed or upper-cased
    assert first["customer_id"] == ""  # walk-in stays an empty string
    assert first["unit_price"] == "$12.50" and first["quantity"] == "-2"
    assert second["order_date"] == "N/A" and second["discount_pct"] == "NULL"  # not turned into missing
    assert second["unit_price"] == "007"  # leading zeros kept
    assert _check({"sales": df}, "pos_sales").ok


def test_csv_repeated_values_share_one_string_and_keep_their_value(tmp_path):
    # Task 44: the 0.5M-line history file is read with one str per distinct value (memory); same values
    path = _write(
        tmp_path,
        "sales_20261128.csv",
        SALES_HEADER + "\n"
        "ORD1,1,2026-11-28,STR-001,,SKU-1,1,2.00,0,Card\n"
        "ORD2,1,2026-11-28,STR-001,,SKU-1,1,2.00,0,Card\n"
        "ORD3,2,2026-11-28, STR-001,,SKU-1,1,2.00,0,card\n",
    )
    df = read_raw(path, CONTRACTS["pos_sales"])["sales"]
    assert df.iloc[0]["store_code"] is df.iloc[1]["store_code"]  # shared
    assert df.iloc[2]["store_code"] == " STR-001" and df.iloc[2]["payment_method"] == "card"  # not merged
    assert list(df["order_id"]) == ["ORD1", "ORD2", "ORD3"]


def test_csv_byte_order_mark_is_not_part_of_the_first_column(tmp_path):
    path = _write(tmp_path, "stores_20261127.csv", "﻿store_code,store_name,city,state,region,open_date\n")
    df = read_raw(path, CONTRACTS["store_master"])["stores"]
    assert list(df.columns)[0] == "store_code" and len(df) == 0


def test_csv_extra_column_is_read_and_reported_as_drift(tmp_path):
    path = _write(
        tmp_path, "sales_20261128.csv", SALES_HEADER + ",channel\nO1,1,2026-11-28,S,C,P,1,1,0,card,web\n"
    )
    tables = read_raw(path, CONTRACTS["pos_sales"])
    assert tables["sales"].iloc[0]["channel"] == "web"
    assert _check(tables, "pos_sales").extra_columns == {"sales": ["channel"]}


@pytest.mark.parametrize(
    "content, reason",
    [
        (b"", "File is empty"),
        (b"\n", "No header row"),
        (SALES_HEADER.encode() + b"\nO1,1,2026-11-28,S,C,P,1,1,0,card,EXTRA\n", "line 2 has 11 fields"),
        (SALES_HEADER.encode() + b"\nO1,1,2026-11-28,S,C,P,1,1,0\n", "line 2 has 9 fields"),
        (SALES_HEADER.encode() + b'\nO1,1,"2026-11-28,S,C,P,1,1,0,card\n', "Malformed CSV"),
        (SALES_HEADER.encode() + b"\nO1,1,2026-11-28,S\xe9,C,P,1,1,0,card\n", "Not valid utf-8"),
        (b"order_id,order_id\n1,2\n", "Duplicate column names"),
    ],
    ids=[
        "empty",
        "blank",
        "too-many-fields",
        "too-few-fields",
        "unclosed-quote",
        "not-utf8",
        "duplicate-header",
    ],
)
def test_unreadable_csv_raises_with_a_reason(tmp_path, content, reason):
    path = _write(tmp_path, "sales_20261128.csv", content)
    with pytest.raises(UnreadableFileError, match=reason):
        read_raw(path, CONTRACTS["pos_sales"])


# --- XLSX ------------------------------------------------------------------------------------


def _products_workbook(tmp_path: Path) -> Path:
    wb = Workbook()
    products = wb.active
    products.title = "Products"
    products.append(["SKU", "Product Name", "Category Code", "Unit Cost", "List Price", "Is Active"])
    products.append(["SKU-10001", "Kiwa Cola 2-Pack", "bev ", "$1.71", "2.71", "Yes"])
    products.append(["SKU-10002", "Northfield Cola", "BEV", 3, 5.5, "TRUE"])  # numbers typed in Excel
    products.append([None] * 6)  # an empty row inside the used range
    products["H10"] = None  # stretch the used range with an empty cell
    products["H10"].number_format = "0.00"
    categories = wb.create_sheet("Categories")
    categories.append(["Category Code", "Category Name", "Department"])
    categories.append(["BEV", "Beverages", "Grocery"])
    path = tmp_path / "products_20261127.xlsx"
    wb.save(path)
    return path


def test_xlsx_reads_both_sheets_as_text(tmp_path):
    tables = read_raw(_products_workbook(tmp_path), CONTRACTS["erp_products"])
    products, categories = tables["Products"], tables["Categories"]
    assert len(products) == 2 and len(categories) == 1  # the empty row is not data
    assert _only_text(products) and _only_text(categories)
    assert products.iloc[0]["Category Code"] == "bev " and products.iloc[0]["Unit Cost"] == "$1.71"
    assert products.iloc[1]["Unit Cost"] == "3" and products.iloc[1]["List Price"] == "5.5"
    check = _check(tables, "erp_products")
    assert check.ok and check.extra_columns == {}


def test_xlsx_missing_sheet_is_a_contract_failure_not_a_crash(tmp_path):
    wb = Workbook()
    wb.active.title = "Products"
    wb.active.append(["SKU", "Product Name", "Category Code", "Unit Cost", "List Price", "Is Active"])
    wb.save(tmp_path / "products_20261127.xlsx")
    tables = read_raw(tmp_path / "products_20261127.xlsx", CONTRACTS["erp_products"])
    check = _check(tables, "erp_products")
    assert not check.ok and "Categories" in check.reason


def test_corrupt_xlsx_raises(tmp_path):
    path = _write(tmp_path, "products_20261127.xlsx", b"this is not a zip file")
    with pytest.raises(UnreadableFileError, match="Not a readable .xlsx"):
        read_raw(path, CONTRACTS["erp_products"])


# --- JSON object (CRM) -----------------------------------------------------------------------


def _customer(**overrides):
    record = {
        "customer_id": "C000001",
        "name": {"first": "Danielle", "last": "Johnson"},
        "contact": {"email": "danielle@example.com", "phone": "(332) 181-9600"},
        "address": {"city": "Seattle", "state": "WA"},
        "loyalty_tier": "platinum ",
        "updated_at": "2024-05-26T14:33:41",
    }
    record.update(overrides)
    return record


def _crm_file(tmp_path: Path, customers, **header) -> Path:
    data = {"extract_type": "DELTA", "extract_date": "2026-11-28", "record_count": len(customers)}
    data.update(header)
    data["customers"] = customers
    return _write(tmp_path, "customers_20261128.json", json.dumps(data))


def test_crm_header_and_flattened_customers(tmp_path):
    path = _crm_file(
        tmp_path,
        [
            _customer(),
            _customer(customer_id="C000002", address={"city": None, "state": "WI"}, contact={"email": ""}),
        ],
    )
    tables = read_raw(path, CONTRACTS["crm_customers"])
    header, customers = tables["header"], tables["customers"]
    assert header.to_dict("records") == [
        {"extract_type": "DELTA", "extract_date": "2026-11-28", "record_count": "2"}
    ]
    assert list(customers.columns)[:7] == [
        "customer_id",
        "name.first",
        "name.last",
        "contact.email",
        "contact.phone",
        "address.city",
        "address.state",
    ]
    first, second = customers.iloc[0], customers.iloc[1]
    assert first["name.first"] == "Danielle" and first["loyalty_tier"] == "platinum "
    assert second["address.city"] is None  # JSON null: missing city is a silver warning, not lost here
    assert second["contact.email"] == "" and second["contact.phone"] is None  # key missing -> None
    assert _only_text(header) and _only_text(customers)
    assert _check(tables, "crm_customers").ok


def test_crm_new_fields_are_drift_and_keep_their_json(tmp_path):
    path = _crm_file(
        tmp_path,
        [_customer(address={"city": "Austin", "state": "TX", "zip": "73301"}, tags=["vip", 2], points=15)],
    )
    tables = read_raw(path, CONTRACTS["crm_customers"])
    row = tables["customers"].iloc[0]
    assert row["address.zip"] == "73301" and row["tags"] == '["vip", 2]' and row["points"] == "15"
    check = _check(tables, "crm_customers")
    assert check.ok and check.extra_columns == {"customers": ["address.zip", "tags", "points"]}


def test_crm_empty_delta_still_has_the_contract_columns(tmp_path):
    tables = read_raw(_crm_file(tmp_path, []), CONTRACTS["crm_customers"])
    assert len(tables["customers"]) == 0 and _check(tables, "crm_customers").ok


def test_crm_without_customers_list_fails_the_column_check(tmp_path):
    header = {"extract_type": "DELTA", "extract_date": "2026-11-28", "record_count": 0}
    path = _write(tmp_path, "customers_20261128.json", json.dumps(header))
    check = _check(read_raw(path, CONTRACTS["crm_customers"]), "crm_customers")
    assert not check.ok and check.reason == "Missing table/sheet 'customers'"


@pytest.mark.parametrize(
    "content, reason",
    [
        ('{"extract_type": "FULL", "customers": [', "Malformed JSON"),
        ("[]", "Expected a JSON object"),
        ('{"customers": {"customer_id": "C1"}}', "Expected a JSON array in 'customers'"),
        ('{"customers": ["C1"]}', "Item 1 in 'customers' is not a JSON object"),
    ],
    ids=["truncated", "array-not-object", "customers-not-a-list", "customer-not-an-object"],
)
def test_unreadable_crm_raises_with_a_reason(tmp_path, content, reason):
    path = _write(tmp_path, "customers_20261128.json", content)
    with pytest.raises(UnreadableFileError, match=reason):
        read_raw(path, CONTRACTS["crm_customers"])


# --- JSON array (returns) --------------------------------------------------------------------


def test_returns_array_as_text(tmp_path):
    records = [
        {"return_id": "RET-0001", "order_id": "ORD0000001", "line_number": 1, "return_date": "20261128",
         "quantity": 1, "reason": "damaged"},
        {"return_id": "RET-0002", "order_id": "ORD0000002", "line_number": "2", "return_date": "yesterday",
         "quantity": 1.5, "reason": None, "refunded": True},
    ]  # fmt: skip
    path = _write(tmp_path, "returns_20261128.json", json.dumps(records))
    df = read_raw(path, CONTRACTS["returns"])["returns"]
    assert _only_text(df)
    assert df.iloc[0]["line_number"] == "1" and df.iloc[1]["line_number"] == "2"
    assert df.iloc[1]["return_date"] == "yesterday" and df.iloc[1]["quantity"] == "1.5"
    assert df.iloc[1]["reason"] is None and df.iloc[1]["refunded"] == "true"
    assert df.iloc[0]["refunded"] is None  # a key one record has and another lacks
    assert _check({"returns": df}, "returns").extra_columns == {"returns": ["refunded"]}


def test_returns_empty_day_is_a_valid_file(tmp_path):
    df = read_raw(_write(tmp_path, "returns_20261128.json", "[]"), CONTRACTS["returns"])["returns"]
    assert len(df) == 0 and _check({"returns": df}, "returns").ok


def test_returns_utf8_bom_is_accepted(tmp_path):
    path = _write(tmp_path, "returns_20261128.json", "﻿[]".encode())
    assert len(read_raw(path, CONTRACTS["returns"])["returns"]) == 0


@pytest.mark.parametrize(
    "content, reason",
    [
        ('{"return_id": "RET-0001"}', "Expected a JSON array in the file"),
        ('[{"return_id": "RET-0001"}, 7]', "Item 2 in the file is not a JSON object"),
        ("[{'return_id': 'RET-0001'}]", "Malformed JSON"),
    ],
    ids=["object-not-array", "item-not-object", "single-quotes"],
)
def test_unreadable_returns_raises_with_a_reason(tmp_path, content, reason):
    path = _write(tmp_path, "returns_20261128.json", content)
    with pytest.raises(UnreadableFileError, match=reason):
        read_raw(path, CONTRACTS["returns"])
