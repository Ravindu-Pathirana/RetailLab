"""The report pages as text (Tasks 47 to 49, brief 7.1, 7.3, 7.4). Needs neither Power BI nor SQL Server, so
it runs in CI; tests/e2e/test_power_bi_model.py runs the query behind every visual.

- each of the seven business questions has its page, with the fields that answer it; page 8 is for any period,
  page 9 for the health of the pipeline
- every field a visual, sort or filter uses exists in the model: a renamed measure would leave a broken visual
- a table called "... first" is sorted that way, and no line by month hides the newest months
- pages have one size, and visuals stay inside it and do not cover each other
"""

import json
from itertools import combinations

import pytest

from tests.report_pages import PAGES, Field, page_sizes, pages
from tests.unit.test_power_bi_model import TABLES, _names

REPORT_PAGES = pages()
DATA = [v for visuals in REPORT_PAGES.values() for v in visuals if v.kind != "textbox"]

# page -> fields that answer its question
ANSWERS = {
    "1 Sales trend": "Net sales, Net sales last year, Net sales YoY %, Month start, Region, Store",
    "2 Products and margin": "Category, Product, Net sales, Gross margin, Lines sold below cost",
    "3 Orders": "Average order value, Weekday, Payment method",
    "4 Customers": "Loyalty tier, Net sales, Loyalty customers, Month start, Walk-in share",
    "5 Returns": "Return rate, Return reason, Category, Store",
    "6 Denver store": "Opening date, Net sales, Date, Store",
    "7 Data trust": (
        "Last successful load, Files not loaded, File status, Rule, Rows found, Data-quality score, Source"
    ),
    "8 Sales to date": (
        "Figures up to, Net sales, Net sales last year, Net sales YoY %, Net sales MTD, "
        "Net sales MTD last year, Net sales MTD YoY %, "
        "Net sales YTD, Net sales YTD last year, Net sales YTD YoY %"
    ),
    "9 Pipeline health": (
        "Last successful load, Failed runs, Dates still failed, Run status, Files late, Files missing, "
        "Arrival status, Hours late, Rule, Rows rejected by rule, Score by date, Score date, Source"
    ),
}


def _id(visual) -> str:
    return f"{visual.page}: {visual.label}"


def test_there_is_one_page_per_business_question_one_for_any_period_and_one_for_the_pipeline():
    assert list(REPORT_PAGES) == list(ANSWERS)


def test_no_page_folder_is_left_out_of_the_page_order():
    order = json.loads((PAGES / "pages.json").read_text(encoding="utf-8-sig"))["pageOrder"]
    assert {p.name for p in PAGES.iterdir() if p.is_dir()} == set(order)


@pytest.mark.parametrize("page", ANSWERS)
def test_a_page_has_a_heading_and_shows_the_answer(page):
    assert any(v.kind == "textbox" and v.text.strip() for v in REPORT_PAGES[page])
    shown = {f.name for v in REPORT_PAGES[page] if v.kind not in ("textbox", "slicer") for f in v.fields}
    assert set(ANSWERS[page].split(", ")) <= shown


@pytest.mark.parametrize("visual", DATA, ids=_id)
def test_every_field_exists_in_the_model(visual):
    assert visual.fields
    used = visual.fields + [f for f, _ in visual.sorted_by] + [Field.read(f["field"]) for f in visual.filters]
    for field in used:
        kind = "measure" if field.is_measure else "column"
        assert field.name in _names(kind, TABLES[field.table]), f"{field.table}.{field.name} is not a {kind}"


@pytest.mark.parametrize("visual", [v for v in DATA if v.label.endswith(" first")], ids=_id)
def test_a_table_called_first_is_sorted_that_way(visual):
    """ "Highest net sales first" and "newest first": the biggest value of that field on top, not A to Z."""
    field, direction = visual.sorted_by[0]
    assert direction == "Descending"
    assert field.name.lower() in visual.label.lower() or field.name == "Business date"


def test_the_sales_to_date_page_lets_the_reader_choose_any_dates():
    slicers = [v for v in REPORT_PAGES["8 Sales to date"] if v.kind == "slicer"]
    assert Field("Date", "Date", False) in [f for v in slicers for f in v.fields]


def test_a_line_uses_a_date_axis_so_that_nothing_is_hidden():
    """38 month names do not fit: Power BI scrolls and hides the newest ones. A date axis shows all."""
    for v in (v for v in DATA if v.kind == "lineChart"):
        assert {"Month start", "Score date"} & {f.name for f in v.fields}, _id(v)


def test_all_pages_have_the_same_size():
    """A bigger page shows its visuals small, in a corner."""
    assert page_sizes() == dict.fromkeys(ANSWERS, (1280, 720))


def test_visuals_stay_on_the_page_and_do_not_cover_each_other():
    """Headings are left out: a text box is transparent and may reach under the slicers."""
    for page, visuals in REPORT_PAGES.items():
        boxes = [(v.data["position"], v) for v in visuals if v.kind != "textbox"]
        for p, v in boxes:
            assert p["x"] >= 0 and p["y"] >= 0, _id(v)
            assert p["x"] + p["width"] <= 1280 and p["y"] + p["height"] <= 720, _id(v)
        for (a, va), (b, vb) in combinations(boxes, 2):
            wide = min(a["x"] + a["width"], b["x"] + b["width"]) - max(a["x"], b["x"])
            high = min(a["y"] + a["height"], b["y"] + b["height"]) - max(a["y"], b["y"])
            assert min(wide, high) < 1, f"{page}: {_id(va)} covers {_id(vb)}"


def test_the_denver_page_starts_on_the_opening_day_and_its_cards_show_denver_only():
    """The page filter is a fixed date; the e2e test compares it with the store's Open date."""
    visuals = REPORT_PAGES["6 Denver store"]
    assert "datetime'2026-11-30T00:00:00'" in json.dumps(visuals[0].page_filters)
    for v in visuals:
        if v.kind not in ("textbox", "tableEx"):  # the table compares all stores
            assert "'STR013'" in json.dumps(v.filters), _id(v)
