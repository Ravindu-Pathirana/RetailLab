"""File mover (Task 10, ADR 0006): same sub-path, moved not copied, never overwrite or delete."""

from __future__ import annotations

from datetime import date

import pytest

from brightmart.ingest import file_mover
from brightmart.ingest.file_mover import TargetExistsError, free_target, move_file
from brightmart.paths import LandedFile, find_landed_files
from tests.conftest import drop_file


def _land(
    data_root, name="sales_20261128.csv", content="a", source="pos_sales", day="20261128"
) -> LandedFile:
    drop_file(data_root, source, day, name, content)
    [landed] = [
        f
        for f in find_landed_files(data_root / "Landing", date.fromisoformat(day), [source])
        if f.path.name == name
    ]
    return landed


@pytest.mark.parametrize("zone", ["Archive", "Rejected"])
def test_move_keeps_the_sub_path_and_the_bytes(data_root, zone):
    landed = _land(data_root, content="order_id\nO1\n")

    target = move_file(landed, data_root / zone)

    assert target == data_root / zone / "pos_sales" / "2026" / "11" / "28" / "sales_20261128.csv"
    assert target.read_text(encoding="utf-8") == "order_id\nO1\n"
    assert not landed.path.exists()  # moved, not copied


def test_same_name_again_gets_a_number_and_the_original_is_untouched(data_root):
    first = move_file(_land(data_root, content="first"), data_root / "Archive")
    second = move_file(_land(data_root, content="second"), data_root / "Archive")
    third = move_file(_land(data_root, content="third"), data_root / "Archive")

    assert [p.name for p in (first, second, third)] == [
        "sales_20261128.csv",
        "sales_20261128__2.csv",
        "sales_20261128__3.csv",
    ]
    assert [p.read_text(encoding="utf-8") for p in (first, second, third)] == ["first", "second", "third"]
    assert list((data_root / "Landing").rglob("*.csv")) == []


def test_numbering_keeps_the_extension_so_the_file_still_opens(data_root):
    move_file(
        _land(data_root, "products_20261127.xlsx", source="erp_products", day="20261127"),
        data_root / "Archive",
    )
    again = _land(data_root, "products_20261127.xlsx", source="erp_products", day="20261127")
    assert move_file(again, data_root / "Archive").name == "products_20261127__2.xlsx"


def test_the_same_name_on_another_day_is_no_clash(data_root):
    a = move_file(
        _land(data_root, "returns_20261128.json", source="returns", day="20261128"), data_root / "Archive"
    )
    b = move_file(
        _land(data_root, "returns_20261128.json", source="returns", day="20261129"), data_root / "Archive"
    )
    assert a.name == b.name == "returns_20261128.json" and a.parent != b.parent


def test_a_gap_in_the_numbers_is_reused_only_if_free(data_root):
    folder = data_root / "Archive" / "pos_sales" / "2026" / "11" / "28"
    folder.mkdir(parents=True)
    (folder / "sales_20261128.csv").write_text("x", encoding="utf-8")
    (folder / "sales_20261128__3.csv").write_text("x", encoding="utf-8")
    landed = _land(data_root)
    assert free_target(data_root / "Archive", landed).name == "sales_20261128__2.csv"


def test_companion_suffix_must_be_free_too(data_root):
    folder = data_root / "Rejected" / "pos_sales" / "2026" / "11" / "28"
    folder.mkdir(parents=True)
    (folder / "sales_20261128.csv.reason.txt").write_text("orphan", encoding="utf-8")
    landed = _land(data_root)
    assert free_target(data_root / "Rejected", landed).name == "sales_20261128.csv"
    assert (
        free_target(data_root / "Rejected", landed, also_free=(".reason.txt",)).name
        == "sales_20261128__2.csv"
    )


def test_a_target_that_is_not_free_is_refused(data_root):
    taken = move_file(_land(data_root, content="first"), data_root / "Archive")
    landed = _land(data_root, content="second")
    with pytest.raises(TargetExistsError):
        move_file(landed, data_root / "Archive", target=taken)
    assert taken.read_text(encoding="utf-8") == "first" and landed.path.exists()


def test_too_many_copies_stops_instead_of_looping(data_root, monkeypatch):
    monkeypatch.setattr(file_mover, "MAX_COPIES", 2)
    move_file(_land(data_root), data_root / "Archive")
    move_file(_land(data_root), data_root / "Archive")
    landed = _land(data_root)
    with pytest.raises(TargetExistsError, match="numbered copies"):
        move_file(landed, data_root / "Archive")
    assert landed.path.exists()  # left in Landing, nothing lost
