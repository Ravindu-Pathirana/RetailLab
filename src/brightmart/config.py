"""Settings come from environment variables (loaded from .env), never from code.

See docs/adr/0002-data-root-as-setting.md.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]


class SettingsError(RuntimeError):
    """Raised when a required setting is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    data_root: Path
    sql_server: str
    sql_database: str
    sql_driver: str
    sql_user: str | None
    sql_password: str | None
    sql_trust_server_cert: bool
    test_sql_database: str
    smtp_host: str
    smtp_port: int
    smtp_user: str | None
    smtp_password: str | None
    alert_from: str
    alert_to: str
    log_dir: Path
    log_level: str
    dq_score_alert_threshold: float

    @property
    def landing(self) -> Path:
        return self.data_root / "Landing"

    @property
    def archive(self) -> Path:
        return self.data_root / "Archive"

    @property
    def rejected(self) -> Path:
        return self.data_root / "Rejected"


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise SettingsError(f"Setting {name} is missing. Copy .env.example to .env and set it.")
    return value


def load_settings(env_file: Path | None = None) -> Settings:
    """Read settings from the environment, after loading .env if it exists.

    Real environment variables win over .env (useful for the SQL Agent job and CI).
    """
    load_dotenv(env_file or REPO_ROOT / ".env", override=False)

    return Settings(
        data_root=Path(_required("DATA_ROOT")),
        sql_server=os.getenv("SQL_SERVER", "localhost"),
        sql_database=os.getenv("SQL_DATABASE", "RetailDW"),
        sql_driver=os.getenv("SQL_DRIVER", "ODBC Driver 18 for SQL Server"),
        sql_user=os.getenv("SQL_USER") or None,
        sql_password=os.getenv("SQL_PASSWORD") or None,
        sql_trust_server_cert=os.getenv("SQL_TRUST_SERVER_CERT", "yes").lower() in {"yes", "true", "1"},
        test_sql_database=os.getenv("TEST_SQL_DATABASE", "RetailDW_Test"),
        smtp_host=os.getenv("SMTP_HOST", "localhost"),
        smtp_port=int(os.getenv("SMTP_PORT", "25")),
        smtp_user=os.getenv("SMTP_USER") or None,
        smtp_password=os.getenv("SMTP_PASSWORD") or None,
        alert_from=os.getenv("ALERT_FROM", "pipeline@brightmart.local"),
        alert_to=os.getenv("ALERT_TO", ""),
        log_dir=Path(os.getenv("LOG_DIR", "logs")),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        dq_score_alert_threshold=float(os.getenv("DQ_SCORE_ALERT_THRESHOLD", "0.95")),
    )
