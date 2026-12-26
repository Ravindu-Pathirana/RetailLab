# Performance results

Benchmark results of `scripts\benchmark.py` (requirement 6.1, ADR 0039), 0.5 million sales lines, seed 42.
Each `.md` is the script's report and each `.json` holds every number, with the laptop's CPU, memory and
disk. What each change did and why is in ADR 0040; the comparison before and after tuning is the
[performance report](../performance_report.md), whose tables `scripts\perf_report.py` builds from these files.

| File | What |
| --- | --- |
| [baseline.md](baseline.md) | Before tuning: 3 repetitions, history load 77.7 s median (worst 81.7 s), slowest daily run 2.0 s, monthly query 0.15 s warm |
| [baseline-first-run.md](baseline-first-run.md) | The run just before it (same pipeline; the benchmark did not record waits yet): its first repetition stalled in bronze (history load 384.2 s) |
| [step1-tablock.md](step1-tablock.md) | Task 44 step 1: `WITH (TABLOCK)` on the rule findings: silver 43.9 -> 29.6 s (bronze stalled in 2 of 3 repetitions) |
| [step2-openjson.md](step2-openjson.md) | Step 2: + bronze insert through `OPENJSON`: history load 52.1 s median, bronze 15.5 s |
| [step3-dbfiles.md](step3-dbfiles.md) | Step 3: + SIMPLE recovery and 1 GB files: no speed change; one stall waiting for memory |
| [step4-columnstore.md](step4-columnstore.md) | Step 4: + clustered columnstore on the sales fact: query 0.14 s, but loads slower: rejected |
| [tuned-first-run.md](tuned-first-run.md) | Steps 1-3, 5 repetitions: one repetition stalled 1,680 s in bronze with no SQL Server wait (the client) |
| [tuned.md](tuned.md) | **After tuning** (steps 1, 2, 3 and the reader memory change), 5 repetitions: history load 57.8 s median (worst 209.4 s), slowest daily run 2.5 s, monthly query 0.19 s |

Run it again with `python scripts\benchmark.py --label <name>` (README "Performance benchmark"); results go
to `perf_output\` (git-ignored); copy the ones worth keeping here.
