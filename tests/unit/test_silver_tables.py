"""Silver tables keep one row per business key (Task 16, ADR 0009). No SQL Server needed: reads sql/silver.

Every contract table that has a business key must have a silver table whose PRIMARY KEY is exactly that
key, so a duplicate can never be stored. Every silver row must also say where it came from.
"""

import re
from pathlib import Path

import pytest

from brightmart.contracts import bronze_column, load_contracts

REPO = Path(__file__).resolve().parents[2]
CONTRACTS = load_contracts()

# contract table -> silver table. The CRM header (one row per file) has no business key and no silver table.
SILVER_TABLE = {
    ("store_master", "stores"): "silver.store",
    ("erp_products", "Categories"): "silver.category",
    ("erp_products", "Products"): "silver.product",
    ("crm_customers", "customers"): "silver.customer",
    ("pos_sales", "sales"): "silver.sales_line",
    ("returns", "returns"): "silver.return_line",
}
# Lookup tables in sql/silver that hold no source data (Task 17: accepted spellings -> standard value).
REFERENCE_TABLES = {"silver.standard_value"}
LINEAGE = ["landing_date", "file_id", "source_row_num", "run_id", "row_hash", "created_at", "updated_at"]


def _silver_tables() -> dict[str, dict]:
    """{silver.table: {"columns": {name: definition}, "pk": [columns], "checks": text}} from sql/silver."""
    tables = {}
    for path in sorted((REPO / "sql" / "silver").glob("*.sql")):
        text = re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8"))
        for m in re.finditer(r"CREATE\s+TABLE\s+([\w.]+)\s*\((.*?)\n\);", text, re.S | re.I):
            body = m.group(2)
            columns = {}
            for line in body.splitlines():  # a column starts at 4 spaces; continuation lines are deeper
                col = re.match(r" {4}(\w+)\s+(.+)", line)
                if col and col.group(1).upper() != "CONSTRAINT":
                    columns[col.group(1)] = col.group(2).strip()
            pk = re.search(r"PRIMARY\s+KEY\s*\(([^)]*)\)", body, re.I)
            tables[m.group(1).lower()] = {
                "columns": columns,
                "pk": [c.strip() for c in pk.group(1).split(",")] if pk else [],
                "body": body,
            }
    return tables


TABLES = {name: t for name, t in _silver_tables().items() if name not in REFERENCE_TABLES}
KEYED = [(c.source, t) for c in CONTRACTS.values() for t in c.business_key]


@pytest.mark.parametrize("source, table", KEYED, ids=[f"{s}.{t}" for s, t in KEYED])
def test_every_business_key_is_the_primary_key_of_a_silver_table(source, table):
    silver = SILVER_TABLE.get((source, table))
    assert silver, f"no silver table mapped for {source}.{table}"
    assert silver in TABLES, f"{silver} is not created in sql/silver"
    key = [bronze_column(c) for c in CONTRACTS[source].business_key[table]]
    assert TABLES[silver]["pk"] == key


def test_every_silver_table_belongs_to_a_contract_business_key():
    assert set(TABLES) == set(SILVER_TABLE.values())


@pytest.mark.parametrize("silver", sorted(TABLES))
def test_silver_table_has_lineage(silver):
    columns = TABLES[silver]["columns"]
    assert list(columns)[-len(LINEAGE) :] == LINEAGE, "lineage columns come last, in this order"
    assert "references audit.file_log (file_id)" in columns["file_id"].lower()
    assert "references audit.etl_run (run_id)" in columns["run_id"].lower()
    for name in ("landing_date", "file_id", "source_row_num", "run_id"):
        assert "NOT NULL" in columns[name], name
    assert re.match(r"AS CAST\(HASHBYTES\('SHA2_256'", columns["row_hash"]), "row_hash: SHA-256 computed"
    assert "PERSISTED" in TABLES[silver]["body"].split("row_hash", 1)[1].split("created_at", 1)[0]


@pytest.mark.parametrize("silver", sorted(TABLES))
def test_key_columns_are_typed_not_null_and_checked(silver):
    table = TABLES[silver]
    for column in table["pk"]:
        definition = table["columns"][column]
        assert "NOT NULL" in definition, f"{column}: {definition}"
        assert not definition.lower().startswith("nvarchar"), f"{column} is a code: varchar, not nvarchar"
        if definition.lower().startswith("varchar"):  # a code: non-empty, trimmed, upper case
            assert re.search(rf"UPPER\(LTRIM\({column}\)\)", table["body"]), f"{column} has no code CHECK"


def test_net_sales_is_computed_once_rounded_to_the_cent():
    net = TABLES["silver.sales_line"]["columns"]["net_sales"]
    assert net.replace(" ", "") == (
        "ASCAST(ROUND(quantity*unit_price*(1-discount_pct),2)ASdecimal(12,2))PERSISTED,"
    )


def test_no_silver_table_has_a_foreign_key_to_another_silver_table():
    """Orphans are rejected row by row to audit.dq_error (Task 19), never by failing the load."""
    for silver, table in TABLES.items():
        assert not re.search(r"REFERENCES\s+silver\.", table["body"], re.I), silver
