"""The Agent job script (scripts/create_agent_job.sql, Task 36), read by the unit and the e2e tests.

The script keeps its settings in DECLARE lines at the top (job name, repo, extra arguments, start time,
retries, enabled). The e2e test installs a copy of the SAME file under another name with its own values, so
what it proves is the script that is installed for real.
"""

from __future__ import annotations

import re
from pathlib import Path

JOB_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "create_agent_job.sql"
RUN_SCRIPT = JOB_SCRIPT.with_name("run_pipeline.ps1")

# DECLARE @name type = value;   (value is N'text' or a number)
_SETTING = re.compile(r"^DECLARE @(\w+)\s+[\w()]+\s+=\s+(N'(?:[^']|'')*'|\d+);", re.MULTILINE)


def job_settings(text: str | None = None) -> dict[str, str | int]:
    """The settings block of the script: {name: value}, text unquoted, numbers as int."""
    text = JOB_SCRIPT.read_text(encoding="utf-8") if text is None else text
    return {name: _unquote(value) for name, value in _SETTING.findall(text)}


def job_script(**values: str | int) -> str:
    """The script with some settings replaced, e.g. job_script(job_name="x", enabled=0)."""
    text = JOB_SCRIPT.read_text(encoding="utf-8")
    unknown = set(values) - set(job_settings(text))
    if unknown:
        raise KeyError(f"not a setting of {JOB_SCRIPT.name}: {sorted(unknown)}")

    def replace(match: re.Match) -> str:
        name = match.group(1)
        if name not in values:
            return match.group(0)
        value = values[name]
        literal = str(value) if isinstance(value, int) else "N'" + value.replace("'", "''") + "'"
        start, end = match.start(2) - match.start(0), match.end(2) - match.start(0)
        return match.group(0)[:start] + literal + match.group(0)[end:]

    return _SETTING.sub(replace, text)


def _unquote(value: str) -> str | int:
    return value[2:-1].replace("''", "'") if value.startswith("N'") else int(value)
