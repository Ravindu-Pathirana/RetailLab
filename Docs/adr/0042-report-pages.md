# 0042. One report page per business question, and last year compared like for like

- Status: Accepted
- Date: 2026-12-27

## Context

Brief 7.1: "Each question is answered in the report; one page may answer several questions." The seven questions
have different readers (operations, category, loyalty, data owner). Two of them need more than the star of
[ADR 0041](0041-power-bi-model-as-text.md): question 1 compares with last year, question 7 asks about the loads.

The sales history starts on 2023-11-29 and its newest day is in the middle of a month. A plain "same month last
year" would compare 4 days of December 2026 with 31 days of December 2025 and show a large fall that never
happened.

## Options considered

1. **A few dense pages.** Fewer clicks, but a reader has to search for their question.
2. **One page per question.**

For last year:

1. **The whole period one year earlier.** Simple, wrong for every part period.
2. **Only the days that have a year before them in the data.**

## Decision

**Seven pages, one per question**, numbered in the order of the brief. Pages 1 to 5 have slicers for year, region
and store. Page 6 (Denver) is fixed to the days since the opening, 2026-11-30, so all stores are
compared over the same days.

**Like for like.** The calculated column `'Date'[Has last year]` marks the days from one year after the first sale
to the last sale of the whole company. `Net sales comparable` and `Net sales last year` both use those days only,
and `Net sales YoY %` divides them. A new store or the first year shows blank, not -100 %. Month-to-date and
year-to-date come in Task 48.

**Four small health tables** (`Pipeline runs`, `Data quality`, `Files`, `Rejected rows`), each from its reporting
view and with only the columns page 7 shows. They are not joined to the star, so a store or date choice never
hides a rejected file. Failed runs, late files and history come in Task 49.

**Tests.**
- CI (`tests/unit/test_power_bi_report.py`): each page has the fields that answer its question; every field exists
  in the model; a table called "highest first" is sorted that way; visuals do not cover each other.
- Laptop (`tests/e2e/test_power_bi_model.py`): the query behind every visual returns data, and the new figures
  equal SQL.

## Consequences

- A renamed measure fails CI instead of leaving a broken visual.
- `Net sales` and `Net sales last year` side by side do not give the YoY % when the period is only partly
  comparable (all years together, or 2024). Page 1 therefore also shows `Net sales comparable`.
- The tests do not see how a page looks: open it in Power BI Desktop after changing it.
- If another store opens, page 6 needs a new filter, or a copy.
- Colours and fonts are set per visual, so a new look means changing each one. A theme file would hold them once.

## Later changes

- [ADR 0043](0043-any-period.md): Adds page 8, with month to date and year to date.
- [ADR 0044](0044-pipeline-health-page.md): Adds page 9, with failed runs, late files and the history of the
  scores.
