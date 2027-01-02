"""The demo script Docs/demo.md is performed, command by command (Task 59, brief: 30-minute final demo).

Every PowerShell block of the page from the preparation to the Power BI part runs in ONE PowerShell window, as
on the day itself, with the real dataset. Only the names of the database and the folders are replaced. So a
command that no longer works, or a result the page promises and the pipeline does not give, fails here.

Run locally (SQL Server and the dataset needed, not in CI): pytest -m e2e tests/e2e/test_demo.py   (~1-2 min)
"""

from __future__ import annotations

import os
import re
import subprocess

import pytest

from brightmart.config import load_settings
from brightmart.db import connect
from tests.e2e.conftest import copy_dataset, needs_dataset
from tests.unit.test_demo import REPO, blocks_of, section

pytestmark = [pytest.mark.e2e, needs_dataset]

DATABASE = "RetailDW_DemoTest"


def _drop() -> None:
    conn = connect(load_settings(), "master")
    conn.autocommit = True
    try:
        conn.execute(
            f"IF DB_ID('{DATABASE}') IS NOT NULL BEGIN ALTER DATABASE [{DATABASE}] SET SINGLE_USER "
            f"WITH ROLLBACK IMMEDIATE; DROP DATABASE [{DATABASE}]; END"
        )
    finally:
        conn.close()


def perform(tmp_path) -> list[str]:
    """What each block printed, in the order of the page."""
    copy_dataset(tmp_path / "original")
    blocks = blocks_of(section("Before the audience comes"))[1:]  # without the mail window
    blocks += blocks_of(section("2. Run it")) + blocks_of(section("3. Break it and recover"))
    script = "\n".join(f'"@@@"\n{b}' for b in blocks)
    for old, new in (
        ("RetailDW_Demo", DATABASE),
        (r"C:\RetailLab\logs\demo", str(tmp_path / "demo")),
        (r"C:\RetailLab\data_original", str(tmp_path / "original")),
        (r"Set-Location C:\RetailLab", f"Set-Location '{REPO}'"),
    ):
        assert old in script, old
        script = script.replace(old, new)
    file = tmp_path / "demo.ps1"
    file.write_text(script, encoding="utf-8-sig")
    done = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
        env={**os.environ, "ALERT_TO": ""},  # no e-mails; the alerts are still printed
    )
    print(done.stdout, done.stderr)  # shown when the test fails
    return done.stdout.split("@@@")[1:]


def test_every_command_of_the_demo_gives_what_the_page_says(env, tmp_path):
    assert DATABASE not in (load_settings().sql_database, load_settings().test_sql_database)
    _drop()
    try:
        said = perform(tmp_path)
    finally:
        _drop()
    setup, files, day_0, day_1, rejected, locked, freed, killed, recovered, resent, rest = said

    assert setup.strip() == ""
    assert files.count(" ok: ") == 28 and "REJECT" not in files
    assert "5 files: 5 LOADED (174,285 rows)" in day_0 and "exit code 0" in day_0
    assert "3 files: 3 LOADED (411 rows)" in day_1 and "exit code 0" in day_1
    assert "alert DQ_SCORE_LOW" in day_1
    assert "returns|RETURN_DATE_INVALID|1|yesterday" in rejected
    balance = re.findall(r"^(?:crm_customers|pos_sales|returns)\|[\d|]+\|(\d)\s*$", rejected, flags=re.M)
    assert balance == ["1", "1", "1"]  # is_balanced of every source

    assert "exit code 1" in locked and "PermissionError" in locked and "alert RUN_FAILED" in locked
    assert locked.count("   LOADED ") == 3 and len(re.findall(r"   SKIPPED +\w+ .*waits for", locked)) == 5
    assert not re.search(r"SKIPPED +gold dim_product", locked)  # products go all the way to gold
    assert "exit code 0" in freed and "1 file: 1 LOADED (245 rows)" in freed

    assert "exit code 9" in killed and re.search(r"2026-11-30\|RUNNING", killed)
    assert "exit code 0" in recovered and re.search(r"2026-11-30\|SUCCEEDED", recovered)
    assert re.search(r"2026-11-30\|FAILED\|Abandoned", recovered)
    assert "SKIPPED_DUPLICATE pos_sales" in resent and "exit code 0" in resent

    assert rest.count(" SUCCEEDED: ") == 4
    assert "28 files, 176,954 bronze rows: all counts match" in rest and "exit code 0" in rest
    assert "166865|4980576.86" in rest
