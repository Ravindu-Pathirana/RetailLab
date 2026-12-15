"""Landing / Archive / Rejected path helpers.

Layout (from the brief):  {zone}\\{source}\\{yyyy}\\{mm}\\{dd}\\{file}
The folder date is the landing (business) date.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path


@dataclass(frozen=True)
class LandedFile:
    source: str
    landing_date: date
    path: Path

    @property
    def relative_path(self) -> Path:
        """Sub-path below the zone folder, reused for Archive and Rejected."""
        return Path(
            self.source,
            f"{self.landing_date:%Y}",
            f"{self.landing_date:%m}",
            f"{self.landing_date:%d}",
            self.path.name,
        )


def day_folder(zone_root: Path, source: str, as_of: date) -> Path:
    return zone_root / source / f"{as_of:%Y}" / f"{as_of:%m}" / f"{as_of:%d}"


def find_landed_files(landing_root: Path, as_of: date, sources: list[str]) -> list[LandedFile]:
    """Files waiting in Landing for one business date, for the given sources."""
    found: list[LandedFile] = []
    for source in sources:
        folder = day_folder(landing_root, source, as_of)
        if not folder.is_dir():
            continue
        for path in sorted(p for p in folder.iterdir() if p.is_file()):
            found.append(LandedFile(source=source, landing_date=as_of, path=path))
    return found


def target_path(zone_root: Path, landed: LandedFile) -> Path:
    """Where a landed file goes in Archive or Rejected (same sub-path)."""
    return zone_root / landed.relative_path


def landing_dates(landing_root: Path, sources: list[str]) -> list[date]:
    """Every business date that has at least one file waiting in Landing, oldest first.

    Looks for {source}\\{yyyy}\\{mm}\\{dd} folders; a folder whose name is not a real date
    (e.g. 2026\\11\\31 or 'old') is not a landing date and is ignored.
    """
    dates: set[date] = set()
    for source in sources:
        for day in (landing_root / source).glob("*/*/*"):
            if not day.is_dir() or not any(p.is_file() for p in day.iterdir()):
                continue
            yyyy, mm, dd = day.parent.parent.name, day.parent.name, day.name
            if not (len(yyyy) == 4 and len(mm) == 2 and len(dd) == 2):
                continue
            try:
                dates.add(date(int(yyyy), int(mm), int(dd)))
            except ValueError:
                continue
    return sorted(dates)
