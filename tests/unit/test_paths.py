from datetime import date

from brightmart.paths import find_landed_files
from tests.conftest import drop_file


def test_only_files_for_the_as_of_date_are_found(data_root):
    drop_file(data_root, "pos_sales", "20261128", "sales_20261128.csv")
    drop_file(data_root, "pos_sales", "20261129", "sales_20261129.csv")
    drop_file(data_root, "returns", "20261128", "returns_20261128.json")

    found = find_landed_files(data_root / "Landing", date(2026, 11, 28), ["pos_sales", "returns"])

    assert [(f.source, f.path.name) for f in found] == [
        ("pos_sales", "sales_20261128.csv"),
        ("returns", "returns_20261128.json"),
    ]
