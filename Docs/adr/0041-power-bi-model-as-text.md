# 0041. The Power BI model is a text project (PBIP/TMDL) over six views, with the brief's metrics as measures

- Status: Accepted
- Date: 2026-12-26

## Context

Brief 7.1: "Each question is answered in the report". Every number on the later pages comes from one model, so
the metric definitions must be right once, in one place. The model must also be reviewable in a pull request,
and testable: a wrong DAX formula still shows a number that looks fine.

## Options considered

1. **One `.pbix` file.** Simple, but binary: Git shows no differences, and only a person with Power BI Desktop
   can check a formula.
2. **A Power BI project (`.pbip`), model in TMDL text files.** Desktop opens and saves it like a `.pbix`. A
   changed measure is a changed line. Tests can read it.

## Decision

Option 2, in `powerbi/`. The `.pbix` deliverable is saved from it at the end ("Save as").

**The star.** Six tables, each from one `gold.vw_*` view (ADR 0030): Sales, Returns, Date, Store, Product,
Customer. Both facts join the four dimensions on the keys; dimensions filter facts, never the other way. The
pipeline-health views come with their page (Task 49).

**Only what the questions need.** Each query selects its columns by name. Return ids, unit prices and customer
names stay out: smaller model, no personal names in the report. Key and amount columns are hidden, so a page
uses the measures.

**Money is a fixed decimal** (`Currency.Type`), not a floating-point number, so totals equal SQL to the cent.

**Return rate.** The brief counts sold units "only from the first date in the return's history". That date is
stored per day in the calculated column `'Date'[In returns period]`, worked out at refresh. A measure would
find a different first date under a store slicer, or for a regional manager under row-level security (Task 50).
A store that sold and had no returns shows 0 %; a period before the history shows blank.

**The server and database are parameters** (`SqlServer`, `SqlDatabase`), not text in the queries.

**Tests.**
- CI: `tests/unit/test_power_bi_model.py` compares the text files with the data dictionary.
- Laptop: `scripts/query_model.ps1` loads the model into a private copy of the Analysis Services engine that
  ships with Power BI Desktop and runs DAX. `tests/e2e/test_power_bi_model.py` compares the results with
  figures worked out by hand and with SQL.

## Consequences

- Changes are readable in a pull request, and a wrong measure fails a test.
- The test copy reads the views through a SQL provider, because Power Query needs Desktop for its credentials.
  The Power Query steps themselves are checked as text only; a refresh in Desktop is their real test.
- `query_model.ps1` uses Desktop's own engine and libraries, which Microsoft does not document for this use. A
  Desktop update can break the test tool; it cannot break the report.
- Order count and loyalty customers are distinct counts: they do not add up over products, tiers or months.
- Import or another mode is decided with measurements in Task 52. Import is used until then.

## Later changes

- [ADR 0042](0042-report-pages.md): Adds four tables about the pipeline's health.
- [ADR 0044](0044-pipeline-health-page.md): Adds the table `Expected files`.
- [ADR 0046](0046-import-storage-mode.md): Import was measured against DirectQuery, and stays.
