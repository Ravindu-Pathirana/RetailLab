"""Generate a large (~0.5 million sales lines) version of the BrightMart dataset.

Requirements from the brief:
  * same five sources, columns and Landing folder layout as the provided data
  * repeatable: same inputs -> byte-identical files (fixed seed, stable ordering,
    no timestamps of "now", fixed float formatting)
  * the same kinds of data-quality problems, in similar proportions (profile the real
    data first and put the measured rates in a config dict below)

Usage:
    python scripts/generate_large_dataset.py --out C:\\BrightMart\\data_large --sales-lines 500000 --seed 42
"""

from __future__ import annotations

import argparse
import random
from pathlib import Path

# TODO(you): fill these in from profiling the provided dataset.
DQ_RATES = {
    "exact_duplicate": 0.0,
    "missing_customer_walk_in": 0.0,
    "missing_quantity_or_price": 0.0,
    "currency_formatted_price": 0.0,
    "negative_quantity": 0.0,
    "bad_date": 0.0,
    "alt_date_format": 0.0,
    "casing_and_spaces": 0.0,
    "orphan_product_or_store": 0.0,
    "late_arriving_order": 0.0,
    "correction_resent": 0.0,
}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--out", type=Path, required=True, help="Output data root (gets a Landing folder)")
    p.add_argument("--sales-lines", type=int, default=500_000)
    p.add_argument("--seed", type=int, default=42)
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    rng = random.Random(args.seed)  # use only this rng, never the global random module
    _ = rng
    raise NotImplementedError("Generator not written yet; see the docstring for the requirements.")


if __name__ == "__main__":
    raise SystemExit(main())
