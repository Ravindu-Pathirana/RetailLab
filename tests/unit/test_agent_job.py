"""The daily SQL Server Agent job (Task 36, brief 5.1): what scripts/create_agent_job.sql installs and what
scripts/run_pipeline.ps1 runs, checked as text in CI. tests/e2e/test_agent_job.py installs the same script and
starts the job against the test database.
"""

from __future__ import annotations

import re

import pytest

from tests.agent_job import JOB_SCRIPT, RUN_SCRIPT, job_script, job_settings

SQL = JOB_SCRIPT.read_text(encoding="utf-8")
PS1 = RUN_SCRIPT.read_text(encoding="utf-8")


def _arg(name: str) -> str:
    """The value passed to a named procedure argument, e.g. _arg('freq_type') -> '4'."""
    (value,) = re.findall(rf"@{name}\s*=\s*([^,;\s]+)", SQL)
    return value


def test_the_job_starts_at_06_15_every_day():
    assert job_settings()["start_time"] == 61500  # HHMMSS
    assert _arg("freq_type") == "4" and _arg("freq_interval") == "1"  # daily, every day
    assert _arg("active_start_time") == "@start_time"


def test_the_job_is_enabled_and_owned_by_sa():
    # Agent cannot look up the laptop's Azure AD login (error 15404): the owner must be sa
    assert job_settings()["enabled"] == 1
    assert _arg("owner_login_name") == "N'sa'"


def test_one_cmdexec_step_runs_the_wrapper_and_fails_on_a_non_zero_exit():
    assert SQL.count("sp_add_jobstep") == 1
    assert _arg("subsystem") == "N'CmdExec'" and _arg("cmdexec_success_code") == "0"
    assert _arg("on_fail_action") == "2"  # quit reporting failure
    assert "-ExecutionPolicy Bypass -File" in SQL and r"\scripts\run_pipeline.ps1" in SQL
    assert job_settings()["repo"] == "C:\\RetailLab"


def test_a_failed_run_is_retried_once_and_still_finishes_before_07_00():
    settings = job_settings()
    assert settings["retry_attempts"] == 1 and settings["retry_minutes"] == 10
    # 06:15 + a run + 10 minutes + a run: a daily run takes about a second, Day 0 about 30 s
    assert 6 * 60 + 15 + settings["retry_attempts"] * (settings["retry_minutes"] + 1) < 7 * 60


def test_the_script_is_one_rerunnable_batch():
    # the e2e test runs it as one batch
    assert not re.search(r"^\s*GO\s*$", SQL, re.MULTILINE | re.IGNORECASE)
    # the job is dropped before it is created, so running the file twice leaves one job and one schedule
    assert SQL.index("sp_delete_job") < SQL.index("sp_add_job\n")
    assert "@delete_unused_schedule = 1" in SQL
    assert "BEGIN TRANSACTION" in SQL and "COMMIT" in SQL


def test_the_wrapper_runs_yesterday_with_catch_up_as_agent():
    assert '(Get-Date).AddDays(-1).ToString("yyyy-MM-dd")' in PS1
    assert "-m brightmart run --as-of $AsOf --catch-up --trigger AGENT" in PS1
    assert "exit $code" in PS1  # the job step's result is the pipeline's exit code
    # Windows PowerShell 5.1 turns each stderr line of python into an error record: 'Stop' would end it
    run_line = PS1.index("& $python -m brightmart run")
    assert PS1.rindex('$ErrorActionPreference = "Continue"', 0, run_line) > PS1.rfind('= "Stop"', 0, run_line)


def test_job_script_replaces_only_the_settings_asked_for():
    text = job_script(job_name="BrightMart e2e's job", enabled=0, script_args="-AsOf 2026-11-28")
    settings = job_settings(text)
    assert settings["job_name"] == "BrightMart e2e's job" and settings["enabled"] == 0
    assert settings["script_args"] == "-AsOf 2026-11-28" and settings["start_time"] == 61500
    assert "N'BrightMart e2e''s job'" in text
    with pytest.raises(KeyError, match="owner"):
        job_script(owner="me")
