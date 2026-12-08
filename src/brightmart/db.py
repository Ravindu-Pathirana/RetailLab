"""SQL Server connection helper.

pyodbc is imported lazily so unit tests run on machines without an ODBC driver.
"""

from __future__ import annotations

from brightmart.config import Settings


def connection_string(settings: Settings, database: str | None = None) -> str:
    parts = [
        f"DRIVER={{{settings.sql_driver}}}",
        f"SERVER={settings.sql_server}",
        f"DATABASE={database or settings.sql_database}",
    ]
    if settings.sql_user:
        parts += [f"UID={settings.sql_user}", f"PWD={settings.sql_password or ''}"]
    else:
        parts.append("Trusted_Connection=yes")
    if settings.sql_trust_server_cert:
        parts.append("TrustServerCertificate=yes")
    return ";".join(parts) + ";"


def connect(settings: Settings, database: str | None = None):
    import pyodbc  # lazy on purpose

    return pyodbc.connect(connection_string(settings, database), autocommit=False)
