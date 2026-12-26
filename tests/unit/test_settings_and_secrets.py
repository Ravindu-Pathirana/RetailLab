"""Settings and secrets (issue #63, brief 8.1 and 8.2).

Every setting the code reads must be documented in .env.example, and every line in .env.example
must be read by the code, so the two cannot drift. Secrets stay out of Git.
"""

from __future__ import annotations

import re
import subprocess

import pytest

from brightmart import alerts
from brightmart.config import REPO_ROOT, load_settings

CONFIG_PY = REPO_ROOT / "src" / "brightmart" / "config.py"
# the settings module, plus the scripts that read a setting of their own (the benchmark's database)
CODE_READING_SETTINGS = [CONFIG_PY, *sorted((REPO_ROOT / "scripts").glob("*.py"))]
ENV_EXAMPLE = REPO_ROOT / ".env.example"


def _keys_read_by_code() -> set[str]:
    text = "\n".join(p.read_text(encoding="utf-8") for p in CODE_READING_SETTINGS)
    return set(re.findall(r'(?:getenv|_required)\(\s*"([A-Z0-9_]+)"', text))


def _keys_in_env_example() -> set[str]:
    return set(re.findall(r"^([A-Z0-9_]+)=", ENV_EXAMPLE.read_text(encoding="utf-8"), re.M))


def test_env_example_and_code_list_the_same_settings():
    assert _keys_in_env_example() == _keys_read_by_code()


def test_env_example_contains_no_secrets():
    values = dict(re.findall(r"^([A-Z0-9_]+)=(.*)$", ENV_EXAMPLE.read_text(encoding="utf-8"), re.M))
    for key in ("SQL_PASSWORD", "SMTP_PASSWORD"):
        assert values[key].strip() == "", f"{key} must be empty in .env.example"


def test_dot_env_is_git_ignored():
    result = subprocess.run(["git", "check-ignore", "-q", ".env"], cwd=REPO_ROOT, capture_output=True)
    if result.returncode == 128:
        pytest.skip("not a git checkout")
    assert result.returncode == 0, ".env is not git-ignored"


def test_optional_settings_are_read(env, monkeypatch, tmp_path):
    monkeypatch.setenv("TEST_SQL_DATABASE", "MyTestDb")
    monkeypatch.setenv("SMTP_USER", "pipeline")
    monkeypatch.setenv("SMTP_PASSWORD", "secret")
    s = load_settings(env_file=tmp_path / "none.env")
    assert (s.test_sql_database, s.smtp_user, s.smtp_password) == ("MyTestDb", "pipeline", "secret")


def test_empty_smtp_user_means_no_login(env, monkeypatch, tmp_path):
    for key in ("SMTP_USER", "SMTP_PASSWORD", "TEST_SQL_DATABASE"):
        monkeypatch.delenv(key, raising=False)
    s = load_settings(env_file=tmp_path / "none.env")
    assert s.smtp_user is None and s.smtp_password is None
    assert s.test_sql_database == "RetailDW_Test"


class _FakeSMTP:
    instances: list[_FakeSMTP] = []

    def __init__(self, host, port, timeout):
        self.host, self.port, self.calls = host, port, []
        _FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(("login", user, password))

    def send_message(self, msg):
        self.calls.append(("send", msg["Subject"]))


@pytest.mark.parametrize(("user", "expect_login"), [("", False), ("pipeline", True)])
def test_alert_logs_in_only_when_smtp_user_is_set(env, monkeypatch, tmp_path, user, expect_login):
    monkeypatch.setenv("SMTP_USER", user)
    monkeypatch.setenv("SMTP_PASSWORD", "pw" if user else "")
    monkeypatch.setattr(alerts.smtplib, "SMTP", _FakeSMTP)
    _FakeSMTP.instances.clear()

    alerts.send_alert(load_settings(env_file=tmp_path / "none.env"), "Run failed", "details")

    calls = _FakeSMTP.instances[0].calls
    assert calls[-1] == ("send", "[BrightMart pipeline] Run failed")
    assert (("login", "pipeline", "pw") in calls) is expect_login
