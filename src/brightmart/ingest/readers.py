"""Read each source format into raw string tables.

Bronze keeps values exactly as delivered, so read everything as text
(dtype=str, keep_default_na=False) and let silver do the typing.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from brightmart.contracts import Contract


def read_raw(path: Path, contract: Contract) -> dict[str, pd.DataFrame]:
    """Return {table_or_sheet_name: DataFrame of strings}.

    TODO(you): implement per format.
      - csv:         pd.read_csv(path, dtype=str, keep_default_na=False)
      - xlsx:        one DataFrame per sheet (Products, Categories)
      - json_object: CRM file has a header {extract_type, extract_date, record_count}
                     and a nested customers[] list; return both tables ("header", "customers")
                     and flatten the objects in contract.nested_columns to "<object>.<field>"
                     (bronze names them <object>_<field>, ADR 0005)
      - json_array:  returns file is a flat list of objects
    Think about: encoding, a BOM, an unreadable/corrupt file (-> Rejected, not a crash).
    """
    raise NotImplementedError(f"Reader for format '{contract.format}' not written yet")
