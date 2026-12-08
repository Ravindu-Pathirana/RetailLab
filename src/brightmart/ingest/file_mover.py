"""Move processed files to Archive or Rejected. Files are moved, never deleted or overwritten."""

from __future__ import annotations

import shutil
from pathlib import Path

from brightmart.paths import LandedFile, target_path


class TargetExistsError(RuntimeError):
    pass


def move_file(landed: LandedFile, zone_root: Path) -> Path:
    """Move a landed file into zone_root (Archive or Rejected) under the same sub-path.

    Refuses to overwrite. TODO(you): decide what should happen when the target exists
    (e.g. a reprocessed file): add a suffix? fail the file? Record the decision in an ADR.
    """
    target = target_path(zone_root, landed)
    if target.exists():
        raise TargetExistsError(f"{target} already exists; refusing to overwrite")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(landed.path), str(target))
    return target
