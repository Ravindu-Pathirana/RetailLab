"""The large-data generator (Task 42, brief "Dataset", ADR 0038): repeatable, the same five sources, columns
and folder layout as the provided data, and the same kinds of data-quality problems in similar proportions.

The generator is run at a small size here (CI has no dataset and must stay fast). The 0.5 million-line run and
its load through the pipeline are in ADR 0038.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

import pytest

from brightmart.contracts import load_contracts
from brightmart.ingest.readers import read_raw
from brightmart.ingest.validate import validate_file
from brightmart.paths import LandedFile

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "generate_large_dataset.py"
_spec = importlib.util.spec_from_file_location("generate_large_dataset", SCRIPT)
gen = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = gen  # its dataclasses look their module up there
_spec.loader.exec_module(gen)

CONTRACTS = load_contracts()
LINES = 20_000  # history lines: big enough for the problems to show at their real rates


@pytest.fixture(scope="module")
def dataset(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("large")
    assert gen.main(["--out", str(out), "--sales-lines", str(LINES), "--seed", "42"]) == 0
    return out


def _hashes(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _landed(root: Path) -> list[LandedFile]:
    files = []
    for p in sorted((root / "Landing").rglob("*")):
        if p.is_file():
            source, yyyy, mm, dd, _ = p.relative_to(root / "Landing").parts
            files.append(LandedFile(source, date(int(yyyy), int(mm), int(dd)), p))
    return files


def _sales(root: Path, pattern: str) -> list[list[str]]:
    rows = []
    for p in sorted((root / "Landing" / "pos_sales").rglob(pattern)):
        with p.open(newline="", encoding="utf-8") as f:
            rows += list(csv.reader(f))[1:]
    return rows


# --- repeatable --------------------------------------------------------------------------------------------


def test_the_same_inputs_give_byte_identical_files(dataset, tmp_path):
    assert gen.main(["--out", str(tmp_path), "--sales-lines", str(LINES), "--seed", "42"]) == 0
    assert _hashes(tmp_path) == _hashes(dataset)  # the xlsx included: no clock in any file


def test_another_seed_gives_other_data(dataset, tmp_path):
    gen.main(["--out", str(tmp_path), "--sales-lines", str(LINES), "--seed", "7"])
    ours, theirs = _hashes(dataset), _hashes(tmp_path)
    assert ours.keys() == theirs.keys()
    assert sum(ours[k] != theirs[k] for k in ours) >= 26  # every file but the two category-only parts


def test_it_never_writes_into_a_landing_folder_with_files(dataset, capsys):
    assert gen.main(["--out", str(dataset), "--sales-lines", str(LINES)]) == 2
    assert "is not empty" in capsys.readouterr().err


def test_too_few_lines_are_refused():
    with pytest.raises(SystemExit):
        gen.parse_args(["--out", "x", "--sales-lines", "500"])


# --- the same five sources, columns and folder layout ------------------------------------------------------


def test_the_same_28_files_and_calendar_as_the_provided_data(dataset):
    names = sorted(f"{f.source}/{f.landing_date:%Y%m%d}/{f.path.name}" for f in _landed(dataset))
    assert len(names) == 28
    by_source = Counter(n.split("/")[0] for n in names)
    assert by_source == {
        "crm_customers": 8,
        "pos_sales": 8,
        "returns": 8,
        "store_master": 2,
        "erp_products": 2,
    }
    assert "pos_sales/20261127/sales_history_20231129_20261127.csv" in names
    assert "store_master/20261130/stores_20261130.csv" in names
    assert "erp_products/20261129/products_20261129.xlsx" in names


def test_every_file_passes_its_contract_with_no_schema_drift(dataset):
    for landed in _landed(dataset):
        check = validate_file(landed, CONTRACTS[landed.source])
        assert check.ok, (landed.path.name, check.reason)
        assert check.extra_columns == {}, landed.path.name


def test_crm_headers_count_their_customers(dataset):
    for p in sorted((dataset / "Landing" / "crm_customers").rglob("*.json")):
        data = json.loads(p.read_text(encoding="utf-8"))
        assert data["record_count"] == len(data["customers"])
        assert data["extract_type"] == ("FULL" if p.name.endswith("20261127.json") else "DELTA")


def test_the_history_file_has_the_lines_asked_for(dataset):
    assert abs(len(_sales(dataset, "sales_history_*.csv")) - LINES) <= 0.002 * LINES


def test_the_size_scales_with_the_sales_lines(tmp_path):
    big = gen.Generator(600_000, 1)
    big.build()
    assert len(big.stores) == 42 and len(big.products) == round(146 * 600_000 / 168_831)
    small = gen.Generator(20_000, 1)
    small.build()
    assert (len(small.stores), len(small.products), len(small.customers)) == (12, 146, 2500)  # never smaller


# --- the same kinds of problems, in similar proportions -----------------------------------------------------


def _share(rows, pred) -> float:
    return sum(1 for r in rows if pred(r)) / len(rows)


@pytest.mark.parametrize(
    "name, pred",
    [
        ("sales_walk_in", lambda r: r[4] == ""),
        ("sales_quantity_missing", lambda r: r[6] == ""),
        ("sales_quantity_negative", lambda r: r[6] == "-1"),
        ("sales_price_dollar", lambda r: r[7].startswith("$")),
        ("sales_date_dmy", lambda r: re.fullmatch(r"\d\d/\d\d/\d{4}", r[2]) and r[2] != "31/31/2026"),
        ("sales_date_ymd", lambda r: re.fullmatch(r"\d{8}", r[2])),
        ("sales_store_messy", lambda r: not re.fullmatch(r"STR\d{3}", r[3])),
    ],
)
def test_sales_problems_come_at_the_measured_rates(dataset, name, pred):
    rate = _share(_sales(dataset, "sales_history_*.csv"), pred)
    assert rate == pytest.approx(gen.DQ_RATES[name], rel=0.35), name


def test_exact_duplicate_sale_rows_at_the_measured_rate(dataset):
    rows = [tuple(r) for r in _sales(dataset, "sales_history_*.csv")]
    copies = len(rows) - len(set(rows))
    assert copies / len(rows) == pytest.approx(gen.DQ_RATES["sales_exact_duplicate"], rel=0.35)


def test_every_kind_of_problem_of_the_provided_data_is_there(dataset):
    history, daily = _sales(dataset, "sales_history_*.csv"), _sales(dataset, "sales_2026*.csv")
    dates = {r[2] for r in history}
    assert {"N/A", "", "2026-02-30", "31/31/2026"} <= dates
    assert any(re.fullmatch(r"\d\d-\d\d-\d\d", d) for d in dates)  # 12-03-26
    assert any(r[7] == "" for r in history)  # missing price
    assert len({r[9] for r in history}) == 16  # payment method: 16 spellings for 4 values
    assert {r[8] for r in history} == {"0.00", "", "0.05", "0.10"}
    assert any(r[3] == "STR099" for r in daily) and any(r[5] in gen.ORPHAN_SKUS for r in daily)
    landing = dataset / "Landing"
    returns = [
        x
        for p in sorted((landing / "returns").rglob("returns_2026*.json"))
        for x in json.loads(p.read_text())
    ]
    assert any(x["return_date"] == "yesterday" and x["reason"] is None for x in returns)
    assert any(x["order_id"] == "SO99999999" for x in returns)
    assert any(len(x["return_id"]) == 14 for x in returns)  # RT202611289001
    reasons = {x["reason"] for x in returns if x["reason"]}
    assert any(r != r.strip() for r in reasons) and any(r.isupper() for r in reasons)
    full = json.loads(
        (landing / "crm_customers" / "2026" / "11" / "27" / "customers_20261127.json").read_text()
    )
    ids = [c["customer_id"] for c in full["customers"]]
    assert len(ids) > len(set(ids))  # a customer listed twice
    assert any(c["address"]["city"] is None for c in full["customers"])
    assert any(c["contact"]["email"].isupper() for c in full["customers"])
    tables = read_raw(next(f.path for f in _landed(dataset) if f.path.name == "products_20261127.xlsx"),
                      CONTRACTS["erp_products"])  # fmt: skip
    products = tables["Products"]
    assert "XXX" in set(products["Category Code"])  # unknown category
    assert products.duplicated().any()
    assert any(str(v).startswith("$") for v in products["List Price"])
    assert set(products["Is Active"]) <= set(gen.IS_ACTIVE_YES) | {"Y"}


def test_day_3_brings_a_new_store_and_a_rename(dataset):
    stores = {}
    for p in sorted((dataset / "Landing" / "store_master").rglob("*.csv")):
        with p.open(newline="", encoding="utf-8") as f:
            stores[p.name] = {r["store_code"]: r["store_name"] for r in csv.DictReader(f)}
    day0, day3 = stores["stores_20261127.csv"], stores["stores_20261130.csv"]
    assert set(day3) - set(day0) == {"STR013"}
    assert [c for c in day0 if day0[c] != day3[c]] != [] and len([c for c in day0 if day0[c] != day3[c]]) == 1
    daily_stores = {r[3].strip().upper() for r in _sales(dataset, "sales_2026*.csv")}
    assert "STR013" in daily_stores  # the new store sells from its opening day


def test_late_arriving_data_is_there(dataset):
    """Orders landing days after their order date, a customer who buys before the CRM sends them, and a
    correction of an earlier day's line."""
    landing = dataset / "Landing" / "pos_sales"
    late = 0
    for p in sorted(landing.rglob("sales_2026*.csv")):
        landed = p.stem.split("_")[1]
        with p.open(newline="", encoding="utf-8") as f:
            late += sum(1 for r in list(csv.reader(f))[1:] if re.fullmatch(r"\d{4}-\d\d-\d\d", r[2])
                        and r[2].replace("-", "") < landed)  # fmt: skip
    assert late > 0
    crm = dataset / "Landing" / "crm_customers"
    first_seen = {}
    for p in sorted(crm.rglob("*.json")):
        for c in json.loads(p.read_text())["customers"]:
            first_seen.setdefault(c["customer_id"], p.stem.split("_")[1])
    early = []
    for p in sorted(landing.rglob("sales_2026*.csv")):
        with p.open(newline="", encoding="utf-8") as f:
            day = p.stem.split("_")[1]
            early += [r[4] for r in list(csv.reader(f))[1:] if r[4] and first_seen.get(r[4], "0") > day]
    assert early, "no sale before its customer's CRM delta"
    keys = Counter((r[0], r[1]) for r in _sales(dataset, "sales_2026*.csv"))
    rows = _sales(dataset, "sales_2026*.csv")
    corrected = {k for k in keys if len({tuple(r) for r in rows if (r[0], r[1]) == k}) > 1}
    assert corrected  # the same order line re-sent with another quantity
