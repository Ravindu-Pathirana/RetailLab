"""Bronze tables match the contracts (Task 6, ADR 0005). No SQL Server needed: reads sql/bronze/*.sql.

If a contract gains a required column, or a bronze table loses one, this fails in CI before the
loader ever meets a real file.
"""

import re
from pathlib import Path

import pytest

from brightmart.contracts import bronze_column, bronze_columns, load_contracts

REPO = Path(__file__).resolve().parents[2]
LINEAGE = ["run_id", "file_id", "source_row_num"]
TRAILER = ["extra_columns", "loaded_at"]


def _bronze_tables() -> dict[str, dict[str, str]]:
    """{bronze.table: {column: 'type ... rest of line'}} parsed from the CREATE TABLE statements."""
    tables: dict[str, dict[str, str]] = {}
    for path in sorted((REPO / "sql" / "bronze").glob("*.sql")):
        text = re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8"))
        for m in re.finditer(r"CREATE\s+TABLE\s+([\w.]+)\s*\((.*?)\n\);", text, re.S | re.I):
            columns = {}
            for line in m.group(2).splitlines():
                col = re.match(r"\s+(\w+)\s+(.+)", line)
                if col and col.group(1).upper() != "CONSTRAINT":
                    columns[col.group(1)] = col.group(2).strip()
            tables[m.group(1).lower()] = columns
    return tables


CONTRACTS = load_contracts()
TABLES = _bronze_tables()
CONTRACT_TABLES = [(c.source, t) for c in CONTRACTS.values() for t in c.required_columns]


@pytest.mark.parametrize(
    "name, expected",
    [
        ("SKU", "sku"),
        ("Product Name", "product_name"),
        (" Is Active ", "is_active"),
        ("name.first", "name_first"),
        ("discount_pct", "discount_pct"),
        ("Unit Cost ($)", "unit_cost"),
    ],
)
def test_bronze_column_name(name, expected):
    assert bronze_column(name) == expected


@pytest.mark.parametrize("source, table", CONTRACT_TABLES, ids=[f"{s}.{t}" for s, t in CONTRACT_TABLES])
def test_every_contract_table_has_a_bronze_table_with_its_columns(source, table):
    contract = CONTRACTS[source]
    bronze = contract.bronze_tables.get(table)
    assert bronze, f"{source}.yaml has no bronze_tables entry for '{table}'"
    assert bronze.lower() in TABLES, f"{bronze} is not created in sql/bronze"

    expected = LINEAGE + bronze_columns(contract, table) + TRAILER
    assert list(TABLES[bronze.lower()]) == expected


@pytest.mark.parametrize("bronze", sorted(TABLES))
def test_bronze_table_shape(bronze):
    columns = TABLES[bronze]
    for lineage in LINEAGE:
        assert columns[lineage].lower().startswith("int not null"), f"{lineage}: {columns[lineage]}"
    assert "references audit.etl_run (run_id)" in columns["run_id"].lower()
    assert "references audit.file_log (file_id)" in columns["file_id"].lower()
    for name, definition in columns.items():
        if name not in LINEAGE + ["loaded_at"]:
            assert re.match(r"nvarchar\((\d+|max)\) NULL\b", definition), f"{name} must be nullable NVARCHAR"
    assert columns["extra_columns"].startswith("nvarchar(max)")


def test_every_bronze_table_belongs_to_a_contract():
    used = {b.lower() for c in CONTRACTS.values() for b in c.bronze_tables.values()}
    assert set(TABLES) == used


def test_nested_crm_columns_are_flattened():
    crm = CONTRACTS["crm_customers"]
    assert bronze_columns(crm, "customers")[:7] == [
        "customer_id",
        "name_first",
        "name_last",
        "contact_email",
        "contact_phone",
        "address_city",
        "address_state",
    ]
    assert "customers" not in bronze_columns(crm, "header")
