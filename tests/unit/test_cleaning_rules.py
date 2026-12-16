"""Cleaning rules (Task 17, ADR 0010) without SQL Server: reads sql/silver/205_cleaning_rules.sql.

silver.standard_value maps every accepted spelling to one standard value. Two things must hold, and CI
checks both on every push:
  * every standard value it produces is allowed by the CHECK on the silver table (Task 16), otherwise a
    load would fail on a value the cleaning itself made;
  * every messy spelling named in the brief and in Docs/data_profile.md has a mapping.
The SQL functions themselves are tested against SQL Server in tests/e2e/test_cleaning_rules.py.
"""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SILVER = REPO / "sql" / "silver"
CLEANING = (SILVER / "205_cleaning_rules.sql").read_text(encoding="utf-8")
TABLES = (SILVER / "200_silver_tables.sql").read_text(encoding="utf-8")

# domain -> the silver column whose CHECK lists the standard values
CHECKED_COLUMN = {
    "PAYMENT_METHOD": "payment_method",
    "LOYALTY_TIER": "loyalty_tier",
    "REGION": "region",
    "RETURN_REASON": "reason",
}


def _mapping() -> dict[str, dict[str, str]]:
    """{domain: {source_value: standard_value}} from the MERGE seed."""
    seed = re.search(r"USING\s*\(VALUES(.*?)\)\s*AS\s+source", CLEANING, re.S | re.I).group(1)
    mapping: dict[str, dict[str, str]] = {}
    for domain, source, standard in re.findall(r"\('(\w+)',\s*N'([^']*)',\s*'([^']*)'\)", seed):
        assert source not in mapping.setdefault(domain, {}), f"{domain} {source} listed twice"
        mapping[domain][source] = standard
    return mapping


def _checked_values(column: str) -> set[str]:
    """The values a silver CHECK constraint allows: `<column> COLLATE ... IN ('a', 'b')`."""
    found = re.search(rf"{column}\s+COLLATE\s+\w+\s+IN\s*\(([^)]*)\)", TABLES, re.S | re.I)
    assert found, f"no CHECK ... IN (...) for {column} in 200_silver_tables.sql"
    return set(re.findall(r"'([^']*)'", found.group(1)))


MAPPING = _mapping()


def _clean(raw: str) -> str:
    """What silver.fn_clean_code does before the lookup: trim, upper case."""
    return raw.strip(" \t\r\n ").upper()


@pytest.mark.parametrize("domain", sorted(CHECKED_COLUMN))
def test_standard_values_are_exactly_what_silver_allows(domain):
    assert set(MAPPING[domain].values()) == _checked_values(CHECKED_COLUMN[domain])


def test_is_active_maps_to_a_bit():
    assert set(MAPPING["IS_ACTIVE"].values()) == {"0", "1"}


def test_source_values_are_stored_as_fn_clean_code_returns_them():
    for domain, values in MAPPING.items():
        for source in values:
            assert source == _clean(source), f"{domain}: '{source}' must be trimmed and upper case"


@pytest.mark.parametrize(
    "domain, raw, expected",
    [
        # brief: "gold, CARD; Is Active as Y / Yes / TRUE / 1 / N / No"
        ("PAYMENT_METHOD", "CARD", "Card"),
        ("LOYALTY_TIER", "gold", "Gold"),
        ("IS_ACTIVE", "Y", "1"),
        ("IS_ACTIVE", "Yes", "1"),
        ("IS_ACTIVE", "TRUE", "1"),
        ("IS_ACTIVE", "1", "1"),
        ("IS_ACTIVE", "N", "0"),
        ("IS_ACTIVE", "No", "0"),
        # Docs/data_profile.md
        ("PAYMENT_METHOD", "card", "Card"),
        ("PAYMENT_METHOD", " Card ", "Card"),
        ("PAYMENT_METHOD", "Mobile Wallet", "Mobile Wallet"),
        ("PAYMENT_METHOD", "Gift Card", "Gift Card"),
        ("PAYMENT_METHOD", "Cash", "Cash"),
        ("LOYALTY_TIER", "BRONZE", "Bronze"),
        ("LOYALTY_TIER", "bronze", "Bronze"),
        ("LOYALTY_TIER", " Bronze ", "Bronze"),
        ("LOYALTY_TIER", "Platinum", "Platinum"),
        ("LOYALTY_TIER", "Silver", "Silver"),
        ("REGION", " East ", "East"),
        ("REGION", " West ", "West"),
        ("REGION", "North", "North"),
        ("REGION", "South", "South"),
        ("RETURN_REASON", "damaged", "Damaged"),
        ("RETURN_REASON", "DAMAGED", "Damaged"),
        ("RETURN_REASON", " Damaged ", "Damaged"),
        ("RETURN_REASON", "Wrong Item", "Wrong item"),
        ("RETURN_REASON", " Changed mind ", "Changed mind"),
        ("RETURN_REASON", "Not as described", "Not as described"),
        ("RETURN_REASON", "Expired", "Expired"),
        ("IS_ACTIVE", "y", "1"),
        ("IS_ACTIVE", "0", "0"),
    ],
)
def test_every_known_messy_spelling_is_mapped(domain, raw, expected):
    assert MAPPING[domain].get(_clean(raw)) == expected


@pytest.mark.parametrize("domain, raw", [("PAYMENT_METHOD", "Bitcoin"), ("IS_ACTIVE", "maybe")])
def test_an_unknown_value_has_no_mapping(domain, raw):
    """Not guessed: it stays NULL in the clean view and is rejected to audit.dq_error later."""
    assert _clean(raw) not in MAPPING[domain]
