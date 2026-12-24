"""The DQ score (Task 24, requirement 3.4, ADR 0017) without SQL Server.

audit.usp_score_run (sql/audit/030_dq_score.sql) scores each source of a run from audit.reconciliation. These
checks keep the formula, its documentation and the threshold setting in step. Behaviour against SQL Server:
tests/e2e/test_dq_score.py and tests/e2e/test_row_rules_real_data.py.
"""

import re
from pathlib import Path

from brightmart.config import load_settings

REPO = Path(__file__).resolve().parents[2]
PROC = (REPO / "sql" / "audit" / "030_dq_score.sql").read_text(encoding="utf-8")
TABLES = (REPO / "sql" / "audit" / "010_audit_tables.sql").read_text(encoding="utf-8")
VIEWS = (REPO / "sql" / "audit" / "020_audit_views.sql").read_text(encoding="utf-8")
ADR = (REPO / "Docs" / "adr" / "0017-dq-score.md").read_text(encoding="utf-8")

FORMULA = "(rows_checked - rows_rejected - 0.5 * rows_warned) / rows_checked"


def _body() -> str:
    return PROC.split("CREATE OR ALTER PROCEDURE audit.usp_score_run", 1)[1].split("\nGO", 1)[0]


def test_the_score_is_made_from_the_runs_reconciliation():
    body = _body()
    assert "FROM audit.reconciliation AS r" in body
    assert "WHERE r.run_id = @run_id" in body
    # rejected rows count 0, warned rows 0.5, rounded to 4 decimals (half away from zero for decimals)
    compact = re.sub(r"\s+", " ", body)
    # rows checked = received minus the rows still waiting for silver (failure containment, Task 38)
    assert "CROSS APPLY (SELECT r.rows_received - r.rows_waiting AS rows_checked) AS c" in compact
    assert "ROUND((c.rows_checked - r.rows_rejected - 0.5 * r.rows_warned) / CAST(c.rows_checked" in compact
    assert ", 4) AS decimal(5,4))" in compact
    # nothing checked: 0 only when a file was rejected whole, otherwise no score
    assert "CASE WHEN c.rows_checked = 0 THEN 0" in compact
    assert "AND (c.rows_checked > 0 OR r.files_rejected > 0)" in compact


def test_the_formula_is_written_the_same_way_in_the_docs():
    for text in (PROC, TABLES, ADR):
        assert FORMULA in text


def test_scoring_a_run_again_replaces_its_rows_in_one_transaction():
    body = _body()
    assert "SET XACT_ABORT ON;" in body
    transaction = body.split("BEGIN TRANSACTION;", 1)[1].split("COMMIT TRANSACTION;", 1)[0]
    assert transaction.index("DELETE audit.dq_score WHERE run_id = @run_id;") < transaction.index(
        "INSERT audit.dq_score"
    )


def test_the_threshold_comes_from_the_settings_and_is_stored_with_the_score(env):
    """DQ_SCORE_ALERT_THRESHOLD (default 0.95) is passed in by the caller, never written in SQL."""
    assert load_settings().dq_score_alert_threshold == 0.95
    assert "@threshold     decimal(5,4)" in _body()
    assert "0.95" not in _body()
    assert "is_below_threshold AS (CONVERT(bit, CASE WHEN score < threshold" in TABLES


def test_the_report_view_shows_the_score_with_its_date():
    view = VIEWS.split("CREATE OR ALTER VIEW audit.v_dq_score", 1)[1].split("\nGO", 1)[0]
    for column in ("e.as_of_date", "s.source_name", "s.score", "s.threshold", "s.is_below_threshold"):
        assert column in view
