from pathlib import Path

import pytest

from brightmart.config import SettingsError, load_settings


def test_data_root_comes_from_environment(env, tmp_path):
    settings = load_settings(env_file=tmp_path / "does-not-exist.env")
    assert settings.data_root == env
    assert settings.landing == env / "Landing"
    assert settings.archive == env / "Archive"
    assert settings.rejected == env / "Rejected"


def test_missing_data_root_is_a_clear_error(monkeypatch, tmp_path):
    monkeypatch.delenv("DATA_ROOT", raising=False)
    with pytest.raises(SettingsError, match="DATA_ROOT"):
        load_settings(env_file=tmp_path / "does-not-exist.env")


def test_env_file_is_read(monkeypatch, tmp_path):
    monkeypatch.delenv("DATA_ROOT", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("DATA_ROOT=/somewhere/data\n", encoding="utf-8")
    assert load_settings(env_file=env_file).data_root == Path("/somewhere/data")
