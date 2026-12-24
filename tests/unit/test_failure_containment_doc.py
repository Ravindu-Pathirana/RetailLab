"""Docs/failure_containment.md shows what each step needs (brief 5.4, ADR 0033): keep it equal to the code."""

from __future__ import annotations

import re
from pathlib import Path

from brightmart.transform import NEEDS

DOC = (Path(__file__).resolve().parents[2] / "Docs" / "failure_containment.md").read_text(encoding="utf-8")


def _needs_table() -> dict[str, list[str]]:
    section = DOC.split("## What each step needs", 1)[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\| `([^`]+)` \| (.+) \|$", section, flags=re.MULTILINE)
    return {step: re.findall(r"`([^`]+)`", needs) for step, needs in rows}


def test_the_doc_lists_exactly_what_each_step_needs():
    assert _needs_table() == NEEDS


def test_the_doc_links_its_adr():
    assert "adr/0033-failure-containment.md" in DOC
    assert (Path(__file__).resolve().parents[2] / "Docs" / "adr" / "0033-failure-containment.md").exists()
