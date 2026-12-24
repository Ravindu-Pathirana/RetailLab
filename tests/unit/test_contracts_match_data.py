"""The contracts in config/contracts/ match the real dataset (issue #4).

Reads the files under DATA_ROOT (Landing and Archive, so it still works after a pipeline run has
moved files) and checks each file name and, through the real readers (Task 7), its columns against
its source's contract. Skipped when no dataset is available, e.g. in CI. All 28 files read in ~2 s.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brightmart.config import SettingsError, load_settings
from brightmart.contracts import load_contracts
from brightmart.ingest.readers import read_raw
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


def test_every_source_has_files():
    assert {source for source, _ in FILES} == set(CONTRACTS)


@pytest.mark.parametrize(("source", "path"), FILES, ids=[p.name for _, p in FILES])
def test_file_matches_its_contract(source, path):
    contract = CONTRACTS[source]
    assert contract.matches(path.name), f"{path.name} does not match {contract.file_pattern.pattern}"
    tables = read_raw(path, contract)
    check = check_columns({name: list(df.columns) for name, df in tables.items()}, contract)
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


def test_the_expected_file_calendar_matches_the_data():
    """Task 37: each `arrival: daily` source has a file on every landing date; on_change ones skip days."""
    dates: dict[str, set] = {source: set() for source in CONTRACTS}
    for source, path in FILES:  # <zone>\<source>\yyyy\mm\dd\<file>
        dates[source].add(tuple(int(part) for part in path.parts[-4:-1]))
    every_date = set().union(*dates.values())
    for source, contract in CONTRACTS.items():
        if contract.arrival == "daily":
            assert dates[source] == every_date, (
                f"{source} has no file on {sorted(every_date - dates[source])}"
            )
        else:
            assert min(every_date) in dates[source] and dates[source] != every_date, source
