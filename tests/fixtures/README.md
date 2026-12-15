Small hand-made source files for tests go here (a few rows each, including one example of
each data-quality problem). Never copy the real dataset into the repo: data/ is git-ignored.

## landing/: two days, every source (used by tests/e2e/test_one_day.py)

Laid out like Landing (`{source}\{yyyy}\{mm}\{dd}\{file}`); the test copies it into a temporary
DATA_ROOT and writes the Day 0 workbook `products_20261127.xlsx` itself (no binaries in git).

| Day | File | What it shows |
| --- | --- | --- |
| 2026-11-27 | `stores_20261127.csv` | spaces (` MN `), lower case `str002`, missing city, dates in all three valid formats |
| 2026-11-27 | `customers_20261127.json` | FULL extract, nested objects, a customer listed twice, nulls, `record_count` 3 |
| 2026-11-27 | `sales_history_20231129_20261127.csv` | walk-in sale (no customer), `$12.50`, `15/01/2025`, `20251231`, `N/A` date, `-1` quantity, a duplicate line, missing quantity, unknown customer `C999` |
| 2026-11-27 | `returns_history_20261127.json` | an unknown order, a bad date `yesterday` |
| 2026-11-28 | `customers_20261128.json` | DELTA: an update of `C002` and the late-arriving `C999` |
| 2026-11-28 | `sales_20261128.csv` | schema drift (extra `channel` column), a correction of `SO001` line 2 |
| 2026-11-28 | `returns_20261128.json` | a normal daily file |
| 2026-11-28 | `returns 20261128 (copy).json` | wrong file name: goes to Rejected |
| 2026-11-28 | `stores_20261128.csv` | same bytes as Day 0's stores file: re-sent, skipped |

Bronze keeps all of these as delivered; the silver layer (M2) is where they are cleaned, flagged
or rejected, so the same files will test that too.
