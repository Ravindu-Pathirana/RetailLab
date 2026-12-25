"""Contract validation (Task 8): name -> read -> columns, and failing files go to Rejected with a reason."""

from __future__ import annotations

from datetime import date

import pytest

from brightmart.cli import main
from brightmart.contracts import load_contracts
from brightmart.ingest.validate import REASON_SUFFIX, reject_file, validate_file
from brightmart.paths import LandedFile
from tests.conftest import drop_file

CONTRACTS = load_contracts()
RETURNS_OK = '[{"return_id": "RET-1", "order_id": "ORD1", "line_number": 1, "return_date": "2026-11-28", "quantity": 1, "reason": "damaged"}]'  # noqa: E501
SALES_HEADER = ",".join(CONTRACTS["pos_sales"].required_columns["sales"])


def _landed(data_root, source, name, content) -> LandedFile:
    path = drop_file(data_root, source, "20261128", name, content)
    return LandedFile(source=source, landing_date=date(2026, 11, 28), path=path)


def test_good_file_passes_and_returns_its_tables(data_root):
    landed = _landed(data_root, "returns", "returns_20261128.json", RETURNS_OK)
    check = validate_file(landed, CONTRACTS["returns"])
    assert check.ok and check.reason is None and check.failed_check is None
    assert len(check.tables["returns"]) == 1  # read once, handed on to the bronze load
    assert check.drift_summary is None


def test_extra_column_passes_and_is_reported_as_drift(data_root):
    content = SALES_HEADER + ",channel,store_region\nO1,1,2026-11-28,S,C,P,1,1,0,card,web,West\n"
    check = validate_file(
        _landed(data_root, "pos_sales", "sales_20261128.csv", content), CONTRACTS["pos_sales"]
    )
    assert check.ok
    assert check.drift_summary == "sales: channel, store_region"


@pytest.mark.parametrize(
    "source, name, content, failed_check, reason",
    [
        (
            "pos_sales",
            "sales-final.csv",
            SALES_HEADER + "\n",
            "name",
            "Wrong file name: File name does not match",
        ),
        ("returns", "returns_20261128.csv", RETURNS_OK, "name", "Wrong file name"),
        # a wrong name is caught before the file is opened, even when the content is garbage
        ("erp_products", "products_final.xlsx", "not a workbook", "name", "Wrong file name"),
        (
            "erp_products",
            "products_20261128.xlsx",
            "not a workbook",
            "read",
            "Unreadable file: Not a readable .xlsx",
        ),
        ("returns", "returns_20261128.json", '[{"return_id": ', "read", "Unreadable file: Malformed JSON"),
        ("pos_sales", "sales_20261128.csv", "", "read", "Unreadable file: File is empty"),
        (
            "pos_sales",
            "sales_20261128.csv",
            SALES_HEADER.replace(",quantity", "") + "\n",
            "columns",
            "Wrong columns: 'sales' is missing required columns: ['quantity']",
        ),
        (
            "crm_customers",
            "customers_20261128.json",
            '{"extract_type": "DELTA", "extract_date": "2026-11-28", "record_count": 0}',
            "columns",
            "Wrong columns: Missing table/sheet 'customers'",
        ),
    ],
    ids=[
        "bad-name",
        "wrong-extension",
        "name-checked-before-reading",
        "corrupt-xlsx",
        "truncated-json",
        "empty-csv",
        "missing-column",
        "missing-crm-list",
    ],
)
def test_failing_file_names_the_check_and_the_reason(data_root, source, name, content, failed_check, reason):
    check = validate_file(_landed(data_root, source, name, content), CONTRACTS[source])
    assert not check.ok and check.tables == {}
    assert check.failed_check == failed_check
    assert check.reason.startswith(reason)


# --- Task 41: a run picks up only its own day's files: the date in the name is the folder date ---


@pytest.mark.parametrize(
    "source, name",
    [
        ("pos_sales", "sales_20261129.csv"),  # tomorrow's sales in today's folder
        ("returns", "returns_20261127.json"),  # yesterday's
        ("pos_sales", "sales_history_20231129_20261127.csv"),  # a history file ends on its own date
        ("crm_customers", "customers_20251128.json"),  # a year off
    ],
)
def test_a_file_in_another_days_folder_is_rejected_by_its_name(data_root, source, name):
    check = validate_file(_landed(data_root, source, name, "never read"), CONTRACTS[source])
    assert not check.ok and check.failed_check == "name"
    found = name.rsplit("_", 1)[-1].split(".")[0]
    assert (
        check.reason == f"Wrong file name: the date in the name ({found}) is not the folder date (20261128)"
    )


@pytest.mark.parametrize(
    "source, name",
    [("pos_sales", "sales_history_20231129_20261128.csv"), ("returns", "returns_history_20261128.json")],
)
def test_a_history_file_is_dated_by_the_end_of_its_period(data_root, source, name):
    content = SALES_HEADER + "\n" if source == "pos_sales" else RETURNS_OK
    assert validate_file(_landed(data_root, source, name, content), CONTRACTS[source]).ok


