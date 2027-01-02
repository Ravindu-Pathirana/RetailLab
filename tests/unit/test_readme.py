"""The README is a deliverable (Task 53): its links, commands and file names must be real.

Whether the setup steps work on a new clone can't be tested here (they need SQL Server): done by hand.
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

import pytest

from brightmart.cli import build_parser

REPO = Path(__file__).resolve().parents[2]
README = (REPO / "README.md").read_text(encoding="utf-8")
PROSE = re.sub(r"```.*?```", "", README, flags=re.S)
POWERSHELL = "\n".join(re.findall(r"```powershell\n(.*?)```", README, flags=re.S))


def _exists_with_this_case(path: Path) -> bool:
    """Windows ignores case, GitHub does not: a link to docs/ is broken there when the folder is Docs/."""
    # not resolve(): on Windows it corrects the case, and the check would always pass
    parts = Path(os.path.normpath(path)).relative_to(REPO).parts
    folder = REPO
    for part in parts:
        if not folder.is_dir() or part not in {p.name for p in folder.iterdir()}:
            return False
        folder = folder / part
    return True


def _anchors(text: str) -> set[str]:
    """The anchors GitHub makes from the headings."""
    headings = re.findall(r"^#+ (.+)$", re.sub(r"```.*?```", "", text, flags=re.S), flags=re.M)
    return {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headings}


@pytest.mark.parametrize(
    "page",
    [
        *("README.md", "Docs/README.md", "Docs/architecture.md", "Docs/data_model.md", "Docs/adr/README.md"),
        "Docs/runbook.md",
        "Docs/demo.md",
    ],
)
def test_every_link_leads_somewhere(page):
    source = REPO / page
    text = re.sub(r"```.*?```", "", source.read_text(encoding="utf-8"), flags=re.S)
    links = [t for t in re.findall(r"\]\(([^)\s]+)\)", text) if not t.startswith("http")]
    assert len(links) > 5
    broken = []
    for link in links:
        name, _, anchor = link.partition("#")
        target = source.parent / name if name else source
        if not _exists_with_this_case(target):
            broken.append(link)
        elif anchor and anchor not in _anchors(target.read_text(encoding="utf-8")):
            broken.append(link)
    assert broken == []


def test_a_link_with_the_wrong_case_is_found():
    assert _exists_with_this_case(REPO / "Docs" / "adr")
    assert not _exists_with_this_case(REPO / "docs" / "adr")


def test_every_brightmart_command_is_accepted_by_the_command_line():
    commands = re.findall(r"^(?:.*; )?python -m brightmart (.+)$", POWERSHELL, flags=re.M)
    assert len(commands) > 15
    used = {build_parser().parse_args(shlex.split(c, comments=True)).command for c in commands}
    assert used == {"run", "run-all", "check-counts", "reprocess-file", "rebuild-month"}


def test_every_file_the_readme_names_exists():
    names = set(re.findall(r"(?:scripts|sql|tests|config|powerbi)[\\/][\w\\/.-]+\.\w+", README))
    assert len(names) > 10
    assert [n for n in sorted(names) if not _exists_with_this_case(REPO / n.replace("\\", "/"))] == []


def test_the_first_run_is_checked_on_the_configured_database():
    """run-all loads the database of .env: a query on a fixed server or name could check another one."""
    first_run = README.split("## First run\n", 1)[1].split("\n## ", 1)[0]
    queries = re.findall(r"^sqlcmd .+$", first_run, flags=re.M)
    assert queries and all("-S $server " in q and "-d $database " in q for q in queries)
    assert "load_settings" in first_run


def test_the_env_example_lists_every_setting_as_the_readme_says():
    code = (REPO / "src" / "brightmart" / "config.py").read_text(encoding="utf-8")
    settings = set(re.findall(r'(?:getenv|_required)\("(\w+)"', code))
    example = (REPO / ".env.example").read_text(encoding="utf-8")
    assert len(settings) > 10
    assert settings <= set(re.findall(r"^(\w+)=", example, flags=re.M))


def test_the_three_parts_the_brief_asks_for_are_written():
    parts = dict(re.findall(r"^## (.+?)\n(.*?)(?=^## |\Z)", README, flags=re.M | re.S))
    for title in ("Setup on Windows", "First run", "Running the pipeline", "Design summary"):
        assert len(parts[title].split()) > 80, title
    assert "TODO" not in PROSE
    # each big design choice points at its decision note
    assert len(set(re.findall(r"Docs/adr/(\d{4})-", parts["Design summary"]))) >= 15
