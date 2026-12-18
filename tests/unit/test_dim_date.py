"""Static checks on sql/gold/300_dim_date.sql (Task 26, ADR 0019). Its behaviour is tested against SQL Server
in tests/e2e/test_dim_date.py; these run in CI without one.

The calendar must be the same whatever the server or session settings: DATENAME and FORMAT follow SET
LANGUAGE ('vendredi'), DATEPART(weekday) and @@DATEFIRST follow SET DATEFIRST (Sunday = 1 in us_english).
"""

import re
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "sql" / "gold" / "300_dim_date.sql"


def _code() -> str:
    """The script without its comments."""
    text = re.sub(r"/\*.*?\*/", "", SCRIPT.read_text(encoding="utf-8"), flags=re.S)
    return "\n".join(line.split("--", 1)[0] for line in text.splitlines())


def test_no_value_depends_on_the_session_language_or_first_weekday():
    code = _code()
    for pattern in (
        r"\bDATENAME\s*\(",
        r"\bFORMAT\s*\(",
        r"\bDATEPART\s*\(\s*(WEEKDAY|DW|W)\s*,",
        r"@@DATEFIRST",
    ):
        assert not re.search(pattern, code, re.I), f"{pattern} depends on SET LANGUAGE / SET DATEFIRST"


def test_the_build_fills_the_calendar():
    """A rebuilt database has a calendar before any data is loaded (brief 8.4: rebuildable from scripts)."""
    assert re.search(r"^EXEC\s+gold\.usp_load_dim_date\s*;", _code(), re.M | re.I)


def test_the_weekday_is_iso_and_computed_from_a_known_monday():
    """1900-01-01 was a Monday, so DATEDIFF from it modulo 7, plus 1, is 1 = Monday .. 7 = Sunday."""
    assert "DATEDIFF(DAY, CAST('19000101' AS date), d) % 7 + 1" in _code()
