from datetime import date

import pytest

from brightmart.ingest.file_mover import TargetExistsError, move_file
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


def test_move_keeps_sub_path_and_never_overwrites(data_root):
    drop_file(data_root, "pos_sales", "20261128", "sales_20261128.csv", "a")
    [landed] = find_landed_files(data_root / "Landing", date(2026, 11, 28), ["pos_sales"])

    target = move_file(landed, data_root / "Archive")

    assert target == data_root / "Archive/pos_sales/2026/11/28/sales_20261128.csv"
    assert target.read_text() == "a"
    assert not landed.path.exists()

    drop_file(data_root, "pos_sales", "20261128", "sales_20261128.csv", "b")
    [again] = find_landed_files(data_root / "Landing", date(2026, 11, 28), ["pos_sales"])
    with pytest.raises(TargetExistsError):
        move_file(again, data_root / "Archive")
    assert target.read_text() == "a"
