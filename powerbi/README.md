# Power BI

`BrightMart.pbip` is a Power BI project: open it with Power BI Desktop. The model and the report are text files,
so Git shows what changed ([ADR 0041](../Docs/adr/0041-power-bi-model-as-text.md)).

| Folder | What |
| --- | --- |
| `BrightMart.SemanticModel/definition/` | The model in TMDL: `tables/*.tmdl` (columns, measures, query), `relationships.tmdl`, `expressions.tmdl` (the two parameters) |
| `BrightMart.Report/` | The report pages (one empty page until Task 47) |

## Open and refresh

1. Load the warehouse first (`python -m brightmart run-all`): the report reads `RetailDW`.
2. Open `BrightMart.pbip` and click **Refresh**.
3. The first time, Desktop asks how to sign in: choose **Windows**, **Use my current credentials**. If it then says
   that the connection is not encrypted, accept: the local server has a self-signed certificate.
4. Another server or database: **Transform data > Edit parameters** (`SqlServer`, `SqlDatabase`).

## The model

Sales and Returns each join Date, Store, Product and Customer. Returns are dated on the return date.
Product and Customer hold versions: a sale points at the version valid on its order date.

| Measure | Definition (from the brief) |
| --- | --- |
| Net sales | Sum of the line amounts, each rounded to the cent; returns not deducted |
| Cost of sales | Quantity x unit cost of the product version valid on the order date |
| Gross margin, Gross margin % | Net sales - cost of sales; divided by net sales |
| Lines sold below cost | Order lines with net sales lower than cost of sales |
| Order count | Distinct orders |
| Average order value | Net sales / order count |
| Loyalty customers | Distinct customers with a purchase; walk-ins not counted |
| Walk-in net sales, Walk-in share | Net sales without a customer; divided by net sales |
| Returned value, Units returned, Return lines | On the return date |
| Return rate | Units returned / units sold, counted only from the first date in the returns history |
| Units sold, Order lines, Units sold in returns period | Helpers for the measures above |

## Check a measure without opening Power BI

```powershell
'{ "q": "EVALUATE ROW(\"net\", [Net sales])" }' | Out-File q.json -Encoding utf8
.\scripts\query_model.ps1 -Database RetailDW -Queries q.json -Out result.json
```

## Checklist from the brief

- [x] Connects to `gold` views, not tables
- [x] Measures for net sales, order count, average order value, gross margin, return rate, walk-in share
- [ ] One page or more answering each of the seven business questions (Task 47)
- [ ] YoY / MTD / YTD (Task 48)
- [ ] Pipeline health page (Task 49)
- [ ] Row-level security role per region, tested with "View as" (Task 50)
- [ ] Storage mode justified in the main README (Task 52)
