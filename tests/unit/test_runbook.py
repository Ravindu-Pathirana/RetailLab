"""Docs/runbook.md (brief, deliverables: "how to rerun, reprocess a file, rebuild a month, and what each alert
means") stays true: its commands, alerts, error texts, exit codes and tables are those of the code.

Its links are checked by test_readme.py, its queries run on a real database in tests/e2e/test_runbook.py.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

from brightmart import pipeline
from brightmart.cli import build_parser

REPO = Path(__file__).resolve().parents[2]
TEXT = (REPO / "Docs" / "runbook.md").read_text(encoding="utf-8")
SOURCE = "\n".join(p.read_text(encoding="utf-8") for p in sorted((REPO / "src").rglob("*.py")))


def blocks(language: str) -> list[str]:
    """The code blocks of a language, also those indented in a list."""
    return re.findall(rf"^ *```{language}\n(.*?)^ *```$", TEXT, flags=re.S | re.M)


def _section(title: str) -> str:
    return re.search(rf"^(#+) {re.escape(title)}\n(.*?)(?=^#{{1,3}} |\Z)", TEXT, flags=re.S | re.M)[2]


def _first_cells(section: str) -> list[str]:
    return re.findall(r"^ *\| ([^|]+?) \|", section, flags=re.M)[2:]  # without the heading and the line below


def test_it_explains_the_four_things_the_brief_asks_for():
    for title in ("Run it again", "Reprocess a file", "Rebuild a month", "What each alert means"):
        assert len(_section(title).split()) > 60, title
    assert "TODO" not in TEXT


def test_every_command_is_accepted_by_the_command_line():
    commands = re.findall(r"^ *python -m brightmart (.+)$", "\n".join(blocks("powershell")), flags=re.M)
    used = {build_parser().parse_args(shlex.split(c, comments=True)).command for c in commands}
    assert used == {"run", "run-all", "check-counts", "reprocess-file", "rebuild-month"}


def test_every_alert_the_code_can_send_is_explained_and_no_other():
    sent = set(re.findall(r'Alert\(\s*"([A-Z_]+)"', SOURCE))
    assert len(sent) == 4
    assert {c.strip("`") for c in _first_cells(_section("What each alert means"))} == sent
    for alert in sent:
        assert (
            "**It means:**" in _section(alert) and "[run it again](#run-it-again)" in _section(alert).lower()
        )


def test_the_error_texts_it_quotes_are_the_ones_the_code_writes():
    python_errors = {"PermissionError", "OperationalError"}  # raised by Python and pyodbc, not by this code
    causes = re.findall(r"`([^`]+)`", "\n".join(_first_cells(_section("RUN_FAILED"))))
    notes = [c.strip("`") for c in _first_cells(_section("DQ_SCORE_LOW"))]
    assert python_errors <= set(causes) and len(causes) == 7 and len(notes) == 3
    for text in {*causes, *notes} - python_errors:
        assert text in SOURCE, text


def test_the_exit_codes_are_the_pipelines():
    codes = {value for name, value in vars(pipeline).items() if name.startswith("EXIT_")}
    assert {int(c) for c in _first_cells(_section("Exit codes"))} == codes


def test_every_table_view_script_and_setting_it_names_exists():
    sql = "\n".join(p.read_text(encoding="utf-8") for p in (REPO / "sql").rglob("*.sql"))
    objects = set(re.findall(r"\b((?:audit|gold|silver|bronze)\.\w+)", TEXT))
    assert len(objects) > 6
    for name in objects:
        assert re.search(rf"(?:TABLE|VIEW) {re.escape(name)}\b", sql), name
    for script in re.findall(r"scripts\\[\w.]+", TEXT):
        assert (REPO / script.replace("\\", "/")).exists(), script
    settings = (REPO / ".env.example").read_text(encoding="utf-8")
    for name in re.findall(r"`((?:SQL|SMTP|ALERT|DQ)_[A-Z_]+)`", TEXT):
        if name != "DQ_SCORE_LOW":
            assert re.search(rf"^{name}=", settings, flags=re.M), name


def test_the_job_is_called_by_its_real_name():
    script = (REPO / "scripts" / "create_agent_job.sql").read_text(encoding="utf-8")
    name = re.search(r"@job_name\s+sysname\s*=\s*N'([^']+)'", script)[1]
    assert set(re.findall(r"(?:@job_name|name) = N'([^']+)'", TEXT)) == {name}
