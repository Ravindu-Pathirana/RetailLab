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

    def matches(self, file_name: str) -> bool:
        return self.file_pattern.fullmatch(file_name) is not None


def load_contract(path: Path) -> Contract:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return Contract(
        source=raw["source"],
        file_pattern=re.compile(raw["file_pattern"]),
        format=raw["format"],
        required_columns=raw["required_columns"],
        business_key=raw.get("business_key", {}),
        options=raw.get("options", {}),
    )


def load_contracts(directory: Path = CONTRACTS_DIR) -> dict[str, Contract]:
    """Return every contract keyed by source folder name."""
    contracts = {}
    for path in sorted(directory.glob("*.yaml")):
        contract = load_contract(path)
        contracts[contract.source] = contract
    return contracts
