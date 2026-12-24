"""File contracts live in config/contracts/*.yaml, not in code.

A contract says how to recognise a source's files and what a valid file must contain.
See docs/adr/0003-idempotent-file-loading-and-audit.md.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from brightmart.config import REPO_ROOT

CONTRACTS_DIR = REPO_ROOT / "config" / "contracts"


@dataclass(frozen=True)
class Contract:
    source: str
    file_pattern: re.Pattern[str]
    format: str  # csv | xlsx | json_object | json_array
    required_columns: dict[str, list[str]]  # table/sheet name -> required columns
    business_key: dict[str, list[str]] = field(default_factory=dict)
    options: dict = field(default_factory=dict)
    bronze_tables: dict[str, str] = field(default_factory=dict)  # table/sheet name -> bronze.<table>
    # table -> {nested object column: [its fields]}; flattened in bronze as <object>_<field>
    nested_columns: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    # daily: a file is expected for every business date, a missing one alerts; on_change: a snapshot that
    # only comes when something changed, expected until the first one is loaded (Task 37, ADR 0032)
    arrival: str = "daily"

    def matches(self, file_name: str) -> bool:
        return self.file_pattern.fullmatch(file_name) is not None


ARRIVALS = ("daily", "on_change")


def load_contract(path: Path) -> Contract:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw.get("arrival") not in ARRIVALS:
        raise ValueError(f"{path.name}: arrival must be one of {ARRIVALS}, got {raw.get('arrival')!r}")
    return Contract(
        source=raw["source"],
        file_pattern=re.compile(raw["file_pattern"]),
        format=raw["format"],
        required_columns=raw["required_columns"],
        business_key=raw.get("business_key", {}),
        options=raw.get("options", {}),
        bronze_tables=raw.get("bronze_tables", {}),
        nested_columns=raw.get("nested_columns", {}),
        arrival=raw["arrival"],
    )


def bronze_column(name: str) -> str:
    """Bronze column for a source column: snake_case, e.g. 'Product Name' -> 'product_name'.

    Nested JSON fields are passed as 'object.field' ('name.first' -> 'name_first'). Used by the loader
    for contract columns and drift columns alike, so a file's columns map to bronze the same way
    every time (ADR 0005).
    """
    return re.sub(r"[^0-9a-z]+", "_", name.strip().lower()).strip("_")


def child_tables(contract: Contract) -> set[str]:
    """Tables that sit inside another table's record (the CRM header's 'customers' list)."""
    return {
        column
        for table, columns in contract.required_columns.items()
        for column in columns
        if column in contract.required_columns and column != table
    }


def expected_columns(contract: Contract, table: str) -> list[str]:
    """The columns a reader must deliver for a contract table, as the reader names them.

    Nested objects listed in nested_columns are flattened to 'object.field' (name -> name.first,
    name.last). A required column that is itself another table (the CRM header's 'customers') is
    delivered as its own table, not as a column.
    """
    nested = contract.nested_columns.get(table, {})
    columns: list[str] = []
    for column in contract.required_columns[table]:
        if column in child_tables(contract):
            continue
        if column in nested:
            columns += [f"{column}.{part}" for part in nested[column]]
        else:
            columns.append(column)
    return columns


def bronze_columns(contract: Contract, table: str) -> list[str]:
    """The bronze columns that hold a contract table's expected columns (ADR 0005)."""
    return [bronze_column(column) for column in expected_columns(contract, table)]


def load_contracts(directory: Path = CONTRACTS_DIR) -> dict[str, Contract]:
    """Return every contract keyed by source folder name."""
    contracts = {}
    for path in sorted(directory.glob("*.yaml")):
        contract = load_contract(path)
        contracts[contract.source] = contract
    return contracts
