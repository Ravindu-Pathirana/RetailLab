"""Static checks on sql/: every script is safe to run twice, and nothing is left out of the build.

build_database.ps1 runs every script on every build, so a CREATE without a guard fails the second
time. These checks need no SQL Server, so they run in CI on every push.
"""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SQL_DIR = REPO / "sql"
BUILD_SCRIPT = REPO / "scripts" / "build_database.ps1"
SQL_FILES = sorted(SQL_DIR.rglob("*.sql"))

NAME = r"([\w\.\[\]]+)"
CREATE_TABLE = re.compile(rf"\bCREATE\s+TABLE\s+{NAME}", re.I)
CREATE_INDEX = re.compile(
    rf"\bCREATE\s+(?:UNIQUE\s+)?(?:(?:NON)?CLUSTERED\s+)?(?:COLUMNSTORE\s+)?INDEX\s+{NAME}", re.I
)
CREATE_MODULE = re.compile(r"\bCREATE\s+(?!OR\s+ALTER\b)(VIEW|PROC|PROCEDURE|FUNCTION|TRIGGER)\b", re.I)


def _code_lines(path: Path) -> list[str]:
    """The script's lines with comments blanked out (line numbers are kept)."""
    text = re.sub(
        r"/\*.*?\*/", lambda m: "\n" * m.group().count("\n"), path.read_text(encoding="utf-8"), flags=re.S
    )
    return [line.split("--", 1)[0] for line in text.splitlines()]


def _guard_before(lines: list[str], index: int) -> str:
    """The statement's own line up to CREATE, plus the nearest non-blank line above it."""
    for above in reversed(lines[:index]):
        if above.strip():
            return above + " " + lines[index]
    return lines[index]


def _bare(name: str) -> str:
    return name.replace("[", "").replace("]", "").lower()


def _rel(path: Path) -> str:
    return path.relative_to(REPO).as_posix()


@pytest.mark.parametrize("path", SQL_FILES, ids=_rel)
def test_every_create_is_rerunnable(path: Path):
    lines = _code_lines(path)
    problems = []
    for i, line in enumerate(lines):
        if m := CREATE_TABLE.search(line):
            guard = _guard_before(lines, i)
            if not re.search(
                rf"OBJECT_ID\(\s*N?'{re.escape(_bare(m.group(1)))}'\s*\)\s+IS\s+NULL", _bare(guard), re.I
            ):
                problems.append(f"line {i + 1}: CREATE TABLE {m.group(1)} needs IF OBJECT_ID(N'...') IS NULL")
        if m := CREATE_INDEX.search(line):
            guard = _guard_before(lines, i)
            if not re.search(rf"name\s*=\s*N?'{re.escape(_bare(m.group(1)))}'", _bare(guard), re.I):
                problems.append(
                    f"line {i + 1}: CREATE INDEX {m.group(1)} needs IF NOT EXISTS (... sys.indexes ...)"
                )
        if CREATE_MODULE.search(line):
            problems.append(f"line {i + 1}: use CREATE OR ALTER")
        if re.search(r"\bCREATE\s+SCHEMA\b", line, re.I) and "SCHEMA_ID" not in line.upper():
            problems.append(f"line {i + 1}: CREATE SCHEMA needs IF SCHEMA_ID(...) IS NULL")
        if re.search(r"\bCREATE\s+DATABASE\b", line, re.I) and "DB_ID(" not in "".join(lines).upper():
            problems.append(f"line {i + 1}: CREATE DATABASE needs IF DB_ID(...) IS NULL")
    assert not problems, "\n".join(problems)


def test_build_script_covers_every_sql_folder():
    folders = re.search(r"\$folders\s*=\s*@\(([^)]*)\)", BUILD_SCRIPT.read_text(encoding="utf-8"))
    assert folders, "could not find $folders in build_database.ps1"
    built = set(re.findall(r'"([^"]+)"', folders.group(1)))
    on_disk = {p.parent.relative_to(SQL_DIR).as_posix() for p in SQL_FILES}
    assert on_disk <= built, f"folders never built: {sorted(on_disk - built)}"


@pytest.mark.parametrize("path", SQL_FILES, ids=_rel)
def test_text_in_temporary_tables_uses_the_databases_collation(path: Path):
    """CREATE TABLE #x takes the SERVER's collation; joined to a normal table it fails (error 468) on a server
    with another default than the database (Task 58, ADR 0048)."""
    text = "\n".join(_code_lines(path))
    problems = []
    for m in re.finditer(r"\bCREATE\s+TABLE\s+(#\w+)\s*\((.*?)\)\s*;", text, re.I | re.S):
        for line in m.group(2).splitlines():
            if re.search(r"\b(n?(var)?char|n?text|sysname)\b", line, re.I) and not re.search(
                r"\bCOLLATE\s+(DATABASE_DEFAULT|\w+_BIN2)\b", line, re.I
            ):
                problems.append(f"{m.group(1)}: '{' '.join(line.split())}' needs COLLATE DATABASE_DEFAULT")
    assert not problems, "\n".join(problems)


def test_both_scripts_that_create_the_database_give_it_the_same_collation():
    build = (SQL_DIR / "00_setup" / "000_create_database.sql").read_text(encoding="utf-8")
    setup = (REPO / "scripts" / "setup_env.ps1").read_text(encoding="utf-8")
    found = [re.findall(r"\bCOLLATE (\w+)", text) for text in (build, setup)]
    assert found[0] == found[1] == ["SQL_Latin1_General_CP1_CI_AS"]


def test_audit_schema_has_every_table_the_brief_needs():
    """Brief 3.2-3.4 and 5.2: runs, files, steps, row counts, errors, rejected rows, reconciliation,
    scores."""
    created = set()
    for path in (SQL_DIR / "audit").glob("*.sql"):
        created |= {_bare(m.group(1)) for line in _code_lines(path) for m in CREATE_TABLE.finditer(line)}
    expected = {
        "audit.etl_run",
        "audit.step_log",
        "audit.file_log",
        "audit.dq_error",
        "audit.reconciliation",
        "audit.silver_load",
        "audit.dq_score",
        "audit.watermark",
    }
    assert expected <= created, f"missing: {sorted(expected - created)}"
