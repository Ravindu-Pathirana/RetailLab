"""The decision notes are a deliverable (Task 55): complete, findable, and honest about what changed later.

Whether a decision is a good one is for the reviewer. These tests keep the notes, the index and the
references to them in step.
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import pytest

from tests.unit.test_readme import _exists_with_this_case

REPO = Path(__file__).resolve().parents[2]
ADR = REPO / "Docs" / "adr"
INDEX = (ADR / "README.md").read_text(encoding="utf-8")
NOTES = {p.name[:4]: p for p in sorted(ADR.glob("[0-9]*.md")) if p.name != "0000-template.md"}
TEXT = {number: p.read_text(encoding="utf-8") for number, p in NOTES.items()}
ROW = r"^\| (\d{4}) \| \[(.+?)\]\((.+?)\) \| (.+?) \| (.*?) ?\|$"
ROWS = {number: rest for number, *rest in re.findall(ROW, INDEX, flags=re.M)}
SECTIONS = ["Context", "Options considered", "Decision", "Consequences"]


def _section(text: str, name: str) -> str:
    """The text under '## name', also when the heading goes on ('Options considered and measured')."""
    found = re.search(rf"^## {name}[^\n]*\n(.*?)(?=^## |\Z)", text, flags=re.M | re.S)
    return found.group(1).strip() if found else ""


def _changed_by(number: str) -> list[str]:
    return re.findall(r"^- \[ADR (\d{4})\]", _section(TEXT[number], "Later changes"), flags=re.M)


def test_there_are_enough_notes_and_the_numbers_have_no_gap():
    assert len(NOTES) >= 5  # the brief: "At least 5 decision notes (ADRs)"
    assert list(NOTES) == [f"{n:04d}" for n in range(1, len(NOTES) + 1)]
    assert len(list(ADR.glob("[0-9]*.md"))) == len(NOTES) + 1  # no number used twice; + the template


@pytest.mark.parametrize("number", NOTES)
def test_a_note_is_complete(number):
    text = TEXT[number]
    assert re.match(rf"# {number}\. \S", text)
    assert re.search(r"^- Status: (Proposed|Accepted|Superseded by \d{4})$", text, flags=re.M)
    dt.date.fromisoformat(re.search(r"^- Date: (\S{10})", text, flags=re.M).group(1))
    assert [s for s in SECTIONS if not _section(text, s)] == []
    assert not re.search(r"TODO[(:]|^- TODO|[Oo]pen question:", _section(text, "Decision"), flags=re.M)


def test_the_index_lists_every_note_with_its_status():
    assert list(ROWS) == list(NOTES)
    for number, (_, file, status, _) in ROWS.items():
        assert file == NOTES[number].name
        assert f"- Status: {status}\n" in TEXT[number], number


def test_the_index_says_which_notes_changed_later():
    assert {n: row[3] for n, row in ROWS.items()} == {n: ", ".join(_changed_by(n)) for n in NOTES}
    for number in NOTES:
        later = _changed_by(number)
        assert later == sorted(set(later)) and all(number < other for other in later), number
        # a heading without a readable line would hide a change from the index
        assert bool(later) == ("## Later changes" in TEXT[number]), number


@pytest.mark.parametrize("number", NOTES)
def test_links_in_a_note_lead_somewhere(number):
    links = [t for t in re.findall(r"\]\(([^)\s]+)\)", TEXT[number]) if not t.startswith("http")]
    assert [t for t in links if not _exists_with_this_case(ADR / t.partition("#")[0])] == []
    wrong = [(n, t) for n, t in re.findall(r"\[ADR (\d{4})\]\(([^)]+)\)", TEXT[number]) if t[:4] != n]
    assert wrong == []


def test_every_adr_number_in_the_repo_exists():
    files = [REPO / "README.md"]
    for folder in ("src", "sql", "scripts", "tests", "config", "Docs"):
        files += [
            p for p in (REPO / folder).rglob("*") if p.suffix in {".py", ".sql", ".ps1", ".yaml", ".md"}
        ]
    used = {n: p.name for p in files for n in re.findall(r"ADR (\d{4})", p.read_text(encoding="utf-8"))}
    assert len(used) > 30
    assert {n: where for n, where in used.items() if n not in NOTES} == {}
