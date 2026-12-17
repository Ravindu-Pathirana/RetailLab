"""The silver load procedures (Task 22, ADR 0015) without SQL Server.

silver.usp_load_table (sql/silver/210_silver_procs.sql) must know every bronze table that has row rules,
each mapped to its own silver table; the order the tables load in (tests/e2e/conftest.py, later the
pipeline) must put what a row is checked against first. Behaviour against SQL Server:
tests/e2e/test_silver_load.py and tests/e2e/test_row_rules_real_data.py.
"""

import re
from pathlib import Path

from brightmart.contracts import load_contracts
from tests.e2e.conftest import SOURCE_ORDER, SOURCE_TABLES
from tests.unit.test_reject_rules import functions

REPO = Path(__file__).resolve().parents[2]
SILVER = REPO / "sql" / "silver"
PROC = (SILVER / "210_silver_procs.sql").read_text(encoding="utf-8")
TABLES = (SILVER / "200_silver_tables.sql").read_text(encoding="utf-8")
REJECTS = set(functions((SILVER / "207_reject_rules.sql").read_text(encoding="utf-8"), "reject"))

# bronze table -> silver table, as the procedure maps them
MAPPING = dict(re.findall(r"WHEN '(\w+)'\s+THEN N'(\w+)'", PROC))


def test_every_bronze_table_with_rules_loads_into_its_own_silver_table():
    assert set(MAPPING) == REJECTS
    assert sorted(MAPPING.values()) == sorted(re.findall(r"CREATE TABLE silver\.(\w+)", TABLES))


def test_the_load_order_covers_every_bronze_table_with_rows():
    contracts = load_contracts()
    assert SOURCE_ORDER == ["store_master", "erp_products", "crm_customers", "pos_sales", "returns"]
    assert set(SOURCE_TABLES) == set(contracts)
    for source, tables in SOURCE_TABLES.items():
        bronze = {t.removeprefix("bronze.") for t in contracts[source].bronze_tables.values()}
        assert set(tables) == bronze - {"crm_extract"}  # the CRM header has no business key
    # the Categories sheet before the Products sheet (the contract lists them the other way round)
    assert SOURCE_TABLES["erp_products"] == ["erp_category", "erp_product"]


def test_one_file_of_one_table_is_one_transaction_that_counts_every_row():
    body = PROC.split("CREATE OR ALTER PROCEDURE silver.usp_load_table", 1)[1].split("\nGO", 1)[0]
    assert "SET XACT_ABORT ON;" in body
    transaction = body.split("BEGIN TRANSACTION;", 1)[1].split("COMMIT TRANSACTION;", 1)[0]
    assert "EXEC silver.usp_log_row_rules" in transaction  # logging and loading commit together
    assert "sp_executesql" in transaction
    assert "@rows_rejected + @rows_duplicate + @rows_outdated + @rows_inserted + @rows_updated" in transaction
    assert "THROW 50033" in transaction


def test_names_in_the_dynamic_sql_come_from_the_fixed_list_or_the_catalog():
    body = PROC.split("CREATE OR ALTER PROCEDURE silver.usp_load_table", 1)[1].split("\nGO", 1)[0]
    # @table_name is checked against the list before the dynamic SQL is built, and only used quoted
    assert body.index("IF @silver IS NULL") < body.index("DECLARE @sql")
    dynamic = body.split("DECLARE @sql", 1)[1].split("BEGIN TRANSACTION;", 1)[0]
    quoted = ["QUOTENAME(@table_name)", "QUOTENAME(N'v_clean_' + @table_name)", "QUOTENAME(@silver)"]
    for name in quoted:
        assert name in dynamic
        dynamic = dynamic.replace(name, "")
    assert "@table_name)" not in dynamic and "@silver" not in dynamic  # no other way into the SQL text


def test_the_recheck_takes_only_returns_rejected_as_orphans():
    body = PROC.split("CREATE OR ALTER PROCEDURE silver.usp_recheck_late_returns", 1)[1]
    assert "e.rule_code = 'RETURN_ORDER_ORPHAN'" in body
    assert "@log_rules = 0" in body  # the rest of the file is not checked again
