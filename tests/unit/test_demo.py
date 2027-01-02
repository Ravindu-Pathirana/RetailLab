"""Docs/demo.md (brief, deliverables: "30-minute final demo: run the pipeline, break and recover it, and
answer the business questions in Power BI") is complete, and its commands and page names are real.

Its links are checked by test_readme.py. tests/e2e/test_demo.py performs its commands, and
tests/e2e/test_power_bi_model.py compares its answers with what the report shows.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

from brightmart.cli import build_parser
from tests.crash import POINTS
from tests.report_pages import pages

REPO = Path(__file__).resolve().parents[2]
TEXT = (REPO / "Docs" / "demo.md").read_text(encoding="utf-8")


def section(title: str) -> str:
    """A `## ` part of the page, with its `### ` parts."""
    return re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", TEXT, flags=re.S | re.M)[1]


def blocks_of(text: str) -> list[str]:
    return re.findall(r"^ *```powershell\n(.*?)^ *```$", text, flags=re.S | re.M)


def answers() -> dict[str, str]:
    """report page -> the answer the presenter gives"""
    rows = re.findall(
        r"^\| (\d [^|]+) \| [^|]+ \| ([^|]+) \|$", section("4. Answer the questions"), flags=re.M
    )
    return dict(rows)


def test_the_parts_fill_thirty_minutes_without_a_gap():
    times = [
        (int(a), int(b), title) for a, b, title in re.findall(r"^\| (\d+) - (\d+) \| \[(.+?)\]", TEXT, re.M)
    ]
    assert times[0][0] == 0 and times[-1][1] == 30
    assert all(end == start for (_, end, _), (start, _, _) in zip(times, times[1:], strict=False))
    for *_, title in times:
        assert section(title).strip(), title


def test_every_business_question_is_answered_on_its_own_page():
    assert list(answers()) == [name for name in pages() if int(name.split()[0]) <= 7]


def test_every_command_is_accepted_by_the_command_line():
    code = "\n".join(blocks_of(TEXT))
    normal = re.findall(r"^ *python -m brightmart (.+)$", code, flags=re.M)
    killed = re.findall(r"^ *python -m tests\.crash (\w+) (.+)$", code, flags=re.M)
    assert len(killed) == 1 and killed[0][0] in POINTS
    used = {build_parser().parse_args(shlex.split(c)).command for c in [*normal, killed[0][1]]}
    assert used == {"run", "run-all", "check-counts"}


def test_the_demo_never_uses_the_real_database_or_data_folder():
    setup = blocks_of(section("Before the audience comes"))
    assert '$env:SQL_DATABASE = "RetailDW_Demo"' in setup[1] and r'"C:\RetailLab\logs\demo"' in setup[1]
    code = "\n".join(blocks_of(TEXT))
    assert not re.search(r"RetailDW\b(?!_Demo)", code)
    assert r"C:\RetailLab\data" + "\\" not in code  # only data_original, which is copied from
    for line in code.splitlines():
        if re.search(r"Remove-Item|DROP DATABASE", line):
            assert re.search(r"\$env:DATA_ROOT|logs\\demo|RetailDW_Demo", line), line
