# 0038. The large-data generator builds a clean model, then adds the measured problems

- Status: Proposed
- Date: 2026-12-25

## Context

Brief, "Dataset": "For performance testing you also write a generator script that produces a large version of
the same data: the same five sources, columns and folder layout, at about 0.5 million sales lines. It must be
repeatable: the same inputs always produce identical files. The large data must contain the same kinds of
data-quality problems as the provided dataset, in similar proportions." The script is a deliverable
("Large-data generator script, in Git"), and M5's performance tests load what it writes (brief 6.1: history
under 10 minutes, a daily run under 2 minutes).

The provided data (`Docs/data_profile.md`) has 28 files over 8 business dates. Its problems include:

- exact duplicate rows and four date formats, some valid and some not;
- missing quantities, prices and cities, negative quantities, `$` prices;
- 16 spellings of 4 payment methods, messy codes;
- orphan stores, products, categories and orders;
- returns of more units than were sold;
- corrections re-sent on a later day, a new store and a rename, product price and category changes;
- late-arriving orders, and customers who buy before the CRM sends them.

Points to settle:

1. Where the data comes from.
2. How big each part is.
3. How the problems are put in, and how to show "similar proportions".
4. How "identical files" is guaranteed.

## Options considered

1. **Copy and multiply the provided files** (new ids, shifted dates). The problems come along for free. But
   the script would need the provided data as input. Copies of a row would carry the same problem in the
   same place, and a 3× copy would also triple one-off cases like "one category XXX".
2. **Random rows with random problems, rates guessed.** This is easy, but nothing shows the proportions
   are similar.
3. **A clean model, then problems at measured rates.** Stores, products, customers, orders and returns are
   built clean. Each file then gets the provided data's problems at the rate measured there, with each
   rate written next to the count it comes from. The proof is the pipeline: its rejects per rule, per
   10,000 rows, are compared with the provided data's.

## Decision

- **Option 3**, in one script, `scripts/generate_large_dataset.py`, with no input files.
- **What it writes.** The same 28 files, names, columns, folder layout and calendar (Day 0 = 2026-11-27,
  daily drops to 2026-12-04).
- **Sizes.** `--sales-lines` sets the history file's size. Everything else scales by
  f = `--sales-lines` / 168,831 (the provided history): stores (12 → 37 at 0.5M; the provided 12 cities
  first), products (146 → 432), customers (2,500 → 7,404), the daily sales and CRM files, and returns.
  Each part has at least the provided data's size.
- **`DQ_RATES`** holds every rate with its source count, e.g. `1_671 / 168_831` for exact duplicate sale
  rows. Problems that appear only a few times in the provided data go on chosen rows, at least one of
  each, so a small run still has every kind. Examples: unknown store and product, the 'yesterday' return,
  the correction on 1 Dec, a customer who buys the day before the CRM delta.
- **Details copied on purpose:**
  - the null return reasons sit on the 'yesterday' rows;
  - the 'second return' rate is set so the pipeline counts RETURN_QTY_EXCEEDS_SOLD as often as in the
    provided data (some lines are returned twice by chance as well);
  - history order ids follow the order date;
  - a new store opens on day 3 and sells from that day;
  - day 2's products change price and category, and later sales use the new price.
- **Repeatable.**
  - One `random.Random(seed)` drives everything, in a fixed order.
  - Nothing reads the clock. Orders are decided by lists, never sets.
  - Amounts are written with `:.2f`; CSV and JSON use LF and 2-space JSON, like the provided files.
  - openpyxl stamps the clock into an xlsx, so the zip is rewritten: every entry dated 1980-01-01, and
    `docProps/core.xml` given a fixed date (the provided workbooks have the same 1980 dates).
- **Safe.** It never writes into a `Landing` folder that has files, and it refuses fewer than 10,000
  lines.

## Consequences

- The provided data is not needed to make the large data, so CI tests the generator.
  - `tests/unit/test_generate_large_dataset.py` (20 tests, 20,000 lines, ~4 s) covers: byte-identical
    reruns, the 28 files, every file passing its contract, CRM counts, the rates within 35%, every kind
    of problem present, the new store and rename, and late-arriving data.
  - `tests/e2e/test_generated_dataset.py` loads 10,000 generated lines through `run-all`. Every day
    succeeds, every source balances, and gold equals silver. The pipeline finds exactly the 12 rules
    the provided data breaks, and the early customers end up filled in.
- **0.5 million lines** (`--sales-lines 500000 --seed 42`): generated in 19 s (36.7 MB). It was loaded
  into RetailDW_Test with `run-all` in 116 s, every day SUCCEEDED.
  - Day 0 took 104 s: bronze 31 s, silver sales 59 s, gold sales 7 s. Each daily day took 1–3 s.
  - check-counts passed, and gold equals silver to the cent (494,327 lines, 13,252,963.95).
  - An earlier run of the same data took 156 s for bronze alone: M5 must time several runs.
- **Similar proportions.** Rows found per 10,000 rows received:

  | Rule | Provided data | 0.5M generated |
  | --- | --- | --- |
  | SALES_QTY_MISSING | 34.0 | 34.6 |
  | SALES_DATE_INVALID | 32.0 | 32.6 |
  | SALES_PRICE_MISSING | 20.8 | 20.3 |
  | SALES_QTY_NOT_POSITIVE | 18.7 | 17.9 |
  | SALES_DATE_MISSING | 7.8 | 7.2 |
  | SALES_PRODUCT_ORPHAN / STORE_ORPHAN | 0.23 / 0.12 | 0.24 / 0.12 |
  | sales duplicates removed | 97.6 | 97.5 |
  | RETURN_QTY_EXCEEDS_SOLD | 180 | 179 |
  | RETURN_ORDER_ORPHAN | 107 | 124 |
  | RETURN_DATE_INVALID | 20.7 | 21.0 |
  | CUSTOMER_CITY_MISSING | 220 | 250 |
  | customer changes (updates / received) | 6.3% | 6.3% |

  RETURN_ORDER_ORPHAN is higher because returns of rejected sale lines are a knock-on effect, and the
  larger history has more of them.
- **Not copied:** product names and customer names are made up from short lists (names repeat, as in the
  provided data); prices are random within each category's range. These are not data-quality problems.
- A new kind of problem in the provided data, or a new rule, needs a rate in `DQ_RATES` and a line in
  the e2e test's rule set.