def test_dry_run_shows_a_misfiled_file_rejected_and_the_day_carries_on(env, capsys):
    drop_file(env, "pos_sales", "20261128", "sales_20261129.csv", SALES_HEADER + "\n")
    drop_file(env, "returns", "20261128", "returns_20261128.json", RETURNS_OK)

    assert main(["run", "--as-of", "2026-11-28", "--dry-run"]) == 0

    out = capsys.readouterr().out
    assert "sales_20261129.csv" in out and "the date in the name (20261129) is not the folder date" in out
    assert "returns_20261128.json" in out


def test_reject_moves_the_file_to_rejected_with_a_reason_note(data_root):
    landed = _landed(
        data_root, "pos_sales", "sales_20261128.csv", SALES_HEADER.replace(",quantity", "") + "\n"
    )
    check = validate_file(landed, CONTRACTS["pos_sales"])

    moved = reject_file(landed, data_root / "Rejected", check)

    assert moved == data_root / "Rejected" / "pos_sales" / "2026" / "11" / "28" / "sales_20261128.csv"
    assert moved.exists() and not landed.path.exists()  # moved, not copied
    note = moved.with_name(moved.name + REASON_SUFFIX).read_text(encoding="utf-8")
    assert "source: pos_sales" in note and "landing_date: 2026-11-28" in note
    assert "failed_check: columns" in note
    assert "reason: Wrong columns: 'sales' is missing required columns: ['quantity']" in note


def test_reject_never_overwrites_an_earlier_rejected_file(data_root):
    folder = data_root / "Rejected" / "pos_sales" / "2026" / "11" / "28"
    folder.mkdir(parents=True)
    (folder / "sales_20261128.csv").write_text("rejected yesterday", encoding="utf-8")
    (folder / ("sales_20261128.csv" + REASON_SUFFIX)).write_text("reason: earlier", encoding="utf-8")
    landed = _landed(data_root, "pos_sales", "sales_20261128.csv", "")

    moved = reject_file(landed, data_root / "Rejected", validate_file(landed, CONTRACTS["pos_sales"]))

    assert moved.name == "sales_20261128__2.csv" and not landed.path.exists()
    assert "File is empty" in (folder / ("sales_20261128__2.csv" + REASON_SUFFIX)).read_text(encoding="utf-8")
    assert (folder / "sales_20261128.csv").read_text(encoding="utf-8") == "rejected yesterday"
    assert (folder / ("sales_20261128.csv" + REASON_SUFFIX)).read_text(encoding="utf-8") == "reason: earlier"


def test_reject_keeps_file_and_note_names_together(data_root):
    """A stray note without its file still blocks the name, so a note never describes the wrong file."""
    folder = data_root / "Rejected" / "pos_sales" / "2026" / "11" / "28"
    folder.mkdir(parents=True)
    (folder / ("sales_20261128.csv" + REASON_SUFFIX)).write_text("orphan note", encoding="utf-8")
    landed = _landed(data_root, "pos_sales", "sales_20261128.csv", "")

    moved = reject_file(landed, data_root / "Rejected", validate_file(landed, CONTRACTS["pos_sales"]))

    assert moved.name == "sales_20261128__2.csv"
    assert (folder / ("sales_20261128.csv" + REASON_SUFFIX)).read_text(encoding="utf-8") == "orphan note"


def test_a_file_that_passed_cannot_be_rejected(data_root):
    landed = _landed(data_root, "returns", "returns_20261128.json", RETURNS_OK)
    with pytest.raises(ValueError, match="passed validation"):
        reject_file(landed, data_root / "Rejected", validate_file(landed, CONTRACTS["returns"]))


def test_dry_run_shows_every_reason_and_moves_nothing(env, capsys):
    drop_file(env, "returns", "20261128", "returns_20261128.json", RETURNS_OK)
    drop_file(
        env, "pos_sales", "20261128", "sales_20261128.csv", SALES_HEADER.replace(",quantity", "") + "\n"
    )
    drop_file(env, "pos_sales", "20261128", "sales-final.csv", SALES_HEADER + "\n")
    drop_file(env, "erp_products", "20261128", "products_20261128.xlsx", "not a workbook")

    assert main(["run", "--as-of", "2026-11-28", "--dry-run"]) == 0

    lines = {line.split()[1]: line for line in capsys.readouterr().out.splitlines()}
    assert lines["returns_20261128.json"].endswith("ok: returns 1")
    assert "REJECT: Wrong columns" in lines["sales_20261128.csv"]
    assert "REJECT: Wrong file name" in lines["sales-final.csv"]
    assert "REJECT: Unreadable file" in lines["products_20261128.xlsx"]
    assert len(list((env / "Landing").rglob("*.*"))) == 4  # nothing moved
    assert not any((env / "Rejected").iterdir())
