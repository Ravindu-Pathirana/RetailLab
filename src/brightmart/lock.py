"""Prevent overlapping runs.

TODO(you): choose a mechanism and write an ADR. Options to compare:
  - sp_getapplock in SQL Server (released automatically if the session dies)
  - a lock file in LOG_DIR (simple, but stale after a crash)
  - a RUNNING row in audit.etl_run (needs stale-run detection)
"""

from __future__ import annotations

from contextlib import contextmanager


class RunAlreadyActiveError(RuntimeError):
    pass


@contextmanager
def pipeline_lock(conn):
    raise NotImplementedError
    yield  # pragma: no cover
