from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def data_root(tmp_path: Path) -> Path:
    """A throwaway Landing/Archive/Rejected tree."""
    for zone in ("Landing", "Archive", "Rejected"):
        (tmp_path / zone).mkdir()
    return tmp_path


@pytest.fixture
def env(monkeypatch, data_root: Path) -> Path:
    """Point settings at the temporary data root, ignoring any real .env."""
    monkeypatch.setenv("DATA_ROOT", str(data_root))
    # no alert e-mails from tests (an empty value still wins over .env); alert tests set their own
    monkeypatch.setenv("ALERT_TO", "")
    return data_root


def drop_file(data_root: Path, source: str, yyyymmdd: str, name: str, content: str = "") -> Path:
    folder = data_root / "Landing" / source / yyyymmdd[:4] / yyyymmdd[4:6] / yyyymmdd[6:]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(content, encoding="utf-8")
    return path
