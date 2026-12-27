"""Reads the report pages (powerbi/BrightMart.Report) and turns a visual into the DAX query behind it.

Used by tests/unit/test_power_bi_report.py (the text) and tests/e2e/test_power_bi_model.py (the numbers).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

REPORT = Path(__file__).resolve().parents[1] / "powerbi" / "BrightMart.Report"
PAGES = REPORT / "definition" / "pages"
COMPARISON = {0: "=", 1: ">", 2: ">=", 3: "<", 4: "<="}  # ComparisonKind of a Power BI filter


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


@dataclass(frozen=True)
class Field:
    table: str
    name: str
    is_measure: bool

    @classmethod
    def read(cls, field: dict) -> Field:
        kind = "Measure" if "Measure" in field else "Column"
        return cls(
            field[kind]["Expression"]["SourceRef"]["Entity"], field[kind]["Property"], kind == "Measure"
        )

    @property
    def dax(self) -> str:
        return f"[{self.name}]" if self.is_measure else f"'{self.table}'[{self.name}]"


@dataclass(frozen=True)
class Visual:
    page: str
    data: dict
    page_filters: tuple[dict, ...]

    @property
    def kind(self) -> str:
        return self.data["visual"]["visualType"]

    @property
    def fields(self) -> list[Field]:
        roles = self.data["visual"].get("query", {}).get("queryState", {}).values()
        return [Field.read(p["field"]) for role in roles for p in role["projections"]]

    @property
    def sorted_by(self) -> list[tuple[Field, str]]:
        """(field, "Ascending" or "Descending")"""
        sort = self.data["visual"].get("query", {}).get("sortDefinition", {}).get("sort", [])
        return [(Field.read(s["field"]), s["direction"]) for s in sort]

    @property
    def filters(self) -> list[dict]:
        """Filters with a condition. Power BI also lists every field of the visual, without one."""
        found = [*self.page_filters, *self.data.get("filterConfig", {}).get("filters", [])]
        return [f for f in found if "filter" in f]

    @property
    def label(self) -> str:
        """The title on the page, or the fields when Power BI writes the title itself."""
        title = self.data["visual"].get("visualContainerObjects", {}).get("title", [])
        texts = [t["properties"]["text"] for t in title if "text" in t.get("properties", {})]
        if texts:
            return texts[0]["expr"]["Literal"]["Value"].strip("'").replace("''", "'")
        return f"{self.kind} of {', '.join(f.name for f in self.fields)}"

    @property
    def text(self) -> str:
        """What a text box says."""
        paragraphs = self.data["visual"]["objects"]["general"][0]["properties"]["paragraphs"]
        return "\n".join(run["value"] for p in paragraphs for run in p["textRuns"])

    def query(self) -> str:
        """The DAX query of the visual with no slicer chosen: its columns and measures, under its filters."""
        columns = [f.dax for f in self.fields if not f.is_measure]
        measures = [f'"{f.name}", {f.dax}' for f in self.fields if f.is_measure]
        filters = [_filter(f) for f in self.filters if "Column" in f["field"]]
        return f"EVALUATE SUMMARIZECOLUMNS({', '.join(columns + filters + measures)})"


def _filter(container: dict) -> str:
    column = Field.read(container["field"]).dax
    condition = container["filter"]["Where"][0]["Condition"]
    if "In" in condition:
        test = f"{column} IN {{{', '.join(_literal(v[0]) for v in condition['In']['Values'])}}}"
    else:
        c = condition["Comparison"]
        test = f"{column} {COMPARISON[c['ComparisonKind']]} {_literal(c['Right'])}"
    return f"FILTER(ALL({column}), {test})"


def _literal(value: dict) -> str:
    if "DateSpan" in value:  # a date chosen in the filter pane
        value = value["DateSpan"]["Expression"]
    text = value["Literal"]["Value"]
    if text.startswith("datetime'"):
        return f'dt"{text[9:19]}"'
    return '"' + text[1:-1].replace("''", "'") + '"' if text.startswith("'") else text


def _reading_order(visual: Visual) -> tuple[float, float]:
    return visual.data["position"]["y"], visual.data["position"]["x"]


def page_sizes() -> dict[str, tuple[int, int]]:
    """page name -> (width, height)"""
    found = [_json(p) for p in PAGES.glob("*/page.json")]
    return {p["displayName"]: (p["width"], p["height"]) for p in found}


def pages() -> dict[str, list[Visual]]:
    """page name -> its visuals, in the order the report shows the pages."""
    found = {}
    for name in _json(PAGES / "pages.json")["pageOrder"]:
        page = _json(PAGES / name / "page.json")
        filters = tuple(page.get("filterConfig", {}).get("filters", []))
        files = (PAGES / name / "visuals").glob("*/visual.json")
        visuals = [Visual(page["displayName"], _json(f), filters) for f in files]
        found[page["displayName"]] = sorted(visuals, key=_reading_order)
    return found
