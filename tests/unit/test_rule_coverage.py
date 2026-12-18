"""Every cleaning and reject rule has a test (Task 25, requirement 8.3), checked without SQL Server.

The behaviour of the rules can only be tested against SQL Server (pytest -m e2e, run locally). This file runs
in CI and makes sure those tests stay complete:

- every rule of the catalogue audit.dq_rule (68 rejects, 3 warnings) is expected by at least one e2e case;
- every messy value of the data profile listed in Docs/dq_rules.md ("Messy values from the data profile") is
  a case in tests/e2e/test_data_profile_cases.py, and every rule that table names exists;
- every cleaning domain of silver.standard_value and every cleaning function has e2e cases.
"""

import re
from pathlib import Path

import pytest

from tests.unit.test_reject_rules import catalogue

REPO = Path(__file__).resolve().parents[2]
SILVER = REPO / "sql" / "silver"
E2E = REPO / "tests" / "e2e"
RULES = catalogue((SILVER / "207_reject_rules.sql").read_text(encoding="utf-8")) | catalogue(
    (SILVER / "208_warning_rules.sql").read_text(encoding="utf-8")
)
# the e2e files whose cases say which rules a row breaks
RULE_CASES = "\n".join(
    (E2E / name).read_text(encoding="utf-8")
    for name in ("test_reject_rules.py", "test_warning_rules.py", "test_data_profile_cases.py")
)
PROFILE_CASES = (E2E / "test_data_profile_cases.py").read_text(encoding="utf-8")
CLEANING_CASES = (E2E / "test_cleaning_rules.py").read_text(encoding="utf-8")
DOC = (REPO / "Docs" / "dq_rules.md").read_text(encoding="utf-8")


def profile_table() -> list[tuple[str, str, list[str], str]]:
    """(source, finding, values, outcome) of every row of the doc's data-profile table."""
    section = DOC.split("### Messy values from the data profile", 1)[1]
    rows = []
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 4 or cells[0] in ("Source", "---"):
            continue
        source, finding, values, outcome = cells
        rows.append((source, finding, re.findall(r"`([^`]*)`", values), outcome))
    return rows


PROFILE = profile_table()


def test_the_catalogue_has_all_rules():
    assert len(RULES) == 71
    assert sum(severity == "REJECT" for _, _, severity in RULES.values()) == 68


@pytest.mark.parametrize("rule", sorted(RULES))
def test_every_rule_has_an_e2e_case(rule):
    assert f'"{rule}"' in RULE_CASES, f"no e2e case expects {rule}"


def test_the_profile_table_covers_every_source():
    assert len(PROFILE) >= 30
    assert {source for source, *_ in PROFILE} == {
        "store_master",
        "erp_products",
        "crm_customers",
        "pos_sales",
        "returns",
    }


@pytest.mark.parametrize(
    "source, finding, value",
    [(source, finding, value) for source, finding, values, _ in PROFILE for value in values],
)
def test_every_profile_value_is_an_e2e_case(source, finding, value):
    literal = value if value in ("None", '""') else f'"{value}"'
    assert literal in PROFILE_CASES, f"{source} / {finding}: {value!r} is not a case"


@pytest.mark.parametrize("outcome", sorted({outcome for *_, outcome in PROFILE}))
def test_every_rule_the_profile_table_names_exists(outcome):
    named = re.findall(r"`([A-Z]+(?:_[A-Z]+)+)`", outcome)
    assert set(named) <= set(RULES)


def test_every_cleaning_domain_and_function_has_e2e_cases():
    seed = (SILVER / "205_cleaning_rules.sql").read_text(encoding="utf-8")
    domains = set(re.findall(r"\('([A-Z_]+)',\s*N?'", seed))
    assert domains >= {"PAYMENT_METHOD", "LOYALTY_TIER", "REGION", "RETURN_REASON", "IS_ACTIVE"}
    for domain in domains:
        assert f'"{domain}"' in CLEANING_CASES, f"no e2e case for domain {domain}"
    for function in ("fn_clean_code", "fn_clean_text", "fn_clean_amount"):
        assert f"silver.{function}(" in CLEANING_CASES
