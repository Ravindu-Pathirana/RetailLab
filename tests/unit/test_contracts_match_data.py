"""The contracts in config/contracts/ match the real dataset (issue #4).

Reads the files under DATA_ROOT (Landing and Archive, so it still works after a pipeline run has
moved files) and checks each file name and its columns against its source's contract. Skipped
when no dataset is available, e.g. in CI. Only headers are read, so it is fast.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from openpyxl import load_workbook

from brightmart.config import SettingsError, load_settings
from brightmart.contracts import load_contracts
from brightmart.ingest.validate import check_columns

CONTRACTS = load_contracts()


def _dataset_files() -> list[tuple[str, Path]]:
    try:
        root = load_settings().data_root
    except SettingsError:
        return []
    found = []
    for zone in ("Landing", "Archive"):
        for source in CONTRACTS:
            folder = root / zone / source
            if folder.is_dir():
                found += [(source, p) for p in sorted(folder.rglob("*")) if p.is_file()]
    return found


FILES = _dataset_files()
pytestmark = pytest.mark.skipif(not FILES, reason="no dataset under DATA_ROOT (expected in CI)")


def _columns(path: Path, fmt: str, table_names: list[str]) -> dict[str, list[str]]:
    if fmt == "csv":
        with path.open(encoding="utf-8-sig", newline="") as f:
            return {table_names[0]: next(csv.reader(f))}
    if fmt == "xlsx":
        wb = load_workbook(path, read_only=True)
        try:
            return {ws.title: [c for c in next(ws.iter_rows(values_only=True)) if c is not None] for ws in wb}
        finally:
            wb.close()
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if fmt == "json_object":
        keys: set[str] = set()
        for record in data["customers"]:
            keys.update(record)
        return {"header": list(data), "customers": sorted(keys)}
    keys = set()
    for record in data:
        keys.update(record)
    return {table_names[0]: sorted(keys)}


def test_every_source_has_files():
    assert {source for source, _ in FILES} == set(CONTRACTS)


@pytest.mark.parametrize(("source", "path"), FILES, ids=[p.name for _, p in FILES])
def test_file_matches_its_contract(source, path):
    contract = CONTRACTS[source]
    assert contract.matches(path.name), f"{path.name} does not match {contract.file_pattern.pattern}"
    found = _columns(path, contract.format, list(contract.required_columns))
    check = check_columns(found, contract)
    assert check.ok, check.reason
    assert check.extra_columns == {}, f"columns not in the contract: {check.extra_columns}"


@pytest.mark.parametrize(
    ("source", "path"),
    [f for f in FILES if f[0] == "crm_customers"],
    ids=[p.name for s, p in FILES if s == "crm_customers"],
)
def test_crm_nested_objects_have_the_documented_fields(source, path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    expected = {"name": {"first", "last"}, "contact": {"email", "phone"}, "address": {"city", "state"}}
    for field, keys in expected.items():
        seen = {k for c in data["customers"] if isinstance(c.get(field), dict) for k in c[field]}
        assert seen == keys, f"{field}: {sorted(seen)}"
    assert data["extract_type"] in CONTRACTS["crm_customers"].options["extract_types"]
    assert data["record_count"] == len(data["customers"])
