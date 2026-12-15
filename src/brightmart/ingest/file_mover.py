"""Move processed files from Landing to Archive or Rejected (Task 10, ADR 0006).

A file keeps its sub-path: Landing\\pos_sales\\2026\\11\\28\\sales_20261128.csv goes to
Archive\\pos_sales\\2026\\11\\28\\sales_20261128.csv (or Rejected\\...). Files are moved, never copied,
deleted or overwritten.

If a file with the same name is already there (the same file dropped into the same day folder
again, or a corrected file sent under the old name), the newcomer gets a numbered name instead:
sales_20261128__2.csv, then __3, ... Both files are kept, the original is untouched, and the run
does not stop. The path the file really went to is returned, so the caller can log it.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from brightmart.paths import LandedFile, target_path

MAX_COPIES = 999  # a day folder with this many same-named files means something is badly wrong


class TargetExistsError(RuntimeError):
    """No free name was found (more than MAX_COPIES files of the same name)."""


def free_target(zone_root: Path, landed: LandedFile, also_free: tuple[str, ...] = ()) -> Path:
    """The path a landed file will get in zone_root: its own name if free, else name__2, name__3, ...

    also_free: suffixes of companion files that must be free too, e.g. (".reason.txt",) so a
    rejected file and its reason note always share a name.
    """
    wanted = target_path(zone_root, landed)
    for n in range(1, MAX_COPIES + 1):
        name = wanted.name if n == 1 else f"{wanted.stem}__{n}{wanted.suffix}"
        candidate = wanted.with_name(name)
        if not candidate.exists() and not any(candidate.with_name(name + s).exists() for s in also_free):
            return candidate
    raise TargetExistsError(f"{wanted} and {MAX_COPIES - 1} numbered copies already exist")


def move_file(landed: LandedFile, zone_root: Path, target: Path | None = None) -> Path:
    """Move a landed file into zone_root (Archive or Rejected) under the same sub-path.

    Never overwrites: a name already taken gets a number (see free_target). Returns the path the
    file now has. Pass target (from free_target) when a companion file must match the name.
    """
    target = target or free_target(zone_root, landed)
    if target.exists():  # only possible if a caller passes a target that is not free
        raise TargetExistsError(f"{target} already exists; refusing to overwrite")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(landed.path), str(target))  # a rename on the same drive: the file is never copied
    return target
