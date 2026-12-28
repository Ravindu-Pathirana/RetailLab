# Power BI

`BrightMart.pbip` is a Power BI project: open it with Power BI Desktop. The model and the report are text files,
so Git shows what changed ([ADR 0041](../Docs/adr/0041-power-bi-model-as-text.md)).

| Folder | What |
| --- | --- |
| `BrightMart.SemanticModel/definition/` | The model in TMDL: `tables/*.tmdl` (columns, measures, query), `relationships.tmdl`, `expressions.tmdl` (the two parameters) |
| `BrightMart.Report/definition/pages/` | The report pages, one folder per page and per visual |
| `BrightMart.Report/definition/bookmarks/` | The bookmark "Clear Selection" |
| `BrightMart.SemanticModel/diagramLayout.json` | Where the tables sit in the model view |

## Open and refresh

1. Load the warehouse first (`python -m brightmart run-all`): the report reads `RetailDW`.
2. Open `BrightMart.pbip` and click **Refresh**.
3. The first time, Desktop asks how to sign in: choose **Windows**, **Use my current credentials**. If it then says
   that the connection is not encrypted, accept: the local server has a self-signed certificate.
4. Another server or database: **Transform data > Edit parameters** (`SqlServer`, `SqlDatabase`).

## The pages

One page per business question ([ADR 0042](../Docs/adr/0042-report-pages.md)), one to compare any period, and one for
the health of the pipeline ([ADR 0044](../Docs/adr/0044-pipeline-health-page.md)).

| Page | Answers | Read it like this |
| --- | --- | --- |
| 1 Sales trend | Net sales by month against last year, by region and store | Last year counts only days that have both years |
| 2 Products and margin | Revenue and gross margin by category and product, lines sold below cost | A moved product is under the category it had on the order date |
| 3 Orders | Average order value by weekday, payment method and month | |
| 4 Customers | Net sales by loyalty tier, loyalty customers per month, walk-in share | The tier is the one at the time of purchase |
| 5 Returns | Return rate by category and store, reasons, products | Blank before the returns history starts |
| 6 Denver store | Denver since it opened, by day, category and loyalty tier, against the other stores on the same days | Fixed to 2026-11-30 and later |
| 7 Data trust | Last load, files not loaded, rejected rows by rule, data-quality score per source | Slicers of other pages do not change it |
| 8 Sales to date | Net sales of the chosen dates, month to date and year to date, each against last year | "Figures up to" is the last chosen day that has sales |
| 9 Pipeline health | Last load, failed runs, late and missing files, rejected rows by rule, score history | "Dates still failed" above 0 needs action; a replay of old days shows every file late |

## The model

Sales and Returns each join Date, Store, Product and Customer. Returns are dated on the return date.
Product and Customer hold versions: a sale points at the version valid on its order date.
Five health tables (Pipeline runs, Data quality, Files, Rejected rows, Expected files) feed pages 7 and 9 and are not
joined to the star.

| Measure | Definition (from the brief) |
| --- | --- |
| Net sales | Sum of the line amounts, each rounded to the cent; returns not deducted |
| Net sales last year | Net sales of the same days one year earlier, only for days that have a year before them in the data |
| Net sales comparable | Net sales of exactly those days this year |
| Net sales YoY % | (Comparable - last year) / last year; blank for a new store and for the first year |
| Figures up to | The last day of the chosen period that has sales in the company; the "to date" figures end there |
| Net sales MTD, Net sales YTD | Net sales from the 1st of that day's month, or from 1 January, to that day ([ADR 0043](../Docs/adr/0043-any-period.md)) |
| Net sales MTD / YTD last year, YoY % | The two "last year" measures above, for those same days |
| Cost of sales | Quantity x unit cost of the product version valid on the order date |
| Gross margin, Gross margin % | Net sales - cost of sales; divided by net sales |
| Lines sold below cost | Order lines with net sales lower than cost of sales |
| Order count | Distinct orders |
| Average order value | Net sales / order count |
| Loyalty customers | Distinct customers with a purchase; walk-ins not counted |
| Walk-in net sales, Walk-in share | Net sales without a customer; divided by net sales |
| Returned value, Units returned, Return lines | On the return date |
| Return rate | Units returned / units sold, counted only from the first date in the returns history |
| Units sold, Order lines, Units sold in returns period, Opening date | Helpers for the measures and pages |
| Last successful load, Data loaded up to, Latest run status | From the pipeline's runs |
| Data-quality score, Score limit, Rows checked, Rows rejected, Sources below the limit | Each source's most recent score |
| Failed runs, Dates still failed | Every failed run; dates with a failed daily run and no successful one |
| Run seconds, Failed steps | Length of a run; its steps that failed |
| Files late, Files missing, Hours late | From the expected-file calendar: loaded after the due time; not arrived and past due |
| Rows rejected by rule | Rows found without the warnings |
| Score by date | Score of each source's newest run on that date |
| Files received, Files not loaded, Rows in file, Rows found | Files that arrived, and rows found per rule |

## Check a measure without opening Power BI

```powershell
'{ "q": "EVALUATE ROW(\"net\", [Net sales])" }' | Out-File q.json -Encoding utf8
.\scripts\query_model.ps1 -Database RetailDW -Queries q.json -Out result.json
```

## Checklist from the brief

- [x] Connects to `gold` views, not tables
- [x] Measures for net sales, order count, average order value, gross margin, return rate, walk-in share
- [x] One page or more answering each of the seven business questions
- [x] YoY / MTD / YTD (Task 48)
- [x] Pipeline health page (Task 49)
- [ ] Row-level security role per region, tested with "View as" (Task 50)
- [ ] Storage mode justified in the main README (Task 52)
