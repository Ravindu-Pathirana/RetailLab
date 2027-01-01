# Architecture

How a file becomes a number in the report. The tables are in [data_model.md](data_model.md), the reasons in the
[decision notes](adr/README.md). GitHub draws the diagrams below from text.

## The whole system

Files move down through three layers. Every stage writes to `audit`, and the report shows that too.

```mermaid
flowchart TB
    sources["<b>Source teams</b><br/>POS, returns, CRM, ERP, store master<br/>CSV, JSON, Excel"]
    agent["<b>SQL Server Agent</b><br/>every day at 06:15"]
    contracts["<b>Contracts</b> (YAML)<br/>file name, columns, keys, due time"]

    subgraph files["Data folder (DATA_ROOT)"]
        landing["<b>Landing</b><br/>not processed yet"]
        archive["<b>Archive</b><br/>loaded files"]
        rejected["<b>Rejected</b><br/>unusable files + reason"]
    end

    python["<b>Python pipeline</b> (brightmart)<br/>one run at a time, one business date per run<br/>checks files, decides the order of the steps"]

    subgraph db["SQL Server: RetailDW"]
        bronze["<b>bronze</b><br/>every row as delivered, all text"]
        silver["<b>silver</b><br/>typed, clean, one row per business key"]
        gold["<b>gold</b><br/>star schema with history"]
        views["<b>gold.vw_*</b><br/>one view per report table"]
        audit["<b>audit</b><br/>runs, files, steps, rejected rows,<br/>scores, reconciliation, alerts"]
    end

    mail["<b>E-mail</b> to the data owner"]
    report["<b>Power BI report</b><br/>imported data, one role per region"]

    sources -->|drop files| landing
    agent -->|starts| python
    contracts -->|rules for each file| python
    landing -->|read and hash| python
    python -->|after the commit| archive
    python -->|wrong name, columns or unreadable| rejected
    python -->|bulk insert, one transaction per file| bronze
    bronze -->|rules, duplicates, corrections| silver
    silver -->|only new and changed rows| gold
    gold --> views
    views -->|refresh| report
    python -->|every run, file and step| audit
    silver -->|every rejected row and its rule| audit
    audit -->|pipeline health| views
    python -->|run failed, file missing, low score| mail
```

Python works with files and decides what runs when. SQL does all the work on rows
([ADR 0001](adr/0001-layered-architecture.md)). The report reads only the views, so a table can change behind them
([ADR 0030](adr/0030-reporting-views.md)).

## What happens to one file

The order matters. The content is checked first, so a copy under a new name is skipped. The file moves only after its
rows are saved, so a crash never loses it ([ADR 0003](adr/0003-idempotent-file-loading-and-audit.md)).

```mermaid
flowchart TB
    file["File in Landing"] --> hash{"Same content<br/>already loaded?<br/>(SHA-256)"}
    hash -->|yes| skip["Logged SKIPPED_DUPLICATE"]
    hash -->|no| check{"Name, readable,<br/>required columns?"}
    check -->|no| reject["Logged REJECTED<br/>with the reason"]
    check -->|yes| load{"Insert the rows and set LOADED<br/>in one transaction"}
    load -->|error| failed["Rolled back, logged FAILED"]
    load -->|saved| loaded["Logged LOADED<br/>an extra column is logged too"]
    skip --> archive["Archive"]
    loaded --> archive
    reject --> rejected["Rejected"]
    failed --> landing["Stays in Landing<br/>the next run tries again"]
```

## The order of the steps in a run

An arrow points to the step that needs it. If a step fails, only the steps its arrows lead to are skipped; the rest still runs and the run
is marked FAILED ([ADR 0033](adr/0033-failure-containment.md), details in
[failure_containment.md](failure_containment.md)).

```mermaid
flowchart TB
        s_store_master["silver store_master"]:::silver
        s_erp_category["silver erp_category"]:::silver
        s_erp_product["silver erp_product"]:::silver
        s_crm_customer["silver crm_customer"]:::silver
        s_pos_sales["silver pos_sales"]:::silver
        s_recheck_late_returns["silver recheck_late_returns"]:::silver
        s_returns["silver returns"]:::silver
        g_dim_date["gold dim_date"]:::gold
        g_dim_store["gold dim_store"]:::gold
        g_dim_product["gold dim_product"]:::gold
        g_dim_customer["gold dim_customer"]:::gold
        g_fact_sales["gold fact_sales"]:::gold
        g_fact_returns["gold fact_returns"]:::gold
        c_reconcile_run["check reconcile_run"]:::check
        c_dq_score["check dq_score"]:::check
        c_reconcile_gold["check reconcile_gold"]:::check
    s_erp_category --> s_erp_product
    s_store_master --> s_pos_sales
    s_erp_product --> s_pos_sales
    s_pos_sales --> s_recheck_late_returns
    s_pos_sales --> s_returns
    s_recheck_late_returns --> s_returns
    s_store_master --> g_dim_store
    s_erp_category --> g_dim_product
    s_erp_product --> g_dim_product
    s_crm_customer --> g_dim_customer
    s_pos_sales --> g_dim_customer
    s_pos_sales --> g_fact_sales
    g_dim_date --> g_fact_sales
    g_dim_store --> g_fact_sales
    g_dim_product --> g_fact_sales
    g_dim_customer --> g_fact_sales
    s_returns --> g_fact_returns
    g_fact_sales --> g_fact_returns
    c_reconcile_run --> c_dq_score
    classDef silver fill:#e8ecf1,stroke:#5b6b7f,color:#111
    classDef gold fill:#fbeecb,stroke:#a9791a,color:#111
    classDef check fill:#dff0e3,stroke:#3c7a4c,color:#111
```

Grey is silver (one step per file), yellow is gold, green is a check. `check reconcile_run` and `check reconcile_gold` need nothing: they always run, so a failed run is checked too.

## Where the design differs from the brief

The brief's picture is "a reference, not a prescription". These are the differences; the reasons are in
[ADR 0047](adr/0047-differences-from-the-reference-architecture.md).

| In the brief's picture | Here |
| --- | --- |
| `stg.raw_*`, `stg.clean_*`, `dw` | Schemas `bronze`, `silver`, `gold` |
| `main.py` | A Python package with commands: `python -m brightmart run` |
| Bulk insert with `fast_executemany` | One `INSERT` per batch from JSON (`OPENJSON`) |
| Bronze is append-only | The same, except `reprocess-file`: it replaces the rows of that one file |
| Silver: watermark on the raw id | A file is waiting until it has a row in `audit.silver_load` |
| Gold: `MERGE`, watermark on `ROWVERSION` | `UPDATE` then `INSERT`, watermark on the run that wrote the silver row |
| A sale attributes dimension | `payment_method` and `is_walk_in` are columns of the sales fact |
| A daily store aggregate | None: the monthly query takes 0.19 s on 0.5 million lines |
| Six audit tables | Twelve: also rules, load counts, reconciliation, alerts and the file calendar |
| Four report pages | Nine: one per business question, one for any period, one for pipeline health |
