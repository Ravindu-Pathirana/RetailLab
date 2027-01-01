"""scripts/build_database.ps1 with a stand-in for sqlcmd: the sign-in, the order, and stopping at an error.

The stand-in writes down how it was called, so this needs no SQL Server and runs in CI (Task 58, brief 8.4).
The real build is in tests/e2e/test_rebuild.py.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BUILD = REPO / "scripts" / "build_database.ps1"
POWERSHELL = shutil.which("powershell")

pytestmark = pytest.mark.skipif(POWERSHELL is None, reason="Windows PowerShell only")

# One line per call: the password it can see, then its arguments. Fails on the script named in FAIL_ON.
FAKE_SQLCMD = """@echo off
>>"%SQLCMD_LOG%" echo [%SQLCMDPASSWORD%] %*
if "%FAIL_ON%"=="" exit /b 0
echo %* | find "%FAIL_ON%" >nul && exit /b 1
exit /b 0
"""


@pytest.fixture
def build(tmp_path):
    (tmp_path / "sqlcmd.cmd").write_text(FAKE_SQLCMD, encoding="ascii")
    log = tmp_path / "calls.txt"

    def run(*args: str, sqlcmd: bool = True, **env: str) -> tuple[subprocess.CompletedProcess, list[str]]:
        system = Path(os.environ["SystemRoot"]) / "System32"  # find.exe; no real sqlcmd in it
        path = f"{tmp_path};{system}" if sqlcmd else str(system)
        full = {k: v for k, v in os.environ.items() if k.upper() not in ("PATH", "SQLCMDPASSWORD")}
        done = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(BUILD), *args],
            capture_output=True,
            text=True,
            env={**full, "PATH": path, "SQLCMD_LOG": str(log), **env},
            timeout=120,
        )  # fmt: skip
        return done, log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    return run


def _scripts_in_order() -> list[str]:
    folders = ["00_setup", "audit", "bronze", "silver", "gold"]
    return [p.name for f in folders for p in sorted((REPO / "sql" / f).glob("*.sql"))]


def test_every_script_runs_once_in_order_with_windows_sign_in(build):
    done, calls = build("-Server", "srv1", "-Database", "NewDW")
    assert done.returncode == 0, done.stderr
    assert [line.replace('"', "").rsplit("\\", 1)[1].strip() for line in calls] == _scripts_in_order()
    assert all("-S srv1 -E -C -I -b" in line for line in calls)
    assert "-d master" in calls[0] and "DatabaseName=NewDW" in calls[0]
    assert all("-d NewDW" in line for line in calls[1:])


def test_a_sql_login_is_used_and_its_password_is_never_an_argument(build):
    done, calls = build("-Server", "srv1", "-User", "builder", SQLCMDPASSWORD="Secret-1")
    assert done.returncode == 0, done.stderr
    assert len(calls) == len(_scripts_in_order())
    for line in calls:
        password, arguments = line.split("] ", 1)
        assert password == "[Secret-1"
        assert "-U builder" in arguments and "-E" not in arguments.split()
        assert "Secret-1" not in arguments
    assert "Secret-1" not in done.stdout + done.stderr


def test_the_build_stops_at_the_first_script_that_fails(build):
    done, calls = build(FAIL_ON="100_")
    assert done.returncode != 0
    assert "100_" in calls[-1]
    assert "Done." not in done.stdout


def test_a_database_that_cannot_be_created_says_what_to_check(build):
    done, calls = build("-Database", "NewDW", FAIL_ON="000_create_database")
    assert done.returncode != 0 and len(calls) == 1
    assert "Could not create NewDW" in done.stderr


def test_a_missing_sqlcmd_says_how_to_install_it(build):
    done, calls = build(sqlcmd=False)
    assert done.returncode != 0 and calls == []
    assert "winget install Microsoft.Sqlcmd" in done.stderr
