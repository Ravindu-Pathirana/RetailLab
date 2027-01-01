# 0046. The report imports its data

- Status: Accepted
- Date: 2026-12-28

## Context

Brief 7.6: "The README explains the choice of Import or another mode, with model size and refresh time at 0.5 million
rows." The warehouse is loaded once a day, at 06:15. The report is read during the day, on a laptop with 7.8 GB of memory
that also runs SQL Server.

## Options considered

1. **Import.** Power BI keeps a compressed copy of the data. Pages answer from memory. The copy is as old as the last
   refresh.
2. **DirectQuery for Sales and Returns**, the other tables imported. Every visual sends SQL to the warehouse. The two
   big tables are always current, and the file is small.
3. **DirectQuery for every table.** Not possible with this model: the calendar has calculated columns that look at
   Sales and Returns (`'Date'[In returns period]`, ADR 0041). They would have to move to SQL first.

Direct Lake needs Microsoft Fabric, which is outside the brief.

## Decision

Option 1, Import. Options 1 and 2 were measured on 494,327 sales rows with `scripts/measure_model.py`
([results](../performance/storage-mode.json), table in the [README](../../README.md#power-bi-storage-mode)):

- The saved model is 9.8 MB and a full refresh takes 3.7 s in the engine alone. The Refresh button in Power BI Desktop took
  168 s (once, by hand). For one refresh a day, neither is a reason to avoid Import.
- The queries of all 92 visuals take 1.7 s in total, against 9.9 s with DirectQuery.
- DirectQuery's strength is fresh data, and new data comes once a day.

## Consequences

- The report shows new data only after a refresh: by hand in Power BI Desktop, or scheduled after 07:00 if it is
  published. Pages 7 and 9 show up to which day the data is loaded.
- Reading the report does not load SQL Server, and works when SQL Server is off.
- Every refresh reads all rows. That is fine at this size. With many millions of rows, incremental refresh or
  DirectQuery for the sales table should be measured again with the same script.
- The measured refresh reads the views through the SQL Server driver. Power BI Desktop uses Power Query and shares the
  laptop's memory with SQL Server, so a refresh there is much slower and varies: SQL Server handed over the sales rows in
  163 s in the timed refresh and in 10.6 s in one 12 minutes earlier, with 1.8 s of processor time both times. Too little
  memory is the likely cause, not proven.
- Numbers differ a little per laptop and per run. The two modes ran one after the other on the same database, and each
  query started with an empty Power BI cache. SQL Server's own cache was warm, which helps DirectQuery.
