"""Orchestrates one run for one business date.

Steps (each logged in audit.step_log; a failed step should not stop independent steps):
  1. discover files in Landing for --as-of
  2. per file: check name -> read -> check columns -> load bronze -> move
  3. silver:   EXEC silver.usp_load_<source> for the files just loaded
  4. gold:     EXEC gold.usp_load_dimensions, gold.usp_load_facts
  5. dq:       compute scores and reconciliation, alert if below threshold
"""

from __future__ import annotations

import logging
from datetime import date

from brightmart.config import Settings
from brightmart.contracts import load_contracts
from brightmart.ingest.validate import check_file_name
from brightmart.paths import find_landed_files

log = logging.getLogger(__name__)


def plan(settings: Settings, as_of: date, sources: list[str] | None = None) -> list[dict]:
    """List the files a run would process, with the file-name check. Touches nothing."""
    contracts = load_contracts()
    selected = sources or sorted(contracts)
    rows = []
    for landed in find_landed_files(settings.landing, as_of, selected):
        check = check_file_name(landed, contracts[landed.source])
        rows.append(
            {
                "source": landed.source,
                "file": landed.path.name,
                "name_ok": check.ok,
                "reason": check.reason,
            }
        )
    return rows


def run(settings: Settings, as_of: date, sources: list[str] | None = None) -> int:
    """Run the pipeline for one business date. Returns a process exit code."""
    log.info("Run for as-of %s (data root %s)", as_of, settings.data_root)
    raise NotImplementedError("The load steps are yours to build. Start with --dry-run.")
