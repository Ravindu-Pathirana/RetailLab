# 0047. The architecture follows the brief's picture, with these differences, and is drawn as text

- Status: Accepted
- Date: 2027-01-01

## Context

The brief shows a reference architecture: "a reference, not a prescription: you may change it if a decision note explains
why". We kept its stages (landing, Python, bronze, silver, gold, Power BI, and audit beside them) and changed details while
building. Those changes were spread over many notes. The brief also asks for an architecture diagram and an ERD, and a
picture goes out of date as soon as a table changes.

## Options considered

**The differences**

1. Follow the picture exactly. Easy to compare, but some details would be slower or add tables nobody reads.
2. Keep the stages, change a detail where there is a reason, and list every change in one place.

**How to draw**

1. A drawing tool (draw.io, Visio) and a picture file. Free layout, but Git cannot show what changed and no test can read it.
2. SQL Server Management Studio's database diagram. Always equal to the database, but it lives in the database, not in Git.
3. Mermaid text inside the Markdown files. GitHub draws it, Git shows changes, and a test can compare it with the SQL. The
   layout is automatic, so it is less tidy.

## Decision

Option 2 for the differences, option 3 for the drawings.

| In the picture | Here | Why |
| --- | --- | --- |
| `stg.raw_*`, `stg.clean_*`, `dw` | `bronze`, `silver`, `gold` | The schema name says the layer, with the words the brief uses. Permissions can be given per layer |
| `main.py` | The package `brightmart` with commands | `run`, `run-all`, `reprocess-file` and the others share one code base that tests can import |
| `fast_executemany` | One `INSERT` per batch from JSON | Measured at 0.5 million lines: 17-21 s became 9.4 s (ADR 0040) |
| Bronze is append-only | `reprocess-file` replaces the rows of its one file | The file keeps its id, so nothing is counted twice (ADR 0034) |
| Silver: watermark on the raw id | A file waits until it has a row in `audit.silver_load` | A failed file is found again even when later files have loaded (ADR 0029) |
| `MERGE` | `UPDATE`, then `INSERT` | Each row gets one result that can be counted (ADR 0015) |
| Watermark on `ROWVERSION` | Watermark on the run that wrote the silver row | It also finds a return that was loaded late, and a person can read it (ADR 0026) |
| Sale attributes dimension | Columns of the sales fact | Only the payment method and a walk-in flag: a table and a join would add nothing |
| Daily store aggregate | None | The monthly query takes 0.19 s on 0.5 million lines, the target is 2 s. An aggregate is one more table to keep equal |
| Six audit tables | Twelve | Rules, load counts, two reconciliations, alerts and the file calendar each answer a question of the brief |
| Four report pages | Nine | One page per business question is easier to find and to check (ADR 0042, 0043, 0044) |

The diagrams are in `Docs/architecture.md` and `Docs/data_model.md`. `tests/unit/test_diagrams.py` compares them with the SQL
scripts and with the pipeline's list of steps.

## Consequences

- The mentor sees every difference and its reason in one place.
- A new table, column, foreign key or step fails CI until the diagram shows it (for `audit`: a new table or foreign key).
- The overview of the system and the path of one file are drawn by hand: no test can know if they are right.
- SharePoint and Word do not draw Mermaid. The documents need exported pictures there (Task 70).
